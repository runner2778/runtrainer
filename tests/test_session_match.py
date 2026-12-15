"""智能训练识别与课表匹配（session_match）：识别实际跑了什么，再类型相容匹配。"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from runtrainer.domain import load_metrics, session_match

PROFILE = {"max_hr": 190, "rest_hr": 50}


def _act(day: str, km: float, avg_hr: float, eid: str = "a", structure=None) -> dict:
    start = int(datetime.fromisoformat(day + "T07:00:00+00:00").timestamp())
    import json
    return {
        "id": eid, "external_id": eid, "name": "测试跑", "sport": "running",
        "start_ts": start, "tz_offset_min": 480,
        "duration_s": km * 330, "distance_m": km * 1000,
        "avg_pace_s_km": 330.0, "avg_hr": avg_hr, "max_hr": avg_hr + 10,
        "structure_json": json.dumps(structure or []),
    }


def _w(wid, day, km, kind, status="planned", pace_zone=None):
    return {"id": wid, "date": day, "distance_km": km, "kind": kind,
            "pace_zone": pace_zone or ("E" if kind in ("E", "RECOVERY", "LR") else kind),
            "title": f"{kind}课", "duration_min": km * 5, "status": status}


def test_recognize_easy_vs_hard():
    easy = session_match.recognize_activity(_act("2026-12-14", 8, 140), PROFILE)
    assert easy["type"] == "easy" and easy["is_quality"] is False
    hard = session_match.recognize_activity(_act("2026-12-14", 10, 176), PROFILE)
    assert hard["type"] == "threshold" and hard["is_quality"] is True
    long_run = session_match.recognize_activity(_act("2026-12-14", 20, 140), PROFILE)
    assert long_run["type"] == "long" and long_run["is_long"] is True


def test_planned_quality_vs_actual_easy_is_not_matched():
    """计划阈值课、实际轻松跑：不能被算作完成该课；实际训练识别为计划外。"""
    w = _w(1, "2026-12-14", 10.0, "T")
    a = _act("2026-12-14", 10.0, 140)  # 低有氧轻松跑
    res = session_match.match_day([w], [a], PROFILE)
    assert res["matches"] == {}
    assert [x["id"] for x in res["unmatched"]] == [1]
    assert len(res["extra"]) == 1 and res["extra"][0]["recognized"]["type"] == "easy"


def test_planned_easy_matches_actual_easy():
    w = _w(1, "2026-12-14", 8.0, "E")
    a = _act("2026-12-14", 7.0, 140)
    res = session_match.match_day([w], [a], PROFILE)
    assert 1 in res["matches"]
    assert res["matches"][1]["recognized"]["type"] == "easy"


def test_planned_threshold_matches_actual_threshold():
    w = _w(1, "2026-12-14", 12.0, "T")
    a = _act("2026-12-14", 11.0, 176)
    res = session_match.match_day([w], [a], PROFILE)
    assert 1 in res["matches"]


def test_long_run_matches_lr():
    w = _w(1, "2026-12-14", 20.0, "LR", pace_zone="E")
    a = _act("2026-12-14", 18.0, 140)
    res = session_match.match_day([w], [a], PROFILE)
    assert 1 in res["matches"]
    assert res["matches"][1]["recognized"]["type"] == "long"


def test_unknown_no_hr_matches_easy_but_not_quality():
    w_e = _w(1, "2026-12-14", 8.0, "E")
    w_t = _w(2, "2026-12-14", 10.0, "T")
    a_no_hr = {
        "id": "a", "start_ts": int(datetime(2026, 12, 14, 7, tzinfo=timezone.utc).timestamp()),
        "duration_s": 2700, "distance_m": 8000, "avg_pace_s_km": 337.5,
        "avg_hr": None, "max_hr": None, "structure_json": None,
    }
    rec = session_match.recognize_activity(a_no_hr, PROFILE)
    assert rec["type"] == "unknown"
    res = session_match.match_day([w_e], [a_no_hr], PROFILE)
    assert 1 in res["matches"]
    res2 = session_match.match_day([w_t], [a_no_hr], PROFILE)
    assert res2["matches"] == {}


def test_greedy_one_to_one_same_day():
    rows = [_w(1, "2026-12-14", 10.0, "T"), _w(2, "2026-12-14", 6.0, "E")]
    acts = [_act("2026-12-14", 10.0, 176, "hard"), _act("2026-12-14", 6.0, 140, "easy")]
    res = session_match.match_day(rows, acts, PROFILE)
    assert set(res["matches"]) == {1, 2}
    assert res["matches"][1]["activity"]["id"] == "hard"
    assert res["matches"][2]["activity"]["id"] == "easy"
    assert res["extra"] == []


def test_workout_auto_done_with_activities_respects_content():
    rows = [_w(1, "2026-12-14", 10.0, "T"), _w(2, "2026-12-15", 8.0, "E")]
    easy = _act("2026-12-14", 10.0, 140, "easy1")
    # 12-14 计划阈值却只跑了轻松跑 → 不算完成；12-15 计划轻松跑且确实轻松 → 完成
    acts_by_day = {
        "2026-12-14": [easy],
        "2026-12-15": [_act("2026-12-15", 8.0, 140, "easy2")],
    }
    runs = {"2026-12-14": 10.0, "2026-12-15": 8.0}
    done = load_metrics.workout_auto_done(rows, runs, activities_by_day=acts_by_day, profile=PROFILE)
    assert done == {2}
    # 不传 activities_by_day 仍是旧的按距离口径（向后兼容）
    assert load_metrics.workout_auto_done(rows, runs) == {1, 2}


def test_skipped_and_strength_not_matched():
    rows = [_w(1, "2026-12-14", 10.0, "E", status="skipped"),
            _w(2, "2026-12-14", 0.0, "STRENGTH")]
    res = session_match.match_day(rows, [_act("2026-12-14", 10.0, 140)], PROFILE)
    assert res["matches"] == {}
    assert res["unmatched"] == []
    assert len(res["extra"]) == 1

