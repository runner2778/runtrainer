"""AI 教练服务：采集上下文 → 提示词 → DeepSeek → 契约校验 → 护栏 → 落库 → 批准/拒绝。

当日已有建议直接返回缓存（防重复计费）；全被护栏拦截时回退原计划（记录一条 keep 审计）。
"""
from __future__ import annotations

import hashlib
import logging
import re
import time
from datetime import date, timedelta

from pydantic import ValidationError

from ..ai.contracts import ChatOutput, CoachOutput
from ..ai.deepseek_client import (PROVIDERS, DeepSeekClient, MockClient,
                                  resolve_extra_body)
from ..ai import guardrails, prompt_builder
from ..db.repos import (adjustment_repo, activity_repo, chat_repo, goal_repo, health_repo,
                        kv_repo, plan_repo, profile_repo)
from ..domain import (athlete_model, load_metrics, session_match, stimulus, today_decision,
                      vdot as vd, workout_analysis)
from ..domain.plan_engine import PHASE_ORDER
from ..utils import dates, jsonutil

log = logging.getLogger(__name__)

CACHE_PREFIX = "coach:"
LATEST_SUFFIX = ":latest"
ADJUSTED_STATUS = {"rest": "skipped", "skip": "skipped"}
# 速度优化：聊天回复限 4096 tokens（原 8192 → 4096）。
# 注意：deepseek-flash 会消耗隐藏 reasoning tokens（实测一次 ~1500），2048 会把
# 最终 JSON 截断在字符串中间导致「无法解析为 JSON」——4096 留足 推理+正文 余量；
# 真被截断时 DeepSeekClient 还会自动加倍上限重试一次。
CHAT_MAX_TOKENS = 4096


def _limit_client_tokens(client, limit: int):
    """把真实 AI 客户端的输出上限压到 limit（MockClient/测试桩无 max_tokens 属性则跳过）。"""
    mt = getattr(client, "max_tokens", None)
    if isinstance(mt, (int, float)) and mt > limit:
        try:
            client.max_tokens = limit
        except Exception:  # noqa: BLE001
            pass
    return client


def _ability_for_chat(today):
    """AI 教练聊天用的能力快照：优先复用一键评估缓存（毫秒级，数据变了会自动重算），
    未命中才走 wizard_context（重口径约 1 秒）——每条聊天省约 1s 本地预处理。"""
    from ..services import plan_service
    try:
        cached = plan_service.quick_assessment_cached(today)
    except Exception:  # noqa: BLE001 —— 缓存异常不阻断聊天
        cached = None
    if cached and cached.get("vdot") is not None:
        return {k: cached.get(k) for k in
                ("vdot", "predictions", "zones", "evidence", "max_hr", "as_of",
                 "year_bests", "consistency")}
    return (plan_service.wizard_context() or {}).get("ability") or {}


def _advice_key(today: str, extra: bool = False, note: str = "") -> str:
    """当日建议缓存键。加练请求/附言会改变输出，必须各自成键——否则点
    「加练」拿回来的是早上那份不含加练建议的缓存，按钮等于没反应。"""
    if not extra and not note.strip():
        return f"{CACHE_PREFIX}{today}"
    tag = hashlib.sha1(f"{int(extra)}|{note.strip()}".encode()).hexdigest()[:8]
    return f"{CACHE_PREFIX}{today}:{tag}"


def _latest_key(today: str) -> str:
    return f"{CACHE_PREFIX}{today}{LATEST_SUFFIX}"


def load_advice(today: str) -> dict | None:
    """取当日最新一份建议：优先指针指向的变体，没指针时回落到基础键。"""
    ptr = kv_repo.get_app_state(_latest_key(today))
    for k in ([ptr] if ptr else []) + [_advice_key(today)]:
        raw = kv_repo.get_app_state(k)
        if raw:
            return jsonutil.loads(raw)
    return None
ATHLETE_MODEL_KEY = "athlete_model"


def _make_client(extra_requested: bool):
    """按设置的服务商构造 AI 客户端：DeepSeek（付费）/ 智谱 GLM-4.7-Flash（免费）/ Ollama（本地免费）。"""
    from . import settings_service
    if not settings_service.is_mock_mode():
        provider = settings_service.get_ai_provider()
        info = PROVIDERS[provider]
        key = settings_service.get_ai_key(provider)
        if info.get("needs_key") and not key:
            raise RuntimeError(
                f"未配置 {info['label']} 的 API Key，请在设置页配置；"
                "或改选「智谱 GLM（免费）」/「Ollama 本地」免费方案")
        model = settings_service.get_ai_model()
        base_url = info["base_url"]
        if info.get("custom_base_url"):
            # 自定义 OpenAI 兼容服务：Base URL 与模型名都由用户在设置页内部填写
            base_url = settings_service.get_ai_custom_base_url()
            if not base_url or not base_url.lower().startswith(("http://", "https://")):
                raise RuntimeError("未配置自定义 AI 服务的 Base URL（需以 http:// 或 https:// 开头），请在设置页填写")
            if not model:
                raise RuntimeError("未填写自定义 AI 服务的模型名，请在设置页填写")
        # 模型不在该服务商候选且服务商非自由输入 → 回落默认模型
        if not info.get("free_text") and model not in info["models"]:
            model = info["models"][0]
        return DeepSeekClient(key or "", model, base_url=base_url,
                              max_tokens=info.get("max_tokens", 4096),
                              extra_body=resolve_extra_body(provider, model))
    if extra_requested:
        return MockClient("add_extra")
    return MockClient(["normal", "low_hrv", "overload"][dates.today().toordinal() % 3])


def _phase_for_week(plan: dict, week_index: int) -> str:
    pw = jsonutil.loads(plan["phase_weeks"]) or {}
    acc = 0
    for p in PHASE_ORDER:
        acc += int(pw.get(p) or 0)
        if week_index < acc:
            return p
    return PHASE_ORDER[-1]


def athlete_model_cached(today: date | None = None) -> dict | None:
    """运动员个人响应模型（app_state 缓存）：活动/健康计数变化或超 24h 才重建。

    重建要读采样曲线（漂移/后程特征），约 2–3 秒——只在数据变化时付这个钱。
    同步新数据入库后计数即变，下一次教练调用自然重建（预测-反馈闭环的
    「模型更新」一步）。
    """
    today = today or dates.today()
    acts_n = activity_repo.count_activities()
    health_n = len(health_repo.get_health("2000-01-01", today.isoformat()))
    cached_raw = kv_repo.get_app_state(ATHLETE_MODEL_KEY)
    if cached_raw:
        cached = jsonutil.loads(cached_raw)
        if (cached.get("acts_n") == acts_n and cached.get("health_n") == health_n
                and cached.get("expires_at", "") >= today.isoformat()):
            return cached.get("model")
    acts = activity_repo.list_activities(
        (today - timedelta(weeks=athlete_model.BLOCK_WEEKS
                           * athlete_model.BLOCK_COUNT)).isoformat(),
        limit=5000)
    health = health_repo.get_health(
        (today - timedelta(days=athlete_model.PACE_HR_DAYS)).isoformat(),
        today.isoformat())
    hist_raw = kv_repo.get_app_state("personal_history")
    hist = jsonutil.loads(hist_raw) if hist_raw else []
    model = athlete_model.build(acts, health, hist, activity_repo.get_samples,
                                profile_repo.get_profile(), today)
    kv_repo.set_app_state(ATHLETE_MODEL_KEY, jsonutil.dumps({
        "acts_n": acts_n, "health_n": health_n,
        "expires_at": (today + timedelta(days=1)).isoformat(),
        "model": model,
    }))
    return model


def _consecutive_run_days(sessions: list[dict], today: date) -> int:
    """连续跑步天数（今天已跑则含今天，否则从昨天起算）。"""
    days = {s["date"] for s in sessions if load_metrics.is_running(s.get("sport"))}
    d = today if today.isoformat() in days else today - timedelta(days=1)
    n = 0
    while d.isoformat() in days:
        n += 1
        d -= timedelta(days=1)
    return n


def _yesterday_hard(acts: list[dict], today: date) -> bool:
    """昨天是否实际跑了强度课（按心率/时长判，与运动员画像口径一致）。"""
    yest = today - timedelta(days=1)
    return any(dates.ts_to_date(a["start_ts"]) == yest
               and (a.get("avg_hr") or 0) >= athlete_model.HARD_HR_MIN
               and (a.get("duration_s") or 0) >= athlete_model.HARD_DUR_MIN
               for a in acts)


def _monotony_p90(sessions: list[dict], today: date,
                  lookback_days: int = 90, min_n: int = 14) -> float | None:
    """个人单调性 P90（近 90 天逐日单调性分布的高分位）。

    群体阈值 2.0 对课表密度高的运动员常年误报（真实库 93% 天数 ≥2.0，
    中位 3.17）——照搬会把每个质量课日都标「单调性偏高」。用个人分布的
    P90 校准（today_decision 里与群体下限取 max）；样本不足返回 None，
    回退群体阈值。
    """
    vals = []
    for i in range(lookback_days):
        m = load_metrics.monotony(sessions, today - timedelta(days=i))
        if m is not None:
            vals.append(m)
    if len(vals) < min_n:
        return None
    vals.sort()
    return round(vals[int(len(vals) * 0.9)], 2)


def _today_decision(today: date, today_workout: dict | None, model: dict | None,
                    health_rows: list[dict], recent: dict,
                    race_in_days: int | None) -> dict:
    """今日决策（本地规则引擎，_gather 与 get_snapshot 共用）。"""
    base = (model or {}).get("fatigue_hr", {}).get("baseline") or None
    baseline = ({"rhr": base["rhr_median"], "hrv": base["hrv_median"],
                 **({"rhr_sd": base["rhr_sd"]} if base.get("rhr_sd") else {}),
                 **({"hrv_sd": base["hrv_sd"]} if base.get("hrv_sd") else {})}
                if base else None)
    return today_decision.decide(
        today_workout, health_repo.get_health_for_date(today.isoformat()),
        health_rows, recent, race_in_days, today, baseline=baseline)


