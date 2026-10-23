"""漏练重排建议（domain/replan）：只给建议，不改课表。"""
from __future__ import annotations

from datetime import date, timedelta

from runtrainer.domain import replan as rp

TODAY = date(2026, 10, 23)


def _w(day: str, km: float, kind: str = "E", wid: int = 1) -> dict:
    return {"id": wid, "date": day, "distance_km": km, "kind": kind}


def _days_ago(n: int) -> str:
    return (TODAY - timedelta(days=n)).isoformat()


def test_missed_excludes_future_and_strength():
    """今天/未来的课不算漏练；力量课不参与跑量配对。"""
    ws = [_w(TODAY.isoformat(), 10), _w(_days_ago(-1), 10),
          _w(_days_ago(1), 0.5, kind="STRENGTH"), _w(_days_ago(1), 8)]
    missed = rp.missed_workouts(ws, {_days_ago(1): 8.0}, TODAY)
    assert missed == []


def test_missed_counts_under_half_distance():
    """当天跑量不到计划一半才算漏；跑到一半即算完成。"""
    ws = [_w(_days_ago(1), 10, wid=1), _w(_days_ago(2), 10, wid=2)]
    missed = rp.missed_workouts(ws, {_days_ago(1): 4.9, _days_ago(2): 5.0}, TODAY)
    assert [w["id"] for w in missed] == [1]


def test_detrain_days_counts_back_to_last_run():
    runs = {_days_ago(5): 6.0}
    assert rp.detrain_days(runs, TODAY) == 4      # 昨天到今天-4 共 4 天没跑
    assert rp.detrain_days({_days_ago(1): 1.0}, TODAY) == 0


def test_advice_keep_when_on_schedule():
    out = rp.replan_advice([], {_days_ago(1): 5.0}, TODAY)
    assert out["action"] == "keep" and out["missed_count"] == 0


def test_advice_skip_for_one_or_two_misses():
    """漏 1~2 节影响可忽略，不补课。"""
    ws = [_w(_days_ago(1), 8, wid=1), _w(_days_ago(2), 8, wid=2)]
    out = rp.replan_advice(ws, {_days_ago(5): 6.0}, TODAY)
    assert out["action"] == "skip" and out["missed_count"] == 2


def test_advice_spread_when_three_or_more_missed():
    """漏 3 节及以上：分摊到本周剩余轻松日，不追加质量课。"""
    ws = [_w(_days_ago(i), 8, wid=i) for i in (1, 2, 3)]
    out = rp.replan_advice(ws, {_days_ago(5): 6.0}, TODAY)
    assert out["action"] == "spread" and out["missed_count"] == 3
    assert "追加质量课" in out["note"]


def test_advice_reassess_after_long_gap_wins_over_spread():
    """断训超过 8 天优先于「分摊」——此时补量只会受伤。"""
    ws = [_w(_days_ago(i), 8, wid=i) for i in range(1, 6)]
    out = rp.replan_advice(ws, {_days_ago(30): 5.0}, TODAY)
    assert out["action"] == "reassess" and out["detrain_days"] >= rp.DETRAIN_DAYS
