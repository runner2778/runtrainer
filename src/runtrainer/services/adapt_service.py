"""课表自适应（本地规则引擎）：像佳明的自适应训练一样，根据最近的健康与
训练状态/实际训练内容，自动给出未来几天课表的调整建议——但每条都只是
pending 建议，必须用户在教练页点「批准并应用到课表」才生效。

不调用大模型、零成本；结果与 AI 教练建议走同一套护栏（guardrails）+ 审批链路
（写入 coach_service 的当日建议缓存，decide_advice 批准/拒绝）。

规则（透明可解释）：
- 今日决策 verdict = reduce（疲劳信号明显）：今日质量课降为轻松跑（距离/时长约 70%），
  今日轻松课减量约 20%；
- verdict = easy_or_rest / rest：今日训练改恢复跑（距离/时长约 70%），
  且明天若排了质量课 → 降为轻松跑（约 70%）给恢复留出缓冲；
- 强度加权 ACWR > 1.3（或里程 ACWR > 1.3）：未来 6 天内最近一节质量课减量约 20%；
- 其余情况无需调整，只写一条「状态与课表匹配」的摘要（不产生调整项）。
"""
from __future__ import annotations

import hashlib
import logging
from datetime import date, timedelta

from ..ai.contracts import AdjustmentItem, ChangeSet, CoachOutput
from ..ai import guardrails
from ..db.repos import adjustment_repo, kv_repo
from ..utils import dates, jsonutil

log = logging.getLogger(__name__)

MODEL_TAG = "自适应规则"
SIG_PREFIX = "adapt_sig:"
ACWR_HIGH = 1.3


def _is_hard(w: dict) -> bool:
    return guardrails.is_hard(w.get("kind") or "", w.get("pace_zone"))


def _find_hard(workouts: list[dict], *, after: str | None = None, before: str | None = None):
    for w in sorted(workouts, key=lambda x: (x["date"], x.get("slot") or 1)):
        d = w["date"]
        if after and d <= after:
            continue
        if before and d >= before:
            continue
        if w.get("status") == "skipped":
            continue
        if _is_hard(w):
            return w
    return None


def _sig(today_s: str, ctx: dict) -> str:
    """输入数据指纹：健康/决策/最近活动/本周课表没变时不重复生成建议。"""
    src = {
        "d": today_s,
        "h": [[h.get("date"), h.get("sleep_duration_h"), h.get("hrv_avg_ms"),
               h.get("hrv_status"), h.get("resting_hr"), h.get("stress_avg"),
               h.get("body_battery_min")] for h in (ctx.get("health") or [])[-3:]],
        "dec": [(ctx.get("today_decision") or {}).get(k) for k in ("verdict", "score")],
        "acts": [[a.get("id"), a.get("distance_m"), a.get("avg_hr")]
                 for a in (ctx.get("recent_acts") or [])[:4]],
        "wk": [[w.get("id"), w.get("status"), w.get("distance_km")]
               for w in (ctx.get("week_workouts") or [])],
    }
    return hashlib.sha1(jsonutil.dumps(src).encode("utf-8")).hexdigest()[:16]


def _reject_old_pending(existing: dict | None) -> None:
    """重算前把上一版「自适应规则」的 pending 建议标为 rejected，避免重复堆积。"""
    if not existing or existing.get("model") != MODEL_TAG:
        return
    for aid in existing.get("ids") or []:
        row = adjustment_repo.get_adjustment(aid)
        if row and row.get("status") == "pending":
            adjustment_repo.decide_adjustment(aid, "rejected")


def _reason(decision: dict, prefix: str) -> str:
    names = [s.get("name") for s in (decision.get("signals") or []) if isinstance(s, dict)]
    sig_txt = "、".join(n for n in names if n) or "恢复指标偏离"
    note = (decision.get("note") or "").strip().rstrip("。")
    return f"{prefix}（今日决策：{sig_txt}）。依据：{note}"