def decision_snapshot(today: date | None = None) -> dict | None:
    """今日决策 + 运动员画像（本地规则，无 AI 成本）。

    教练页 get_snapshot 与日历 get_plan_progress 共用同一份计算，保证
    两处显示的裁决一致。返回 {"model": ..., "decision": ...}；
    无 active 计划返回 None。画像模型有 app_state 缓存，重建约 2–3 秒
    只发生在数据变化后（预测-反馈闭环的「模型更新」一步）。
    """
    today = today or dates.today()
    plan = plan_repo.get_active_plan()
    if not plan:
        return None
    model = athlete_model_cached(today)
    health_rows = health_repo.get_health(
        (today - timedelta(days=13)).isoformat(), today)
    acts60 = activity_repo.list_activities(
        (today - timedelta(days=60)).isoformat(), limit=500)
    sessions = [
        {"date": dates.ts_to_date(a["start_ts"]).isoformat(),
         "distance_km": (a.get("distance_m") or 0) / 1000,
         "duration_min": (a.get("duration_s") or 0) / 60,
         "avg_hr": a.get("avg_hr"), "max_hr": a.get("max_hr"),
         "sport": a.get("sport")}
        for a in acts60 if a.get("distance_m")
    ]
    run_sessions = [s for s in sessions
                    if load_metrics.is_running(s.get("sport"))]
    max_hr = (profile_repo.get_profile() or {}).get("max_hr")
    recent = {
        "acwr": load_metrics.acwr(sessions, today),
        "acwr_load": load_metrics.load_acwr(sessions, today, max_hr),
        "monotony": load_metrics.monotony(sessions, today),
        "monotony_p90": _monotony_p90(sessions, today),
        "consecutive_days": _consecutive_run_days(run_sessions, today),
        "yesterday_hard": _yesterday_hard(acts60, today),
    }
    tws = plan_repo.get_workouts(plan["id"], today.isoformat(),
                                 today.isoformat())
    tw = next((w for w in tws if w["date"] == today.isoformat()), None)
    decision = _today_decision(
        today, tw, model, health_rows, recent,
        (date.fromisoformat(plan["race_date"]) - today).days)
    return {"model": model, "decision": decision}


def _goal_distance_label(distance_m: float | None) -> str | None:
    if not distance_m:
        return None
    if distance_m <= 5000:
        return "5K"
    if distance_m <= 10000:
        return "10K"
    if distance_m <= 22000:
        return "半马"
    return "全马"


def _gather(today: date, extra_requested: bool, user_note: str) -> dict | None:
    """收集上下文；无 active 计划返回 None。"""
    plan = plan_repo.get_active_plan()
    if not plan:
        return None
    goal = goal_repo.get_active_goal() or {}
    profile = profile_repo.get_profile() or {}
    vdot_val = float(plan["vdot"])
    paces = vd.pace_table(vdot_val)

    ws_start = today - timedelta(days=today.weekday())
    ws_end = ws_start + timedelta(days=6)
    horizon = today + timedelta(days=6)
    race_date = date.fromisoformat(plan["race_date"])
    # 一次拉齐 本周初 → 比赛日 的整张课表：护栏校验（目标课存在/占档/邻日/逐周
    # 跑量）需要看全，聊天里训练者要求大范围/远期改课时才有据可依
    plan_workouts = plan_repo.get_workouts(
        plan["id"], ws_start.isoformat(), race_date.isoformat())
    for w in plan_workouts:
        w["is_quality"] = guardrails.is_hard(w["kind"], w.get("pace_zone"))
    workouts = [w for w in plan_workouts if w["date"] <= horizon.isoformat()]
    future_workouts = [w for w in plan_workouts if w["date"] > horizon.isoformat()]

    week_km = sum(float(w.get("distance_km") or 0) for w in workouts
                  if ws_start <= date.fromisoformat(w["date"]) <= ws_end)
    today_workouts = [w for w in workouts if w["date"] == today.isoformat()]
    today_workout = today_workouts[0] if today_workouts else None
    anchor = today_workout or next(
        (w for w in workouts if w["date"] >= today.isoformat()), workouts[-1] if workouts else None)
    current_week = int(anchor["week_index"]) if anchor else 0
    current_phase = anchor["phase"] if anchor else _phase_for_week(plan, current_week)

    acts = activity_repo.list_activities(
        (today - timedelta(days=180)).isoformat(), limit=2000)
    sessions = [
        {"date": dates.ts_to_date(a["start_ts"]).isoformat(),
         "distance_km": (a.get("distance_m") or 0) / 1000,
         "duration_min": (a.get("duration_s") or 0) / 60,
         "avg_hr": a.get("avg_hr"), "max_hr": a.get("max_hr"),
         "sport": a.get("sport")}
        for a in acts if a.get("distance_m")
    ]
    weekly = load_metrics.weekly_totals(sessions)[-8:]
    # 近 7 天计划执行覆盖：按计划日与实际跑步逐日配对、逐日封顶，窗口夹在
    # 课表生命周期 [start_date, race_date] 内——开课前课表没课可执行（覆盖
    # 为空），计划外的自由跑不撑执行率（AI 拿到的是诚实数字）
    run_sessions = [s for s in sessions if load_metrics.is_running(s.get("sport"))]
    runs_day = load_metrics.run_days_from_sessions(run_sessions)
    planned7 = [{"date": w["date"], "distance_km": w.get("distance_km")}
                for w in workouts
                if plan["start_date"] <= w["date"] <= plan["race_date"]
                and (today - timedelta(days=6)).isoformat() <= w["date"] <= today.isoformat()]
    recent = {
        "weekly_km": [round(w["km"], 1) for w in weekly],
        "acwr": load_metrics.acwr(sessions, today),
        "acwr_load": load_metrics.load_acwr(
            sessions, today, (profile_repo.get_profile() or {}).get("max_hr")),
        "monotony": load_metrics.monotony(sessions, today),
        "monotony_p90": _monotony_p90(sessions, today),
        "strain": load_metrics.strain(sessions, today),
        "compliance_7d": load_metrics.plan_coverage(planned7, runs_day),
        "consecutive_days": _consecutive_run_days(run_sessions, today),
        "yesterday_hard": _yesterday_hard(acts, today),
    }

    # 最近训练活动精确详情（聊天/自动分析回答训练问题的数据依据，最新在前）。
    # 窗口放宽到 30 天（上限 15 条）：训练者追问「上周三/十天前那次跑」时
    # AI 拿得到数据，不再只覆盖一周
    recent_acts = [a for a in activity_repo.list_activities(
        (today - timedelta(days=30)).isoformat(),
        (today + timedelta(days=1)).isoformat(), limit=15) if a.get("distance_m")]

    # 过去 7 天「计划 vs 实际」：先智能识别每次实际跑步的真实类型，再按
    # 「类型相容 + 距离」与当天计划课配对（不依赖用户手动标记完成，也不按
    # 槽位硬配）——类型不符就不算完成，当天其余跑步如实标为计划外训练。
    hist7 = plan_repo.get_workouts(
        plan["id"], (today - timedelta(days=7)).isoformat(), today.isoformat()) if plan else []
    pa_acts = [a for a in activity_repo.list_activities(
        (today - timedelta(days=7)).isoformat(),
        (today + timedelta(days=1)).isoformat(), limit=200)
        if a.get("distance_m") and load_metrics.is_running(a.get("sport"))]
    matching7 = session_match.match_period(hist7, pa_acts, profile)
    extra_by_day: dict[str, list[dict]] = {}
    for e in matching7["extra"]:
        day = session_match._activity_day(e["activity"])
        if day:
            extra_by_day.setdefault(day, []).append(e)
    plan_actual: list[dict] = []
    for w in sorted(hist7, key=lambda x: x["date"]):
        if not w.get("distance_km"):
            continue
        m = matching7["matches"].get(w["id"])
        if m:
            plan_actual.append({"w": w, "acts": [m["activity"]], "matched": True,
                                "recognized": m["recognized"], "score": m["score"]})
        else:
            extras = extra_by_day.get(w["date"]) or []
            plan_actual.append({"w": w, "acts": [e["activity"] for e in extras],
                                "extras": extras, "matched": False, "recognized": None})

    # 配速-心率对照（AI 判断进步/退步的依据）：近 180 天同配速档心率趋势 + 近 8 周平均
    phr_start = today - timedelta(days=180)
    pace_hr_trend = (workout_analysis.pace_bin_hr(acts, phr_start, today)
                     .get("summary") or {})
    pace_hr_weekly = workout_analysis.weekly_pace_hr(acts, phr_start, today)[:8]

    health_rows = health_repo.get_health(
        (today - timedelta(days=13)).isoformat(), today.isoformat())
    health = [{
        "date": h["date"],
        "sleep_duration_h": round(h["sleep_duration_s"] / 3600, 1) if h.get("sleep_duration_s") else None,
        "sleep_score": h.get("sleep_score"),
        "hrv_avg_ms": h.get("hrv_avg_ms"),
        "hrv_status": h.get("hrv_status"),
        "resting_hr": h.get("resting_hr"),
        "stress_avg": h.get("stress_avg"),
        "body_battery_min": h.get("body_battery_min"),
    } for h in health_rows]

    # 数据参考（建议与理由必须引用具体数字；系统算好，AI 不得自造数值）：
    # 心率参考区间按与课程分类相同的口径（静息心率已知用储备心率 %HRR，
    # 否则 %HRmax，见 workout_analysis.HR_ZONE_KINDS）
    refs: dict = {}
    max_hr = profile.get("max_hr")
    rest_hr = profile.get("rest_hr")
    if max_hr:
        use_hrr = bool(rest_hr and max_hr > rest_hr)

        def _bpm(frac: float) -> int:
            return round(rest_hr + frac * (max_hr - rest_hr)) if use_hrr \
                else round(max_hr * frac)

        zones = []
        for name, lo, hi, label in workout_analysis.HR_ZONE_KINDS:
            if name == "recovery":
                zones.append(f"{label} <{_bpm(hi)} bpm")
            elif name == "anaerobic":
                zones.append(f"{label} ≥{_bpm(lo)} bpm")
            else:
                zones.append(f"{label} {_bpm(lo)}–{_bpm(hi)} bpm")
        refs["hr_zone_lines"] = zones
        refs["hr_zone_desc"] = (
            f"{'储备心率法（静息 {rest_hr}）' if use_hrr else '% 最大心率'}，最大 {max_hr} bpm")
    hrv_vals = [h["hrv_avg_ms"] for h in health if h.get("hrv_avg_ms")]
    if hrv_vals:
        refs["hrv_base"] = {"avg": round(sum(hrv_vals) / len(hrv_vals), 1),
                            "min": min(hrv_vals), "max": max(hrv_vals), "n": len(hrv_vals)}
    cad_list: list[float] = []
    stride_list: list[float] = []
    for a in pa_acts:
        cad = a.get("avg_cadence")
        if cad and 120 <= cad <= 240:
            cad_list.append(cad)
            dur = a.get("duration_s") or 0
            dist = a.get("distance_m") or 0
            if dur > 60 and dist > 0:
                v = dist / dur  # m/s
                stride = v * 60 / cad  # m/步
                if 0.2 <= stride <= 2.5:
                    stride_list.append(stride)
    if cad_list:
        refs["cadence_stride"] = {
            "cadence": round(sum(cad_list) / len(cad_list)),
            "stride": round(sum(stride_list) / len(stride_list), 2) if stride_list else None,
            "n": len(cad_list)}

    # ---- 教练升级：运动员长期画像 + 今日决策 + 训练刺激剖面 + 漏训事件 ----
    # （规格二/三/七/八：认识这个人、现实可执行、容错、按刺激理解课表）
    model = athlete_model_cached(today)
    decision = _today_decision(today, today_workout, model, health_rows, recent,
                               (race_date - today).days)
    # 刺激-恢复：过去 90 天实际课表（残留疲劳来源 + 质量课个人基线校准）
    # + 本周起未来课表（干扰检查）
    stim_hist = plan_repo.get_workouts(
        plan["id"], (today - timedelta(days=90)).isoformat(), today.isoformat())
    stim_all = {w["id"]: w for w in list(stim_hist) + list(plan_workouts)}
    stim_all_rows = list(stim_all.values())
    stim_profile = {
        "today": stimulus.stimulus_of(today_workout) if today_workout else None,
        "fatigue": stimulus.acute_fatigue(stim_all_rows, today),
        "quality_flags": stimulus.quality_day_flags(
            stim_all_rows, today, race_date,
            baseline=stimulus.quality_baseline(stim_all_rows, today)),
        "week_balance": stimulus.week_balance(
            plan_workouts, _goal_distance_label(goal.get("distance_m")),
            ws_start, today),
    }
    # 近 7 天漏训/少跑/多跑事件（按日汇总计划与实际——一天两练的槽位配对
    # 有歧义，按日合计才是诚实口径；今天还没执行完不算漏训；
    # 当天全部课都是用户主动休息 = skipped，不算漏训）
    day_plan: dict[str, dict] = {}
    actual_day_km: dict[str, float] = {}
    for a in pa_acts:
        day = dates.ts_to_date(a["start_ts"]).isoformat()
        actual_day_km[day] = actual_day_km.get(day, 0.0) + (a.get("distance_m") or 0) / 1000.0
    for pa in plan_actual:
        w = pa["w"]
        if w["date"] >= today.isoformat():
            continue
        d = day_plan.setdefault(w["date"], {"planned": 0.0, "actual": 0.0,
                                            "kinds": [], "all_skipped": True})
        d["planned"] += float(w.get("distance_km") or 0)
        d["kinds"].append(w.get("kind"))
        if w.get("status") != "skipped":
            d["all_skipped"] = False
        d["actual"] = actual_day_km.get(w["date"], 0.0)
    miss_events = []
    for d, v in sorted(day_plan.items()):
        if v["planned"] <= 0:
            continue
        base = {"date": d, "kind": "/".join(v["kinds"]),
                "planned_km": round(v["planned"], 1)}
        if v["all_skipped"]:
            miss_events.append({**base, "event": "skipped"})
        elif v["actual"] <= 0:
            miss_events.append({**base, "event": "missed"})
        elif v["actual"] < v["planned"] * 0.6:
            miss_events.append({**base, "event": "short",
                                "actual_km": round(v["actual"], 1)})
        elif v["actual"] > v["planned"] * 1.5:
            miss_events.append({**base, "event": "over",
                                "actual_km": round(v["actual"], 1)})

    applied = adjustment_repo.list_adjustments(plan["id"], status="applied", limit=500)
    add_count = sum(
        1 for a in applied if a.get("action") == "add_easy" and a.get("applies_date")
        and ws_start <= date.fromisoformat(a["applies_date"]) <= ws_end)
    try:
        from . import weather_service
        weather_brief = weather_service.coach_brief()
    except Exception:  # noqa: BLE001
        weather_brief = {"available": False}

    return {
        "today": today.isoformat(),
        "athlete": profile,
        "goal": {"name": goal.get("name"), "distance_m": goal.get("distance_m"),
                 "race_date": plan["race_date"],
                 "target_seconds": goal.get("target_seconds"), "vdot": vdot_val},
        "vdot": vdot_val,
        "race_in_days": (race_date - today).days,
        "plan": {"start_date": plan["start_date"], "race_date": plan["race_date"],
                 "total_weeks": plan["total_weeks"], "current_week": current_week + 1,
                 "current_phase": current_phase, "week_km": round(week_km, 1)},
        "paces": paces,
        "today_workout": today_workout,
        "today_workouts": today_workouts,
        "week_workouts": workouts,
        # 超过 [今天, +6] 的远期课（提示词在训练者要求大范围改课时追加展示）
        "future_workouts": future_workouts,
        "recent": recent,
        "recent_acts": recent_acts,
        "plan_actual": plan_actual,
        "plan_actual_extra": matching7["extra"],
        "health": health,
        "refs": refs,
        "pace_hr_trend": pace_hr_trend,
        "pace_hr_weekly": pace_hr_weekly,
        # 教练升级：个人画像 / 今日决策 / 刺激剖面 / 漏训事件 / 生活约束
        "athlete_model": model,
        "athlete_model_lines": athlete_model.describe(model) if model else [],
        "today_decision": decision,
        "stimulus": stim_profile,
        "miss_events": miss_events,
        "schedule_note": profile.get("schedule_note"),
        "weather": weather_brief,
        "extra_requested": extra_requested,
        "user_note": user_note,
        # 护栏上下文
        "guard": {
            "today": today, "race_date": race_date,
            "week_start": ws_start, "week_end": ws_end, "week_km": week_km,
            "workouts": plan_workouts, "paces": paces,
            "add_extra_count_this_week": add_count,
            "extra_requested": extra_requested,
            # plan_end 不在此设：日常建议/自动分析保持 [今天, +6] 窄窗；
            # 只有聊天改课请求显式放宽（见 chat()）
        },
    }


