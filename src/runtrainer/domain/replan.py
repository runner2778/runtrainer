"""漏练重排建议（纯函数，只给建议不改课表）。

依据：1~2 次漏练对体能影响可忽略，补课反而把疲劳堆到下周；连续缺练
超过一周才需要按停练时长回退阶段。规则表与 Stryd / TrainAsONE 的
「pause & resume」处理一致：漏练不补量，按当前阶段重新对齐。
"""
from __future__ import annotations

from datetime import date, timedelta

# 漏练量超过这个比例才建议本周内分摊（低于则直接跳过）
SPREAD_MIN_MISSED = 3
# 连续缺练达到这个天数视为「断训」，建议回退阶段
DETRAIN_DAYS = 8


def missed_workouts(workouts: list[dict], runs_day: dict[str, float],
                    today: date) -> list[dict]:
    """已过期且当天实际跑量不足计划一半的跑步课（力量课不参与）。"""
    out = []
    for w in workouts:
        if w.get("kind") == "STRENGTH" or str(w.get("date")) >= today.isoformat():
            continue
        p = float(w.get("distance_km") or 0)
        if p <= 0:
            continue
        if float(runs_day.get(str(w["date"])[:10]) or 0) >= p * 0.5:
            continue
        out.append(w)
    return out


def detrain_days(runs_day: dict[str, float], today: date,
                 lookback_days: int = 60) -> int:
    """截至昨天连续没有跑步的天数。"""
    n = 0
    d = today - timedelta(days=1)
    for _ in range(lookback_days):
        if float(runs_day.get(d.isoformat()) or 0) > 0:
            break
        n += 1
        d -= timedelta(days=1)
    return n


def replan_advice(workouts: list[dict], runs_day: dict[str, float],
                  today: date) -> dict:
    """返回 {action, missed_count, detrain_days, note}。

    action: keep / skip / spread / reassess
    """
    missed = missed_workouts(workouts, runs_day, today)
    gap = detrain_days(runs_day, today)
    n = len(missed)
    if gap >= DETRAIN_DAYS:
        return {"action": "reassess", "missed_count": n, "detrain_days": gap,
                "note": (f"已连续 {gap} 天没跑：不要按原课表硬接，"
                         f"先回到有氧期跑 3~5 次轻松跑再恢复质量课")}
    if n == 0:
        return {"action": "keep", "missed_count": 0, "detrain_days": gap,
                "note": "课表执行正常，按计划继续"}
    if n < SPREAD_MIN_MISSED:
        return {"action": "skip", "missed_count": n, "detrain_days": gap,
                "note": (f"漏了 {n} 节课：影响可忽略，不补课，"
                         f"按当前课表继续即可")}
    return {"action": "spread", "missed_count": n, "detrain_days": gap,
            "note": (f"漏了 {n} 节课：把跑量分摊到本周剩余的轻松日"
                     f"（每次 +10~15%），不要追加质量课，也不要周末一次补完")}