def propose(today: date | None = None, force: bool = False) -> dict | None:
    """生成/刷新今日自适应课表建议（pending，需人工批准）。

    返回 {"summary","readiness","adjustments","signals","unchanged"?}；
    无 active 计划返回 None；当天已有 AI（大模型）建议时不覆盖（返回 skipped）。
    """
    from . import coach_service
    today = today or dates.today()
    today_s = today.isoformat()
    if not coach_service.plan_repo.get_active_plan():
        return None
    existing = coach_service.load_advice(today_s)
    if existing and existing.get("model") != MODEL_TAG and not force:
        return {"skipped": "已有 AI 今日建议，不覆盖"}

    ctx = coach_service._gather(today, False, "")
    if ctx is None:
        return None
    sig = _sig(today_s, ctx)
    sig_key = SIG_PREFIX + today_s
    if not force and existing and existing.get("model") == MODEL_TAG \
            and kv_repo.get_app_state(sig_key) == sig:
        return {"unchanged": True}

    decision = ctx.get("today_decision") or {}
    verdict = decision.get("verdict") or "execute"
    score = int(decision.get("score") or 0)
    readiness = "low" if score >= 2 else ("ok" if score == 1 else "good")
    if verdict == "execute":
        readiness = "good"

    candidates: list[AdjustmentItem] = []
    today_ws = ctx.get("today_workouts") or []
    future_ws = ctx.get("week_workouts") or []

    if verdict in ("reduce", "easy_or_rest", "rest"):
        for w in today_ws:
            old_d = float(w.get("distance_km") or 0)
            old_dur = float(w.get("duration_min") or 0)
            if w.get("status") == "skipped":
                continue
            hard = _is_hard(w)
            if verdict == "reduce" and not hard:
                if old_d > 0 and w.get("kind") != "RECOVERY":
                    candidates.append(AdjustmentItem(
                        date=today_s, planned_workout_id=w["id"], action="decrease",
                        changes=ChangeSet(distance_km=round(old_d * 0.8, 1)),
                        reason=_reason(decision, "今日疲劳信号明显，轻松课主动减量约 20%")))
                continue
            # 质量课在 reduce 下降为轻松跑；easy_or_rest/rest 下改恢复跑
            new_kind = "E" if verdict == "reduce" and hard else "RECOVERY"
            new_d = round(old_d * 0.7, 1) if old_d > 0 else None
            new_dur = None
            if old_dur > 0:
                new_dur = max(15.0, round(old_dur * 0.7))
                if new_kind == "RECOVERY":
                    new_dur = min(new_dur, 45.0)
            ch = {"kind": new_kind, "pace_zone": "E"}
            if new_d:
                ch["distance_km"] = new_d
            if new_dur:
                ch["duration_min"] = new_dur
            prefix = ("今日疲劳信号明显，质量课降为轻松跑（距离/时长约 70%）"
                      if verdict == "reduce" and hard else
                      "今日恢复状态差，训练改恢复跑（时长/距离约 70%）")
            candidates.append(AdjustmentItem(
                date=today_s, planned_workout_id=w["id"], action="modify",
                changes=ChangeSet(**ch), reason=_reason(decision, prefix)))
        if verdict in ("easy_or_rest", "rest"):
            nxt = _find_hard(future_ws, after=today_s)
            if nxt and nxt["date"] <= (today + timedelta(days=6)).isoformat():
                old_d = float(nxt.get("distance_km") or 0)
                old_dur = float(nxt.get("duration_min") or 0)
                ch = {"kind": "E", "pace_zone": "E"}
                if old_d > 0:
                    ch["distance_km"] = round(old_d * 0.7, 1)
                if old_dur > 0:
                    ch["duration_min"] = max(15.0, round(old_dur * 0.7))
                candidates.append(AdjustmentItem(
                    date=nxt["date"], planned_workout_id=nxt["id"], action="modify",
                    changes=ChangeSet(**ch),
                    reason=_reason(decision, "今日多项疲劳信号叠加，提前把下一节质量课降为轻松跑，给恢复留缓冲")))

    # 强度加权 / 里程 ACWR 超限：未来 6 天最近一节质量课减量约 20%
    if verdict not in ("reduce", "easy_or_rest", "rest"):
        recent = ctx.get("recent") or {}
        load_ratio = (recent.get("acwr_load") or {}).get("ratio")
        km_ratio = (recent.get("acwr") or {}).get("ratio")
        ratio = load_ratio if load_ratio is not None else km_ratio
        if ratio is not None and ratio > ACWR_HIGH:
            target = _find_hard(future_ws, after=today_s) or _find_hard(today_ws)
            if target:
                old_d = float(target.get("distance_km") or 0)
                candidates.append(AdjustmentItem(
                    date=target["date"], planned_workout_id=target["id"], action="decrease",
                    changes=ChangeSet(distance_km=round(old_d * 0.8, 1)) if old_d else None,
                    reason=f"近 7 天/近 28 天负荷比 ACWR {ratio} 超过 {ACWR_HIGH}，"
                           f"未来最近一节质量课主动减量约 20% 降低受伤风险"))

    # ---- 摘要与依据 ----
    signals: list[str] = []
    for s in decision.get("signals") or []:
        if isinstance(s, dict) and s.get("name"):
            signals.append(f"{s['name']}：{s.get('evidence') or ''}".rstrip("："))
    # 健康摘要
    health = ctx.get("health") or []
    if health:
        h = health[-1]
        bits = []
        if h.get("sleep_duration_h"):
            bits.append(f"睡眠 {h['sleep_duration_h']}h")
        if h.get("sleep_score") is not None:
            bits.append(f"睡眠分 {h['sleep_score']:g}")
        if h.get("hrv_avg_ms") is not None:
            bits.append(f"HRV {h['hrv_avg_ms']:g}ms")
        if h.get("resting_hr") is not None:
            bits.append(f"静息心率 {h['resting_hr']:g}")
        if bits:
            signals.append("最近健康（" + h.get("date", "") + "）：" + " · ".join(bits))
    recent = ctx.get("recent") or {}
    load = recent.get("acwr_load") or recent.get("acwr")
    if load and load.get("ratio") is not None:
        signals.append(f"负荷 ACWR {load['ratio']}（急性/慢性）；近 7 天执行率 "
                       + (f"{(recent.get('compliance_7d') or {}).get('ratio', 0) * 100:.0f}%"
                          if (recent.get("compliance_7d") or {}).get("ratio") is not None else "—"))
    # 最近的「实际训练 vs 计划」智能识别结果（昨天有课的日子）
    yesterday = (today - timedelta(days=1)).isoformat()
    for pa in ctx.get("plan_actual") or []:
        w = pa["w"]
        if w["date"] != yesterday:
            continue
        if pa.get("matched"):
            rec = pa.get("recognized") or {}
            signals.append(f"昨日实际训练智能识别为「{rec.get('label') or '未识别'}」，与计划 "
                           f"{w.get('kind')} {w.get('title') or ''} 相符")
        elif pa.get("extras"):
            desc = "、".join(
                f"{(e.get('recognized') or {}).get('label') or '未识别'}"
                f"{(e['activity'].get('distance_m') or 0) / 1000:.1f}km"
                for e in pa["extras"][:3])
            signals.append(f"昨日计划 {w.get('kind')} {w.get('title') or ''} 未找到类型相符的训练"
                           f"（当天其他实际训练：{desc}，该课不计完成）")
    signals = signals[:5] or ["健康与负荷信号正常"]

    if candidates:
        summary = f"今日决策：{decision.get('verdict_label') or verdict}。已根据最近健康、负荷与实际训练内容生成 {len(candidates)} 项课表调整建议，批准后才生效。"
        weekly = (decision.get("note") or "").strip()
    else:
        summary = f"状态与课表匹配（{decision.get('verdict_label') or verdict}），暂无需调整，按计划执行即可。"
        weekly = "保持节奏；如体感或睡眠明显变化，可随时在教练聊天里让我重新评估。"

    output = CoachOutput(
        summary=summary, readiness=readiness, key_signals=signals,
        adjustments=candidates, add_extra_advice=None, weekly_notes=weekly)
    # 重算前把上一版本规则建议里的 pending 项作废，避免重复堆积
    _reject_old_pending(existing)

    guard_log: list[str] = []
    items: list[dict] = []
    if candidates:
        items, guard_log = guardrails.validate(output, guardrails.GuardContext(**ctx["guard"]))

    prompt_stub = {"system": "（本地规则自适应引擎，未调用大模型）",
                   "user": "依据：" + "；".join(signals)}
    if items:
        ids = coach_service._persist_batch(
            ctx, output, items, guard_log, MODEL_TAG, prompt_stub, False, "")
    else:
        ids = []
        key = coach_service._advice_key(today_s)
        kv_repo.set_app_state(key, jsonutil.dumps({
            "ids": [], "summary": summary, "readiness": readiness,
            "key_signals": signals, "weekly_notes": weekly,
            "guardrail_log": guard_log, "extra_requested": False, "model": MODEL_TAG,
        }))
        kv_repo.set_app_state(coach_service._latest_key(today_s), key)
    kv_repo.set_app_state(sig_key, sig)
    log.info("自适应课表建议已生成：候选 %d，护栏通过 %d，%s",
             len(candidates), len(items), summary)
    return {"summary": summary, "readiness": readiness, "signals": signals,
            "candidates": len(candidates), "adjustments": len(items),
            "guardrail_log": guard_log}