def _persist_batch(ctx: dict, output: CoachOutput, items: list[dict], guard_log: list[str],
                   model: str, prompt: dict, extra_requested: bool,
                   note: str = "") -> list[int]:
    """调整项逐条落库（pending），全被护栏丢弃时记录一条 keep 回退。返回 ids。"""
    plan = plan_repo.get_active_plan()
    plan_id = plan["id"]
    today = ctx["today"]
    output_json = output.model_dump(mode="json")
    input_json = {"system": prompt["system"], "user": prompt["user"]}
    ids: list[int] = []
    rows = []
    for it in items:
        rows.append({
            "plan_id": plan_id, "workout_id": it.get("planned_workout_id"),
            "applies_date": it["date"], "action": it["action"],
            "changes_json": it.get("changes"), "reason": it["reason"],
            "ai_model": model, "ai_input_json": input_json,
            "ai_output_json": output_json, "guardrail_log_json": guard_log,
            "status": "pending",
        })
    if not rows:
        rows.append({
            "plan_id": plan_id, "workout_id": None, "applies_date": today,
            "action": "keep", "changes_json": None,
            "reason": "AI 调整建议全部被护栏拦截，维持原计划",
            "ai_model": model, "ai_input_json": input_json,
            "ai_output_json": output_json, "guardrail_log_json": guard_log,
            "status": "pending",
        })
    for r in rows:
        ids.append(adjustment_repo.create_adjustment(r)["id"])
    key = _advice_key(today, extra_requested, note)
    kv_repo.set_app_state(
        key,
        jsonutil.dumps({
            "ids": ids, "summary": output.summary, "readiness": output.readiness,
            "key_signals": output.key_signals, "weekly_notes": output.weekly_notes,
            "guardrail_log": guard_log, "extra_requested": extra_requested,
            "model": model,
        }),
    )
    # 指针：读取侧（教练页/仪表盘/批准入口）只认「当日最新」，不必知道变体键
    kv_repo.set_app_state(_latest_key(today), key)
    return ids


RETRY_NUDGE = ("\n\n注意：上次回复未通过系统的 JSON 格式校验（字段缺失或类型不符），"
               "请重新输出一份完整 JSON，所有必填字段齐全、类型正确，不要输出解释文字。")

# 复述提示词的证据：弱模型（glm-4-flash 等）会把输出结构里的格式描述
# 或数据原文当成 reply 输出。这些特征短语只出现在提示词里，正常分析不会包含。
_ECHO_MARKERS = ("分析总结+", "像教练聊天", "分段清楚", "输出结构", "回复文字",
                 "json_object", "占位", "不要输出任何解释性文字")
_ECHO_NUDGE = ("\n\n注意：你刚才的回复把提示词里的格式说明/占位文字或数据列表原文复述了一遍，"
               "没有输出真正的分析。请直接以教练身份写回答正文：像真人教练聊天那样有温度，"
               "先回应训练者的状态，再给出你的判断与建议（详细、分段、300 字以上），"
               "不要复述任何提示词、字段描述或数据列表。")


def _reply_is_prompt_echo(reply: str, prompt_user: str = "") -> bool:
    """reply 疑似复述提示词/数据原文（而非真正的分析文字）。"""
    r = (reply or "").strip()
    if len(r) < 40:  # 占位符/短语级回复（如「…」「回复文字」）必然不是分析
        return True
    low = r.lower()
    if any(m in low for m in _ECHO_MARKERS):
        return True
    if prompt_user and len(r) > 100:
        # 回复行半数以上与 user 提示词中的数据行逐字相同 → 在抄数据而非分析
        u_lines = {l.strip() for l in prompt_user.splitlines() if len(l.strip()) > 12}
        r_lines = [l.strip() for l in r.splitlines() if len(l.strip()) > 12]
        if r_lines and u_lines and sum(1 for l in r_lines if l in u_lines) * 2 >= len(r_lines):
            return True
    return False


def _validated_no_echo(client, prompt: dict, cls):
    """ChatOutput 校验 + 复述检测：复述提示词/数据时附提示重试一次，仍复述则抛错不落库。

    （glm-4-flash 曾把 SYNC_ANALYSIS 输出结构里的格式描述原样当作 reply 输出——
    JSON 契约合法，逃过 _validated 校验，垃圾消息落库；此处兜底拦截。）
    """
    output = _validated(client, prompt, cls)
    if not hasattr(output, "reply"):
        return output
    if not _reply_is_prompt_echo(output.reply, prompt["user"]):
        return output
    log.warning("AI 回复疑似复述提示词/数据（%r），附提示重试一次", output.reply[:80])
    prompt2 = {**prompt, "user": prompt["user"] + _ECHO_NUDGE}
    output = _validated(client, prompt2, cls)
    if _reply_is_prompt_echo(output.reply, prompt2["user"]):
        raise RuntimeError("AI 连续两次复述提示词/数据原文而未产出分析内容，"
                           "已拦截该条消息（可稍后重试或更换模型）")
    return output


