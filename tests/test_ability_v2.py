"""成绩预估体系 v2（参考 Garmin / COROS + 自身理解）的回归测试。

- 分维度能力画像（速度 / 阈值耐力 / 有氧耐力）随结果输出；
- 比赛通道按 COROS 式「近 90 天最佳表现」取锚，低衰减不再把近期好成绩拖低；
- 心率趋势进步加分不与近期全开比赛重复计数；
- 证据管线里课表完成度只作执行度参考，不扣减成绩能力。
"""
from __future__ import annotations

from datetime import date, timedelta

from runtrainer.domain import ability as ab
from runtrainer.utils import dates

MAX_HR = 190.0


def _act(days_ago, pace_s_km, avg_hr, max_hr, dist_m, dur_s, name="轻松跑",
         structure=None, aid=1):
    d = dates.today() - timedelta(days=days_ago)
    return {
        "name": name, "start_ts": dates.date_to_ts(d), "date": d.isoformat(),
        "distance_m": dist_m, "duration_s": dur_s, "avg_pace_s_km": pace_s_km,
        "avg_hr": avg_hr, "max_hr": max_hr, "structure": structure or [],
        "id": aid, "has_samples": False,
    }


def _intervals(n, start_days_ago):
    acts = []
    for i in range(n):
        acts.append(_act(start_days_ago - i * 3, 300, 150, MAX_HR, 8000, 40 * 60,
                         name="间歇课", structure=[
            {"type": "work", "distance_m": 1000, "pace_s_km": 230, "avg_hr": 170},
            {"type": "rest", "distance_m": 400, "pace_s_km": 430, "elapsed_s": 90},
            {"type": "work", "distance_m": 1000, "pace_s_km": 232, "avg_hr": 171},
            {"type": "rest", "distance_m": 400, "pace_s_km": 432, "elapsed_s": 90},
            {"type": "work", "distance_m": 1000, "pace_s_km": 234, "avg_hr": 170},
        ], aid=100 + i))
    return acts


def test_dimensions_profile_present():
    est = ab.compute_ability(_intervals(6, 12), None, MAX_HR, personal_history=[])
    dims = est.get("dimensions")
    assert dims and set(("speed", "threshold", "endurance", "overall")) <= set(dims)
    assert dims["speed"] is not None and dims["overall"] == est["vdot"]
    assert any("能力画像" in e.get("source", "") for e in est["evidence"])


def test_race_channel_recent_best_performance_gentle_decay():
    """三场旧的慢比赛 + 一场 35 天前的快比赛：旧规则中位数把它拖到 53.5；
    v2 用近 90 天最佳表现（缓慢衰减 0.005/天）→ 59.6 − 0.175 ≈ 59.4。"""
    as_of = date(2026, 12, 15)
    def r(days_ago, vdot, label="10K"):
        return {"day": (as_of - timedelta(days=days_ago)).isoformat(),
                "label": label, "actual_vdot": vdot, "quality": "all_out"}
    recs = [r(70, 53.5), r(60, 53.5), r(50, 53.5), r(35, 59.6)]
    v, detail = ab._race_channel(recs, as_of)
    assert v == round(59.6 - ab.RACE_CAP_DECAY_PER_DAY * 35, 1)
    assert v > 59.0
    assert any("能力锚取近 90 天最佳" in d for d in detail)


def test_trend_bonus_not_double_counted_with_recent_race(monkeypatch):
    trend = {"drop_bpm": 27, "adj_vdot": 1.5, "pace_label": "5:00"}
    base = _intervals(6, 12)
    race = _act(5, 200, 185, 188, 5000, 1000, name="5K 比赛", aid=999)

    # 有近期全开比赛：趋势进步已体现在比赛成绩里 → 不再叠加（与无趋势同结果）
    monkeypatch.setattr(ab, "hr_trend_ability", lambda acts, as_of=None: trend)
    with_trend_race = ab.compute_ability(base + [race], None, MAX_HR, personal_history=[])
    monkeypatch.setattr(ab, "hr_trend_ability", lambda acts, as_of=None: None)
    no_trend_race = ab.compute_ability(base + [race], None, MAX_HR, personal_history=[])
    assert with_trend_race["predictions"]["5K"] == no_trend_race["predictions"]["5K"]
    assert any("不重复加分" in e.get("detail", "") for e in with_trend_race["evidence"])

    # 没有比赛锚定时，趋势软证据仍正常加分
    monkeypatch.setattr(ab, "hr_trend_ability", lambda acts, as_of=None: trend)
    with_trend = ab.compute_ability(base, None, MAX_HR, personal_history=[])
    monkeypatch.setattr(ab, "hr_trend_ability", lambda acts, as_of=None: None)
    no_trend = ab.compute_ability(base, None, MAX_HR, personal_history=[])
    assert with_trend["predictions"]["5K"] < no_trend["predictions"]["5K"]
    assert any("调整 +1.5 VDOT" in e.get("detail", "") for e in with_trend["evidence"])


def test_evidence_pipeline_plan_execution_is_reference_only():
    base = _intervals(6, 12)
    a = ab.compute_ability(base, None, MAX_HR, personal_history=[], plan_exec=None)
    b = ab.compute_ability(base, None, MAX_HR, personal_history=[],
                           plan_exec={"done": 1, "total": 10, "ratio": 0.1})
    assert a["vdot"] == b["vdot"]
    ev = next(e for e in b["evidence"] if e["source"].startswith("课表执行度"))
    assert "不扣减成绩能力" in ev["detail"]