def _validated(client, prompt: dict, cls) -> "CoachOutput | ChatOutput":
    """调用 AI 并校验输出契约；格式不符时附提示重试一次，仍失败抛中文错误。"""
    def _call(user: str):
        return cls.model_validate(client.chat_json(prompt["system"], user, prompt["data"]))

    try:
        return _call(prompt["user"])
    except ValidationError as e:
        log.warning("AI 输出未通过 %s 校验（%s），附提示重试一次", cls.__name__, e.errors()[:2])
        try:
            return _call(prompt["user"] + RETRY_NUDGE)
        except ValidationError as e2:
            raise RuntimeError(
                f"AI 输出不符合契约，附格式提示重试后仍失败：{e2.errors()[:2]}") from e2


def request_advice(extra_requested: bool = False, user_note: str = "") -> dict:
    """触发一次 AI 建议（当日已有则直接返回缓存）。"""
    today = dates.today()
    cached = kv_repo.get_app_state(_advice_key(today.isoformat(), extra_requested, user_note))
    if cached:
        return get_snapshot()

    ctx = _gather(today, extra_requested, user_note)
    if ctx is None:
        raise RuntimeError("尚未创建训练计划，请先到“训练目标”页生成课表")

    client = _make_client(extra_requested)
    prompt = prompt_builder.build(ctx)
    output = _validated(client, prompt, CoachOutput)

    # 规则 9：请求加练但缺 add_extra_advice → 附提示重试一次
    if extra_requested and output.add_extra_advice is None:
        prompt2 = {**prompt, "user": prompt["user"]
                   + "\n\n注意：用户今天请求了加练，输出必须包含 add_extra_advice 字段。"}
        output = _validated(client, prompt2, CoachOutput)

    g = ctx["guard"]
    items, guard_log = guardrails.validate(output, guardrails.GuardContext(**g))
    model = getattr(client, "model", "mock")
    _persist_batch(ctx, output, items, guard_log, model, prompt, extra_requested, user_note)
    return get_snapshot()


def get_snapshot() -> dict:
    """教练页数据：今日建议（含缓存）+ 历史 + 运动员画像与今日决策（本地计算）。"""
    today_d = dates.today()
    today = today_d.isoformat()
    plan = plan_repo.get_active_plan()
    advice = None
    data = load_advice(today)
    if data:
        rows = [adjustment_repo.get_adjustment(i) for i in data.get("ids", [])]
        advice = {
            "summary": data.get("summary"), "readiness": data.get("readiness"),
            "key_signals": data.get("key_signals") or [],
            "weekly_notes": data.get("weekly_notes") or "",
            "guardrail_log": data.get("guardrail_log") or [],
            "extra_requested": bool(data.get("extra_requested")),
            "model": data.get("model"),
            "adjustments": [_row_view(r) for r in rows if r],
        }
    # 运动员画像 + 今日决策：本地规则计算，无 AI 成本（页面打开即可见）
    ds = decision_snapshot(today_d) if plan else None
    model = (ds or {}).get("model")
    decision = (ds or {}).get("decision")
    profile = profile_repo.get_profile() or {}
    return {
        "today": today,
        "has_active_plan": bool(plan),
        "advice": advice,
        "athlete_model_lines": athlete_model.describe(model) if model else [],
        "today_decision": decision,
        "schedule_note": profile.get("schedule_note") or "",
        "history": [_row_view(r) for r in adjustment_repo.list_adjustments(
            plan["id"] if plan else None, limit=30)],
    }


def _row_view(r: dict) -> dict:
    w = plan_repo.get_workout(r["workout_id"]) if r.get("workout_id") else None
    return {
        "id": r["id"], "applies_date": r.get("applies_date"), "action": r["action"],
        "changes": jsonutil.loads(r.get("changes_json")),
        "reason": r.get("reason"), "ai_model": r.get("ai_model"),
        "guardrail_log": jsonutil.loads(r.get("guardrail_log_json")),
        "status": r["status"], "created_at": r.get("created_at"),
        "decided_at": r.get("decided_at"), "workout_id": r.get("workout_id"),
        "workout": {"kind": w["kind"], "title": w["title"],
                    "distance_km": w.get("distance_km"),
                    "duration_min": w.get("duration_min"),
                    "pace_zone": w.get("pace_zone")} if w else None,
    }


def decide_advice(approve: bool) -> dict:
    """决定今日建议批次的 pending 项；批准则逐条应用到课表。

    只处理今日缓存批次（聊天提出的调整按消息单独决定，不在此扫入）。
    """
    plan = plan_repo.get_active_plan()
    if not plan:
        raise RuntimeError("没有活动计划")
    data = load_advice(dates.today().isoformat())
    ids = (data or {}).get("ids")
    if ids is None:  # 旧数据兼容：无缓存时取全部 pending
        rows = adjustment_repo.list_adjustments(plan["id"], status="pending", limit=200)
    else:
        rows = [r for i in ids if (r := adjustment_repo.get_adjustment(i))
                and r["status"] == "pending"]
    if not rows:
        raise RuntimeError("没有待处理的建议")
    applied = 0
    errors: list[str] = []
    for r in rows:
        if approve:
            try:
                _apply_row(plan, r)
                adjustment_repo.set_applied(r["id"])
                applied += 1
            except Exception as e:
                log.exception("应用调整 %s 失败", r["id"])
                errors.append(f"#{r['id']} {r['action']}: {e}")
        else:
            adjustment_repo.decide_adjustment(r["id"], "rejected")
    return {"applied": applied, "rejected": 0 if approve else len(rows),
            "errors": errors}


# 质量课特征（用于识别"标题/分段仍是旧质量课内容"的残留）
_QUALITY_TEXT_MARKERS = ("间歇", "阈值", "亚阈", "重复跑", "冲刺", "跨步",
                        "马拉松配速", "配速跑", "测试", "比赛")
_QUALITY_SEGMENT_TYPES = {"tempo", "reps", "strides"}
# AI 换类型时若没给新标题，按新 kind 兜底的规范课名（与引擎标题风格一致）
_KIND_FALLBACK_LABEL = {
    "T1": "双阈值·上（LT1 巡航阈）", "T": "阈值跑", "I": "间歇跑",
    "R": "重复跑", "M": "马拉松配速跑", "E": "轻松跑", "RECOVERY": "放松跑",
    "LR": "长距离", "STRENGTH": "力量训练", "CROSS": "交叉训练",
    "TUNEUP": "测试跑", "RACE": "比赛",
}


def _fallback_kind_title(w: dict, r: dict) -> str:
    """kind 变更且 AI 未给 title 时的兜底标题：规范课名 + 距离/时长。"""
    label = _KIND_FALLBACK_LABEL.get(w.get("kind"), w.get("kind") or "训练")
    dist = float(w.get("distance_km") or 0)
    dur = float(w.get("duration_min") or 0)
    if dist and dur:
        return f"{label}（教练调整 {dist:g}km / {dur:g} 分钟）"
    if dist:
        return f"{label}（教练调整 {dist:g}km）"
    if dur:
        return f"{label}（教练调整 {dur:g} 分钟）"
    return f"{label}（教练调整）"


def _align_workout_content(w: dict, r: dict, force: bool = False) -> None:
    """AI 把课改成轻松类（LR/E/RECOVERY）后，若标题/描述/分段还停留在原质量课
    内容上（如原「间歇 4×1200m」只改了 kind），自动对齐：
    标题换成长距离/轻松跑/放松跑，描述改为调整原因，旧分段清空。
    force=True（kind 刚变更且 AI 没给新标题）时无条件重写规范标题/描述——
    旧标题可能不含质量课标记（如「轻松跑」改成 RECOVERY 后仍叫轻松跑）。
    """
    kind = w.get("kind")
    if kind not in ("LR", "E", "RECOVERY"):
        return
    title = (w.get("title") or "").strip()
    if kind == "LR":
        need = "长距离" not in title
    else:
        desc = w.get("description") or ""
        text = title + " " + desc
        segs = w.get("segments_json")
        try:
            seg_list = jsonutil.loads(segs) if isinstance(segs, str) else (segs or [])
        except Exception:
            seg_list = []
        need = any(m in text for m in _QUALITY_TEXT_MARKERS) or bool(
            {s.get("type") for s in seg_list if isinstance(s, dict)} & _QUALITY_SEGMENT_TYPES)
    if not need and not force:
        return
    dist = float(w.get("distance_km") or 0)
    dur = float(w.get("duration_min") or 0)
    if kind == "LR":
        w["title"] = f"长距离 {dist:g}km" if dist else f"长距离 {dur:g} 分钟"
    elif kind == "RECOVERY":
        w["title"] = f"放松跑 {dur:g} 分钟" if dur else "放松跑"
    else:
        w["title"] = f"轻松跑 {dur:g} 分钟" if dur else "轻松跑"
    w["description"] = f"教练按你的要求调整：{r.get('reason') or '轻松跑'}"[:300]
    w["segments_json"] = None


# 引擎风格标题的数字模式（轻松跑/放松跑 N 分钟、长距离 Nkm）
_TITLE_NUM_RE = re.compile(r"^(轻松跑|放松跑|长距离)\s+(\d+(?:\.\d+)?)\s*(分钟|km|公里)")


def _refresh_title_numbers(w: dict) -> None:
    """类型没变但距离/时长变了时，引擎风格标题里的数字跟着刷新。

    如用户批准「90 分钟压到 60 分钟」后，标题若仍写「轻松跑 122 分钟」，
    日历与详情就会显示与批准内容矛盾的数字（只改了量、kind 不变时，
    _align 不会触发——这里按标题模式精确更新数字）。
    """
    kind = w.get("kind")
    if kind not in ("E", "RECOVERY", "LR"):
        return
    m = _TITLE_NUM_RE.match((w.get("title") or "").strip())
    if not m:
        return
    old_val = float(m.group(2))
    if m.group(3) == "分钟":
        dur = float(w.get("duration_min") or 0)
        if dur and abs(dur - old_val) > 0.1:
            w["title"] = f"{m.group(1)} {dur:g} 分钟"
    else:
        dist = float(w.get("distance_km") or 0)
        if dist and abs(dist - old_val) > 0.1:
            w["title"] = f"{m.group(1)} {dist:g}km"


def _zone_pace_fields(paces: dict, zone: str | None) -> tuple:
    """按引擎口径（plan_engine._mk_draft）把 zone 映射为落库配速字段：
    E 为带两端（slow 慢端），M/T1/T/I/R 为单值，无带/未知为 None。
    恢复课没有单独一档配速，AI 若给 zone=RECOVERY 即 E 配速，归到 E。"""
    if zone == "RECOVERY":
        zone = "E"
    if not zone or zone not in paces:
        return None, None
    if zone == "E":
        return paces[zone]["slow_s_km"], paces[zone]["fast_s_km"]
    return paces[zone], paces[zone]


# kind → 落库 pace_zone（一一对应）：恢复跑按原书口径就是 E 配速，归 E
_KIND_ZONE = {"E": "E", "RECOVERY": "E", "M": "M", "T1": "T1", "T": "T", "I": "I", "R": "R"}


def _apply_row(plan: dict, r: dict) -> None:
    action = r["action"]
    changes = jsonutil.loads(r.get("changes_json")) or {}
    if action == "keep":
        return
    if action in ("rest", "skip"):
        if r.get("workout_id"):
            plan_repo.set_workout_status(r["workout_id"], ADJUSTED_STATUS[action], None)
        return
    if action in ("modify", "decrease"):
        w = plan_repo.get_workout(r["workout_id"])
        if not w:
            raise RuntimeError("课表不存在")
        old_kind = w.get("kind")
        old_zone = w.get("pace_zone")
        ai_title = (changes.get("title") or "").strip()
        ai_desc = (changes.get("description") or "").strip()
        for k, v in changes.items():
            # 位置（日期/时段）不随 modify/decrease 落地：否则课会被挪到别的天
            # 而 week_index 还停在旧周，日历与课表对不上
            if k in w and k not in guardrails.PLACEMENT_KEYS:
                w[k] = v
        if w.get("kind") != old_kind:
            # 类型变更 → 界面文字/分段必须跟着换，否则日历格子与详情页残留
            # 旧课名旧描述（强度标签变了内容没变，用户看到「红标签写旧课」）。
            # AI 给了新 title/description 就直接用（prompt 已要求改形态时填写）；
            # 没给则覆盖为规范标题 + 调整原因描述（旧描述属于旧形态，无论
            # 是否非空都不能留——旧「LT2 巡航 5×5′」文案配 I 标签就是矛盾）。
            if w["kind"] in ("LR", "E", "RECOVERY"):
                _align_workout_content(w, r, force=not ai_title)
                if ai_title:
                    w["title"] = ai_title  # _align 可能按标记重写过，AI 标题优先
                if ai_desc:
                    w["description"] = ai_desc
                else:
                    w["description"] = f"教练按你的要求调整：{r.get('reason') or ''}"[:300]
            else:
                if not ai_title:
                    w["title"] = _fallback_kind_title(w, r)
                if not ai_desc:
                    w["description"] = f"教练按你的要求调整：{r.get('reason') or ''}"[:300]
            # 旧模板分段属于旧形态（如 T 巡航 5×5′），AI 未给新结构一律清空，
            # 详情页显示新描述而非旧分段
            w["segments_json"] = None
        elif action == "modify":
            _align_workout_content(w, r)   # 类型未变但原改轻松类后的残留清理
            _refresh_title_numbers(w)      # 引擎风格标题里的量数字同步刷新
        # 配速与结构同步（批23）：AI 调整契约没有配速字段，kind/zone 变了而
        # 落库配速不跟着换，日历弹窗「目标配速」就会与类型标签矛盾（#38 实证：
        # 短间歇 I 课残留 T 配速 3:55）。结构（kind/zone）一变化就按引擎口径
        # 重算 zone 与配速：质量/轻松类 zone 即 kind，LR 允许 E/M（无 E/M 时
        # 归 E），CROSS 等无强度带 → zone=None 并清空配速。
        if w.get("kind") != old_kind or w.get("pace_zone") != old_zone:
            k = w["kind"]
            if k in _KIND_ZONE:
                zone = _KIND_ZONE[k]
            elif k == "LR":
                zone = w.get("pace_zone") if w.get("pace_zone") in ("E", "M") else "E"
            else:
                zone = None
            w["pace_zone"] = zone
            w["pace_slow_s_km"], w["pace_fast_s_km"] = _zone_pace_fields(
                vd.pace_table(float(plan["vdot"])), zone)
        w["source"] = "ai"
        w["adjustment_id"] = r["id"]
        plan_repo.update_workout(r["workout_id"], w)
        return
    if action == "shift":
        w = plan_repo.get_workout(r["workout_id"])
        if not w:
            raise RuntimeError("课表不存在")
        nd = date.fromisoformat(changes["date"])
        w["date"] = nd.isoformat()
        w["week_index"] = (nd - date.fromisoformat(plan["start_date"])).days // 7
        w["source"] = "ai"
        w["adjustment_id"] = r["id"]
        plan_repo.update_workout(r["workout_id"], w)
        return
    if action == "add_easy":
        d = date.fromisoformat(r["applies_date"])
        kind = changes.get("kind") or "E"
        dur = changes.get("duration_min") or 30.0
        dist = changes.get("distance_km")
        zone = changes.get("pace_zone") or ("E" if kind != "CROSS" else None)
        paces = vd.pace_table(float(plan["vdot"]))
        if not dist:
            dist = round(dur * 60 / paces["E"]["slow_s_km"], 1)
        # 加练同样落 canonical 配速（E 带两端，其余单值），日历弹窗不用现算 fallback
        slow, fast = _zone_pace_fields(paces, zone)
        slot = int(changes.get("slot") or 1)
        title = "加练 · 放松晚跑（二练）" if slot == 2 else f"加练 · {kind}"
        w = {
            "plan_id": plan["id"], "date": r["applies_date"], "slot": slot,
            "week_index": (d - date.fromisoformat(plan["start_date"])).days // 7,
            "phase": _phase_for_week(plan, (d - date.fromisoformat(plan["start_date"])).days // 7),
            "kind": kind, "title": title, "description": r["reason"],
            "distance_km": dist, "duration_min": dur,
            "pace_zone": zone,
            "pace_slow_s_km": slow, "pace_fast_s_km": fast, "target_hr_zone": None,
            "source": "ai", "adjustment_id": r["id"], "status": "planned",
            "completed_activity_id": None, "segments_json": None,
        }
        plan_repo.upsert_workout(w)
        return
    raise RuntimeError(f"未知动作 {action}")


# ---------------- 教练聊天 ----------------

def _persist_chat_items(ctx: dict, items: list[dict], guard_log: list[str],
                        model: str, prompt: dict, output: ChatOutput) -> list[int]:
    """聊天提出的调整逐条落库（pending，不写今日缓存）。

    无论训练者语气多坚决（user_requested），改课一律先征求同意：
    落库后等训练者在聊天里点「批准」才应用到课表（见 decide_chat_adjustments）。
    """
    plan = plan_repo.get_active_plan()
    input_json = {"system": prompt["system"], "user": prompt["user"]}
    output_json = output.model_dump(mode="json")
    ids = []
    for it in items:
        r = adjustment_repo.create_adjustment({
            "plan_id": plan["id"], "workout_id": it.get("planned_workout_id"),
            "applies_date": it["date"], "action": it["action"],
            "changes_json": it.get("changes"), "reason": it["reason"],
            "ai_model": model, "ai_input_json": input_json,
            "ai_output_json": output_json, "guardrail_log_json": guard_log,
            "status": "pending",
        })
        ids.append(r["id"])
    return ids


def _apply_profile_updates(updates: dict) -> dict:
    """聊天提出的档案更新：仅允许已知键 + 取值范围钳制。返回实际应用的更新。"""
    from ..ai.contracts import PROFILE_UPDATE_KEYS, PROFILE_UPDATE_RANGES
    clean: dict = {}
    for k in PROFILE_UPDATE_KEYS:
        if k not in updates or updates[k] is None:
            continue
        v = updates[k]
        if k == "sex":  # 枚举校验：库内只存 male/female
            if v not in ("male", "female"):
                continue
            clean[k] = v
            continue
        rng = PROFILE_UPDATE_RANGES.get(k)
        if rng:
            try:
                v = float(v)
            except (TypeError, ValueError):
                continue
            lo, hi = rng
            if not (lo <= v <= hi):
                continue
            v = int(v) if k == "birth_year" else round(v, 1)
        else:
            v = str(v).strip()[:100]
            if not v:
                continue
        clean[k] = v
    if clean:
        profile_repo.upsert_profile(clean)
    return clean


def _chat_message_view(m: dict) -> dict:
    ids = jsonutil.loads(m.get("adjustment_ids_json")) or []
    rows = [_row_view(r) for i in ids if (r := adjustment_repo.get_adjustment(i))]
    return {
        "id": m["id"], "role": m["role"], "content": m["content"],
        "created_at": m.get("created_at"), "model": m.get("model"),
        # chat=普通对话；sync_analysis=同步后自动分析（前端展示标记不同）
        "kind": m.get("kind") or "chat",
        "adjustment_ids": ids,
        "adjustments": rows,
        # 强制要求的调整已自动生效（全部 applied）→ 前端不再显示批准按钮、文案改为已执行
        "auto_applied": bool(rows) and all(r["status"] == "applied" for r in rows),
        "profile_updates": jsonutil.loads(m.get("profile_updates_json")) or {},
    }


def get_chat_history(limit: int = 100) -> list[dict]:
    """聊天记录（时间正序）；只含未被「清空对话」隐藏的消息。"""
    return [_chat_message_view(m) for m in reversed(chat_repo.list_messages(limit, visible_only=True))]


def clear_chat_history() -> dict:
    """清空聊天显示并开启新对话（保留记忆）：消息软隐藏，AI 上下文仍读取全部消息。"""
    n = chat_repo.hide_all_messages()
    log.info("清空对话：隐藏 %d 条消息（AI 上下文记忆保留）", n)
    return {"hidden": n}


# ---- 聊天质量门控（第十四批） ----
# 真实用户反馈「每轮对话都有一点牛头不对马嘴」：模型常把「最近一次训练复盘」
# 当默认答案——用户问水平/成绩/改课，它却长篇分析今天那堂跑。对策：
# 1) 提示词「答题铁律」（prompt_builder CHAT_SYSTEM_PROMPT）按意图分类作答；
# 2) 这里做服务端意图判定，回复明显没接住问题时附针对性提示重试一次。
_ESTIMATE_WORDS = ("能跑多少", "预估", "估计", "水平", "成绩", "预测", "等效",
                   "现在跑", "跑多少", "评估", "vdot", "VDOT")
_PLAN_WORDS = ("调整", "改成", "换成", "挪", "移到", "推到", "提前到", "延后",
               "取消", "删除", "删掉", "去掉", "加练", "多跑", "不跑", "休息一天",
               "别排", "暂停", "这周不跑", "课表安排", "力量训练", "长距离", "放掉")
_QUESTION_WORDS = ("怎么", "如何", "什么", "为什么", "需要注意")
_KNOWLEDGE_WORDS = ("为什么", "怎么", "如何", "什么", "营养", "碳水", "蛋白质",
                    "伤病", "受伤", "酸痛", "恢复期", "恢复多久", "睡多久", "多久",
                    "标准", "研究", "最新", "备赛", "减量", "能量胶", "补给",
                    "拉伸", "跑姿", "热身", "比赛策略", "心率区", "阈值", "间歇",
                    "配速训练", "该怎么", "该不该", "能不能", "吃多少",
                    # 等级/达标/纪录类（2026-10 增强）：归入知识问题以触发已有的
                    # 联网检索——标准数值属于外部事实，必须去查，不能凭记忆报
                    "等级", "达标", "精英级", "大众选手", "运动员等级", "纪录", "记录线")

# 质疑类词：训练者在反驳我上一条回复里的某个结论（真实对话「你在乱说啥」后
# 教练答成了另一件不相干的事）。命中即进质疑门控。
# 纯打招呼（没有问句、没有请求）：真人一句问候就完了
_GREETING_RE = re.compile(
    r"^\s*(?:你好|您好|哈喽|嗨|hi|hello|hey|早|早上好|早安|晚上好|晚安|在吗|在么|"
    r"在不在|忙吗)[\s!！。.~～,，、]*$", re.IGNORECASE)


def _is_greeting(text: str) -> bool:
    return bool(_GREETING_RE.match((text or "").strip()))


_CHALLENGE_WORDS = ("乱说", "胡说", "瞎说", "你确定", "确定吗", "不对", "不是这样",
                    "错了", "什么鬼", "谁说的", "哪有", "离谱", "搞错", "别骗",
                    "真的假的", "你认真的")
# 质疑回复里出现这些词 = 已在「复述被质疑的结论 → 重新核对 → 明确表态」，
# 放行；都没有就说明它又漂走了
_ACK_WORDS = ("我错", "抱歉", "对不起", "更正", "确实不", "我记错", "我说错",
              "我核对", "重新核", "我坚持", "我保留", "是我搞错", "你说得对",
              "你是对的", "我重算", "我再确认")

# 等级标/标准/纪录类问题：这类数值属于外部事实，AI 记忆不可靠。
# 只用指向明确的外部标准词——泛化的「标准」交给上面 _KNOWLEDGE_WORDS 触发联网检索，
# 不放进来，免得无关问题也被塞一句「标准我记不准」的提示。
# 与 prompt_builder.STANDARD_WORDS 同一份（题面注入标准表时用同一判据）。
_STANDARD_WORDS = prompt_builder.STANDARD_WORDS

# 回复里「断言一个等级标准数值」的形态，例如实测到的「半马二级（1小时20分）」。
# 只认「等级词 + 系词/括号 + 成绩」这种断言式——「按你说的二级 1:17」这种
# 转述训练者给的值不会命中（系词缺失），避免误伤。
# 不含「纪录」：「你的 10K 纪录是 35:38」引自【近一年最佳成绩】，是有据的。
_STD_CLAIM_RE = re.compile(
    r"(国际级运动健将|运动健将|一级运动员|二级运动员|三级运动员|一级|二级|三级|"
    r"精英级|等级|达标)(?:的)?(?:标准|成绩|线|达标线)?\s*"
    r"(?:（[^）]{0,12}）)?\s*"
    r"(?:是|为|：|:|（|\()\s*"
    r"(?:约|大约|差不多)?\s*"
    r"(\d{1,2}\s*[:：]\s*\d{2}|\d+\s*小时\s*\d+\s*分|\d+\s*分\s*\d+\s*秒)")

# 同一句里紧跟其后的自我更正 → 该数值是「复述自己上一条的错」，不是新断言
_STD_CLAIM_FIX_RE = re.compile(r"记错|搞错|说错|说反|正确的是|更正|修正|应为|才对")
# 同一句里数值前面就带着「我刚才说…」= 明摆着的引述，也不算新断言
_STD_CLAIM_QUOTE_RE = re.compile(r"我刚才|上一条|上次说|我之前说|我说过|我原话|我上句")


# 「数字+单位 … 低于/超过 … 数字+单位」且方向与数值相反 → 自相矛盾的句子。
# 真实病句：「实际跑量 64.6km 远低于计划 36.1km」（64.6 明明大于 36.1）；
# 只匹配同一单位的两个数字，宁可漏报不要误报。
_CONTRA_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(km|公里|分钟|小时)\s*[^。；;！!？?\n]{0,16}?"
    r"(远低于|低于|少于|不及|远高于|高于|多于|超过|超出|超额)\s*[^。；;！!？?\n]{0,16}?"
    r"(\d+(?:\.\d+)?)\s*(km|公里|分钟|小时)")
_CONTRA_DOWN = ("远低于", "低于", "少于", "不及")

# 无调整时不该出现的批准话术（闲聊/咨询/复盘也挂这句，是「模板感」的主要来源）
_APPROVAL_RE = re.compile(r"\n*[^\n]*(?:请确认后点(?:击)?批准生效)[^\n]*\s*$")


def _reply_contradiction(reply: str) -> str | None:
    """回复里「数字与用词方向相反」的句子；返回该句片段，没有则 None。"""
    for m in _CONTRA_RE.finditer(reply or ""):
        a, ua, word, b, ub = m.groups()
        if ua != ub:
            continue
        x, y = float(a), float(b)
        if (word in _CONTRA_DOWN and x > y) or (word not in _CONTRA_DOWN and x < y):
            return m.group(0).strip()
    return None


def _strip_approval_line(reply: str) -> str:
    """没给出任何调整时剥掉结尾的「请确认后点批准生效」。"""
    return _APPROVAL_RE.sub("", reply or "").rstrip()


_TIME_FORMS = (
    re.compile(r"^(\d{1,2})\s*[:：]\s*(\d{2})\s*[:：]\s*(\d{2})$"),
    re.compile(r"^(\d{1,2})\s*[:：]\s*(\d{2})$"),
    re.compile(r"^(\d+)\s*小时\s*(\d+)\s*分(?:(\d+)\s*秒)?$"),
    re.compile(r"^(\d+)\s*分\s*(\d+)\s*秒$"),
)


def _time_to_seconds(txt: str) -> int | None:
    """把「1:17:30」「1小时17分」「77分」统一成秒；认不出返回 None。"""
    s = (txt or "").strip()
    for i, rx in enumerate(_TIME_FORMS):
        m = rx.match(s)
        if not m:
            continue
        g = m.groups()
        if i == 0:
            return int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2])
        if i == 1:
            return int(g[0]) * 3600 + int(g[1]) * 60
        if i == 2:
            return int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2] or 0)
        return int(g[0]) * 60 + int(g[1])
    return None


def _level_expected(word: str, table: dict[str, str]) -> str | None:
    """「二级」→ 表里二级运动员的成绩；表里没有这一级则 None。"""
    if word in table:
        return table[word]
    for key, val in table.items():
        if key.startswith(word):
            return val
    return None


def _standard_claim(reply: str, allow: set[str] | None = None) -> str | None:
    """回复里断言了某个等级标准的具体成绩；返回该片段，没有则 None。

    allow 是有据可查的标准值集合（【等级标准参考】块）——与其中任一条相差
    不超过 60 秒（引用时四舍五入到分钟）就不算编造。等级名与数值还要配对：
    实测模型把二级的数值挂到一级头上（「半马二级（一级运动员）是 1:11:30」），
    只检查「这个数在不在表里」拦不住这种张冠李戴。

    实测过：即使题面明写「不要报标准数字」，glm-4.7-flash 仍会写出
    「半马二级（1小时20分）」——所以这条必须靠代码拦，不能只靠提示词。

    例外：同一句里紧接着自己更正（「…1:30，是我记错了，正确的是…」）算复述旧错，
    不算断言——铁律要求被质疑时先原样复述上一句，复述里必然带着那个错值。
    """
    refs = [s for s in (_time_to_seconds(t) for t in (allow or ())) if s is not None]
    table = prompt_builder.level_standard_map()
    for m in _STD_CLAIM_RE.finditer(reply or ""):
        got = _time_to_seconds(m.group(2))
        if got is None:
            continue
        exp_txt = _level_expected(m.group(1), table)
        if exp_txt is not None:
            exp = _time_to_seconds(exp_txt)
            if exp is not None and abs(got - exp) <= 60:
                continue
        elif any(abs(got - r) <= 60 for r in refs):
            continue
        tail = re.split(r"[。；;！!？?\n]", (reply or "")[m.end():], maxsplit=1)[0][:40]
        if _STD_CLAIM_FIX_RE.search(tail):
            continue
        head = re.split(r"[。；;！!？?\n]", (reply or "")[:m.start()])[-1][-24:]
        if _STD_CLAIM_QUOTE_RE.search(head):
            continue
        return m.group(0).strip()
    return None


def _ask_standard(text: str) -> bool:
    """这条消息是否在问外部等级/标准/纪录类数值。"""
    return any(w in (text or "") for w in _STANDARD_WORDS)



def _chat_intent(text: str) -> set[str]:
    """用户消息粗意图（供门控与联网检索决策；不追求精确，宁缺勿乱）。"""
    intent: set[str] = set()
    if any(w in text for w in _ESTIMATE_WORDS):
        intent.add("estimate")
    if any(w in text for w in _PLAN_WORDS):
        intent.add("plan")
    if any(w in text for w in _KNOWLEDGE_WORDS):
        intent.add("knowledge")
    return intent


def _chat_answer_nudge(text: str, output: ChatOutput, web: bool = False) -> str | None:
    """回复没接住问题的针对性提示；返回 None 表示接住了。

    多条同时命中时合并成一次重试（只重试一次，分开返回会漏掉后面的门控）。
    门控按严重程度排序：编标准值 > 数字自相矛盾 > 无视质疑 > 答跑题。
    """
    intent = _chat_intent(text)
    reply = output.reply or ""
    challenged = any(w in text for w in _CHALLENGE_WORDS)
    nudges: list[str] = []

    # 编外部标准值（实测复现，提示词拦不住）：本轮没有联网结果时，凡是断言
    # 等级标准的成绩都视为不可信——除非它正好等于训练者提供过的标准表里的数值。
    # 被质疑时也检查：实测「你在乱说啥」那一轮，模型重新核对后又把「半马二级的标准
    # 是 1:30」重复了一遍，标准值还是错的。
    if (_ask_standard(text) or challenged) and not web:
        claim = _standard_claim(reply, allow=prompt_builder.level_standard_times())
        if claim:
            nudges.append(
                "注意：本轮没有联网检索结果，但你的回复里断言了一个标准成绩——「" + claim +
                "」。这个数字不是从【等级标准参考】里来的，是你凭记忆写的，最严重的错误就出在这里。"
                "请重写 reply：要么改用【等级标准参考】块里的数值（那是训练者本人提供的），"
                "要么如实说「这个标准的准确数值我记不准，不敢给你一个可能是错的数」，"
                "改用训练者自己【当前水平预估】【近一年各距离最佳成绩】里的成绩说明他现在能跑多少。"
                "（若这句是你在原样复述自己上一条被质疑的结论，复述可以保留，"
                "但复述之后必须明确纠正，不能再把同一个错值当成核对结果写出来。）")

    # 数字方向说反（真实病句「实际跑量 64.6km 远低于计划 36.1km」）
    bad = _reply_contradiction(reply)
    if bad:
        nudges.append(
            "注意：你的回复里有一句数字与用词方向相反——「" + bad + "」。"
            "请重新核对这一句：实际值大于计划值是「超额完成」，小于计划值才是「没跑够」；"
            "时间越短越快、配速数字越小越快。改正后重写整条回复，其余内容可保留。")

    # 训练者在质疑上一条回复，回复却没有「复述被质疑的结论 → 重新核对 → 明确表态」
    if any(w in text for w in _CHALLENGE_WORDS) and not any(w in reply for w in _ACK_WORDS):
        nudges.append(
            "注意：训练者这句话是在质疑你上一条回复里的某个结论。不要换话题、不要重新泛泛复盘。"
            "reply 开头先原样复述他质疑的那句话（「我刚才说…」），然后重新核对"
            "（对着【】块里的数字重算，或把逻辑重推一遍），最后明确表态——"
            "「我核对了一遍，是我说错了，正确的是…」或「我保留这个判断，依据是…」。"
            "若那个结论涉及等级标准/纪录/他人成绩这类你记忆里的东西而没有权威来源，"
            "直接承认记不准、不要硬给数字。")

    # 问水平/成绩：reply 必须给具体成绩/VDOT/明确说数据不足，否则是跑题复盘
    if "estimate" in intent:
        has_number = bool(re.search(r"\d{1,2}[:：]\d{2}", reply)) or "VDOT" in reply
        has_decline = any(w in reply for w in ("不足", "无法", "缺少", "样本"))
        if not (has_number or has_decline):
            nudges.append(
                "注意：训练者刚才问的是他现在的成绩/水平（如「5K 能跑多少、"
                "各项成绩水平、预估 VDOT」）。请直接引用【当前水平预估】与"
                "【近一年各距离最佳成绩】里的具体数字作答（先给结论，例如"
                "「你现在 5K 大约 20:30，等效 VDOT 50」），依据一两句即可；"
                "不要再写当天训练复盘，也不要给模糊话。若数据确实不足，明说"
                "缺什么、跑几次后能补。")

    # 改课请求（非「怎么/如何」疑问句）：必须 user_requested=true 且有落地动作
    if ("plan" in intent and not any(w in text for w in _QUESTION_WORDS)
            and not (output.user_requested and output.adjustments)):
        nudges.append(
            "注意：训练者这条消息看起来是在要求调整课表/训练安排"
            "（改/挪/取消/增减课或休息等）。请按改课请求处理：user_requested=true"
            " 并给出具体 adjustments（含每条 reason）；做不到的部分用 reason 说明"
            "并给替代安排。若你判断他其实是在咨询而非要求改课，就直接回答咨询"
            "本身、user_requested=false。两种情况都不许写与问题无关的训练复盘。")

    # 纯打招呼：真人一句问候就完；实测模型把整周课表铺一遍、末尾再挂一句
    # 「请确认后点批准生效」，既像机器人又没回答任何问题
    if _is_greeting(text) and len(reply) > 160:
        nudges.append(
            "注意：训练者只是打了个招呼，没有提出任何问题或要求。请把 reply 压到"
            "两三句以内（问候 + 今天状态或明天的安排一句话即可），不要铺整周课表、"
            "不要逐日罗列、不要给调整方案、不要写「请确认后点批准生效」。"
            "他要是想知道计划，会自己问。")

    return "\n\n".join(nudges) if nudges else None


def _maybe_web_search(text: str) -> list[dict] | None:
    """知识类问题且用户开启联网检索（智谱 search_std ≈0.01 元/次）→ 检索。

    失败返回 None 并记日志（降级为纯知识回答，不阻断对话）。
    """
    from . import settings_service
    if not settings_service.get_ai_web_search():
        return None
    if settings_service.is_mock_mode():
        return None
    if settings_service.get_ai_provider() != "zhipu":
        return None
    intent = _chat_intent(text)
    if "knowledge" not in intent:
        return None
    try:
        from ..ai.web_search import zhipu_search
        results = zhipu_search(text, settings_service.get_ai_key("zhipu") or "")
        log.info("联网检索「%s」→ %d 条结果", text[:50], len(results))
        return results or None
    except Exception as e:
        log.warning("联网检索失败，降级为知识回答：%s", e)
        return None


def _on_demand_data(today: date, message: str) -> dict | None:
    """AI 教练的「读运动数据」工具：消息里有时间范围 + 数据查询词时查本地库。

    默认上下文只带近 30 天活动 / 近 14 天健康；问到更早的月份、「总跑量」等
    就由这里解析时间范围并直接从 SQLite 查出汇总与逐次明细，注入提示词。
    非查询类消息返回 None（不增加 prompt 体积）。
    """
    from ..domain import data_query
    q = data_query.parse_query(message, today)
    if not q:
        return None
    if q.get("all_time") and not q["ranges"]:
        start_d = today - timedelta(days=3650)
        end_d = today
        label = q["label"]
    else:
        ranges = q["ranges"]
        start_d = min(date.fromisoformat(r["start"]) for r in ranges)
        end_d = max(date.fromisoformat(r["end"]) for r in ranges)
        label = q["label"]
    # list_activities 的 end_date 为闭区间（内部取当天 24 点开区间上界）
    acts = [a for a in activity_repo.list_activities(
        start_d.isoformat(), end_d.isoformat(), limit=3000)
        if (a.get("distance_m") or 0) > 0]
    rows = []
    for a in acts:
        rows.append({
            "date": dates.ts_to_date(a["start_ts"]).isoformat(),
            "name": a.get("name") or "",
            "distance_km": round((a.get("distance_m") or 0) / 1000.0, 2),
            "duration_min": round((a.get("duration_s") or 0) / 60.0, 1),
            "avg_pace_s_km": round(a["avg_pace_s_km"], 1) if a.get("avg_pace_s_km") else None,
            "avg_hr": a.get("avg_hr"),
            "max_hr": a.get("max_hr"),
            "feel": a.get("feel"),
            "rpe": a.get("rpe"),
        })
    totals = None
    if rows:
        total_dist = sum(r["distance_km"] for r in rows)
        total_dur = sum(r["duration_min"] for r in rows)
        hr_vals = [r["avg_hr"] for r in rows if r.get("avg_hr")]
        longest = max(rows, key=lambda r: r["distance_km"])
        totals = {
            "count": len(rows),
            "km": round(total_dist, 1),
            "hours": round(total_dur / 60.0, 1),
            "avg_pace_s_km": round(total_dur * 60 / total_dist, 1) if total_dist else None,
            "avg_hr": round(sum(hr_vals) / len(hr_vals), 1) if hr_vals else None,
            "longest_km": longest["distance_km"],
            "longest_date": longest["date"],
        }
    health_rows = health_repo.get_health(start_d.isoformat(), end_d.isoformat())
    health = None
    if health_rows:
        def _avg(key):
            vals = [h[key] for h in health_rows if h.get(key) is not None]
            return round(sum(vals) / len(vals), 1) if vals else None
        sleep_h = [h["sleep_duration_s"] / 3600 for h in health_rows
                   if h.get("sleep_duration_s")]
        health = {
            "days": len(health_rows),
            "avg_sleep_h": round(sum(sleep_h) / len(sleep_h), 1) if sleep_h else None,
            "avg_hrv_ms": _avg("hrv_avg_ms"),
            "avg_resting_hr": _avg("resting_hr"),
            "avg_stress": _avg("stress_avg"),
        }
    if not rows and not health:
        return None
    return {
        "label": label,
        "start": start_d.isoformat(),
        "end": end_d.isoformat(),
        "activities": rows[:40],     # 最新在前，最多 40 条（更多时注明总数）
        "truncated": len(rows) > 40,
        "totals": totals,
        "health": health,
    }


_LIVE_REFRESH_WORDS = (
    "最新", "刚跑", "刚刚", "实时", "同步", "读取", "拉取", "接口", "端口",
    "数据源", "手表", "佳明", "garmin", "高驰", "coros", "今天状态", "今天的状态",
)
LIVE_REFRESH_COOLDOWN_S = 60
LIVE_REFRESH_TS_KEY = "coach:last_live_refresh_ts"


def _wants_live_refresh(message: str) -> bool:
    low = (message or "").lower()
    return any(w in low for w in _LIVE_REFRESH_WORDS)


def _maybe_live_refresh(message: str) -> dict | None:
    """AI 教练借助数据源端口读最新数据：问题涉及最新/手表/数据源时，经当前
    适配器（佳明官方 Personal API / 佳明账号 / 高驰 MCP）轻量拉取最近 48 小时
    活动与 2 天健康；60 秒冷却避免连续对话反复打接口。失败不阻断聊天。"""
    from . import settings_service
    if settings_service.is_mock_mode() or not _wants_live_refresh(message):
        return None
    label = settings_service.DATA_SOURCE_LABELS.get(
        settings_service.get_data_source(), settings_service.get_data_source())
    now = time.time()
    try:
        last = float(kv_repo.get_app_state(LIVE_REFRESH_TS_KEY) or 0)
    except (TypeError, ValueError):
        last = 0.0
    if now - last < LIVE_REFRESH_COOLDOWN_S:
        return {"ok": True, "source_label": label, "activities": 0, "activities_new": 0,
                "health_days": 0, "recently_refreshed": True}
    try:
        from ..garmin import sync_service
        stats = sync_service.refresh_recent(hours=48)
        kv_repo.set_app_state(LIVE_REFRESH_TS_KEY, str(now))
        return {"ok": True, **(stats or {}),
                "source_label": (stats or {}).get("source_label") or label}
    except Exception as e:  # 接口失败退化为本地库数据继续回答
        log.warning("教练实时读取数据源失败（降级为本地库数据）: %s", e)
        return {"ok": False, "source_label": label, "error": str(e)}


def chat(message: str) -> dict:
    """教练聊天：主观意愿/健康数据 → 回复 + 可批准的调整 + 档案更新。"""
    from . import settings_service
    from ..services import plan_service
    message = (message or "").strip()
    if not message:
        raise RuntimeError("消息不能为空")
    today = dates.today()
    # 先按需经数据源接口刷新最新数据，再采集上下文（新活动/健康才能进 prompt）
    live_refresh = _maybe_live_refresh(message)
    try:
        from . import weather_service
        weather_service.maybe_refresh_for_chat(message)
    except Exception:  # noqa: BLE001 —— 天气失败不影响聊天
        pass
    ctx = _gather(today, False, message)
    if ctx is None:
        raise RuntimeError("尚未创建训练计划，请先到“训练目标”页生成课表")
    ctx["live_refresh"] = live_refresh
    ctx["ability"] = _ability_for_chat(today)
    # 训练者这条消息像改课请求 → 提示词附上远期课表（+7 天至比赛），
    # AI 才能针对未来任意周给出带正确 id/日期的调整建议
    ctx["show_full_plan"] = "plan" in _chat_intent(message)
    # AI 教练的「读运动数据」：问到指定时间段/总跑量时按需查库，注入精确数据块
    ctx["data_query"] = _on_demand_data(today, message)
    # 等级/标准/纪录类问题且联网没查到 → 提示词里明写「本轮无权威数据源」，
    # 堵住「凭记忆报一个标准值再拿它推差距」
    ctx["ask_standard"] = _ask_standard(message)

    web = _maybe_web_search(message)
    prompt = prompt_builder.build_chat(ctx, chat_repo.list_messages(limit=50), web=web)
    if settings_service.is_mock_mode():
        user_row = chat_repo.create_message("user", message)
        coach_row = chat_repo.create_message(
            "coach", "（模拟模式）收到！真实模式下我会结合你的健康数据与课表来回答。")
        return {"user_message": user_row, "reply": _chat_message_view(coach_row)}

    client = _limit_client_tokens(_make_client(False), CHAT_MAX_TOKENS)
    log.info("教练聊天调用开始（模型 %s，消息 %d 字%s）",
             getattr(client, "model", "?"), len(message),
             "，联网检索已开启" if web else "")
    t0 = time.monotonic()
    output = _validated_no_echo(client, prompt, ChatOutput)
    # 质量门控：没接住问题（答成跑题复盘）→ 针对性提示重试一次
    nudge = _chat_answer_nudge(message, output, web=bool(web))
    if nudge:
        log.warning("聊天回复疑似跑题（意图门控），附提示重试一次")
        output = _validated_no_echo(
            client, {**prompt, "user": prompt["user"] + nudge}, ChatOutput)
    log.info("教练聊天调用返回，耗时 %.1fs", time.monotonic() - t0)

    # 调整建议走与日常建议相同的护栏。聊天放宽了可调整的日期范围（plan_end=
    # 比赛日 → AI 可定点/大范围改到整张未来课表）；用户明确要求改课
    # （user_requested）时进入强制模式：护栏不丢弃，降强度/调课表落地
    # （见 guardrails.force）——但只是“建议更慷慨”，绝不自动改课表
    fake = CoachOutput(summary="chat", readiness="ok", key_signals=[],
                       adjustments=output.adjustments, add_extra_advice=None, weekly_notes="")
    items, guard_log = guardrails.validate(
        fake, guardrails.GuardContext(**ctx["guard"], force=bool(output.user_requested),
                                      plan_end=ctx["guard"]["race_date"]))
    model = getattr(client, "model", "mock")
    ids = _persist_chat_items(ctx, items, guard_log, model, prompt, output)

    profile_applied = _apply_profile_updates(output.profile_updates or {})
    rebuild_info = None
    if output.rebuild_plan:  # 档案更新或配速-心率趋势均可触发重估（refresh 自带 |Δ|≥0.2 门槛）
        try:
            refreshed = plan_service.refresh_active_plan()
            if refreshed:
                rebuild_info = {"vdot": refreshed["target_vdot"], "source": "ability"}
        except Exception as e:  # 同步失败不阻断聊天
            log.warning("聊天触发课表配速同步失败: %s", e)

    reply = output.reply
    if web:
        reply += "\n\n（部分内容基于联网检索的最新信息，来源见正文 [编号]。联网检索按次计费，设置里可关。）"
    dropped = len(output.adjustments) - len(items)
    if dropped:
        reply += f"\n\n⚠️ 其中 {dropped} 条调整未通过安全护栏被忽略。"
    if ids:
        reply += ("\n\n✍️ 调整方案已列在上方（每条都写了理由）。在你点「✓ 批准」之前，"
                  "课表不会变动；确认后我才逐项应用到日历，点「✖ 拒绝」则维持原计划。")
    else:
        # 闲聊/咨询/复盘不该出现批准话术（真实对话里用户只发「你好」，回复也挂着
        # 这句，是「模板感」的主要来源）
        reply = _strip_approval_line(reply)
    user_row = chat_repo.create_message("user", message)
    coach_row = chat_repo.create_message(
        "coach", reply, adjustment_ids=ids, profile_updates=profile_applied, model=model)
    return {"user_message": user_row, "reply": _chat_message_view(coach_row),
            "guardrail_log": guard_log, "profile_updates": profile_applied,
            "rebuild": rebuild_info}


ANALYSIS_LOOKBACK_DAYS = 14  # 兜底分析只看游标之后近这些天内的活动


def auto_analyze_new_activities(new_acts: list[tuple[str, int]] | None = None,
                                client=None) -> dict | None:
    """同步后有新训练数据 → 自动生成分析总结 + 未来几天建议（教练消息）。

    new_acts=None 时自行兜底：从库里找 start_ts > 游标 且落在近
    ANALYSIS_LOOKBACK_DAYS 天内的 garmin 活动——上一轮同步导入了活动但分析
    失败/被跳过（当时无计划、AI 出错、进程中断）的，本轮同步自然补上，
    不再依赖 new_acts 恰好同轮传入。带 new_acts（旧调用）时语义不变。
    去重游标 last_analysis_act_ts 存 sync_state meta：已分析过的不重复分析
    （同步多次不重复计费）；游标只在分析成功后才推进，失败下轮重试。
    mock 模式不触发。返回 None 表示无需分析；AI 失败抛异常由调用方降级
    （同步本身不受影响）。
    """
    from ..db.repos import sync_repo
    from . import settings_service
    if settings_service.is_mock_mode():
        return None
    state = sync_repo.get_sync_state("garmin")
    meta = jsonutil.loads(state["meta_json"]) if state["meta_json"] else {}
    last_ts = int(meta.get("last_analysis_act_ts") or 0)
    today = dates.today()
    if new_acts is None:
        lookback = today - timedelta(days=ANALYSIS_LOOKBACK_DAYS)
        fresh = [(a["external_id"], a["start_ts"]) for a in
                 activity_repo.list_activities(lookback.isoformat(), limit=800)
                 if a.get("source") in ("garmin", "coros") and int(a["start_ts"]) > last_ts]
    else:
        fresh = [(eid, ts) for eid, ts in new_acts if int(ts) > last_ts]
    if not fresh:
        return None
    ctx = _gather(today, False, "")
    if ctx is None:
        return None
    # 一次同步（如首次回溯）可能进来几百条：只把最近 30 条喂给 AI，
    # 游标推进到全部新活动，历史条目不逐条分析
    fresh_sorted = sorted(fresh, key=lambda x: int(x[1]), reverse=True)
    to_analyze = {eid for eid, _ in fresh_sorted[:30]}
    new_rows = sorted(
        (a for a in activity_repo.list_activities(limit=500)
         if a.get("source") in ("garmin", "coros") and a.get("external_id") in to_analyze),
        key=lambda a: a["start_ts"], reverse=True)
    if not new_rows:
        return None
    from ..services import plan_service
    ctx["ability"] = (plan_service.wizard_context() or {}).get("ability") or {}
    prompt = prompt_builder.build_sync_analysis(ctx, new_rows)
    client = client or _make_client(False)
    output = _validated_no_echo(client, prompt, ChatOutput)
    # 建议走与日常建议相同的护栏（非强制：训练者没有要求改课，违规项照常钳制/丢弃）
    fake = CoachOutput(summary="sync-analysis", readiness="ok", key_signals=[],
                       adjustments=output.adjustments, add_extra_advice=None, weekly_notes="")
    items, guard_log = guardrails.validate(
        fake, guardrails.GuardContext(**ctx["guard"], force=False))
    model = getattr(client, "model", "mock")
    ids = _persist_chat_items(ctx, items, guard_log, model, prompt, output)
    coach_row = chat_repo.create_message(
        "coach", output.reply, adjustment_ids=ids, model=model, kind="sync_analysis")
    # 成功推进游标前重读最新 meta 合并：分析在后台线程跑，期间主同步流程
    # 可能已推进 cursor/last_stats——直接覆盖会丢它们的更新。成功同时清掉
    # sync_service 写的失败冷却标记（analysis_fail_ts）。
    meta["last_analysis_act_ts"] = max(int(ts) for _, ts in fresh)
    state_now = sync_repo.get_sync_state("garmin")
    meta_now = jsonutil.loads(state_now["meta_json"]) if state_now["meta_json"] else {}
    meta_now.update(meta)
    meta_now.pop("analysis_fail_ts", None)
    sync_repo.set_sync_state("garmin", meta=meta_now)
    log.info("同步后自动分析完成：分析 %d 条新活动，%d 条调整建议，消息 #%s",
             len(new_rows), len(items), coach_row["id"])
    return {"message_id": coach_row["id"], "activities_analyzed": len(new_rows),
            "adjustment_count": len(items)}


def decide_chat_adjustments(message_id: int, approve: bool) -> dict:
    """决定某条教练消息提出的调整；批准则逐条应用到课表。"""
    m = chat_repo.get_message(message_id)
    if not m or m["role"] != "coach":
        raise RuntimeError("聊天消息不存在")
    plan = plan_repo.get_active_plan()
    if not plan:
        raise RuntimeError("没有活动计划")
    ids = jsonutil.loads(m.get("adjustment_ids_json")) or []
    applied = 0
    rejected = 0
    errors: list[str] = []
    for i in ids:
        r = adjustment_repo.get_adjustment(i)
        if not r or r["status"] != "pending":
            continue
        if approve:
            try:
                _apply_row(plan, r)
                adjustment_repo.set_applied(i)
                applied += 1
            except Exception as e:
                log.exception("应用聊天调整 %s 失败", i)
                errors.append(f"#{i} {r['action']}: {e}")
        else:
            adjustment_repo.decide_adjustment(i, "rejected")
            rejected += 1
    return {"applied": applied, "rejected": rejected, "errors": errors}
