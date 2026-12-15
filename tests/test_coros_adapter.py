"""高驰 COROS 适配器（桩掉 MCP 调用，不联网）：活动/详情/健康/档案映射与令牌刷新。"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from runtrainer.garmin import coros_adapter as ca
from runtrainer.garmin.adapter import AdapterError
from runtrainer.garmin.coros_adapter import CorosAdapter, _rows, _to_ts

FIXTURE_FIT = Path(__file__).parent / "fixtures" / "sample_run.fit"


class Resp:
    def __init__(self, status=200, content=b""):
        self.status_code = status
        self.content = content
        self.ok = 200 <= status < 300
        self.headers = {}


def _adapter(canned: dict, session=None):
    tokens = {"access_token": "at", "refresh_token": "rt", "client_id": "cid",
              "expires_at": time.time() + 3600}
    a = CorosAdapter(tokens, session=session)
    calls = []

    def fake_call(name, args=None):
        calls.append((name, args or {}))
        if name not in canned:
            raise AdapterError(f"no canned {name}")
        return canned[name](args or {}) if callable(canned[name]) else canned[name]

    a._call = fake_call
    a.calls = calls
    return a


def test_rows_extracts_nested_lists():
    assert _rows({"data": {"records": [{"a": 1}]}}) == [{"a": 1}]
    assert _rows({"result": {"items": [{"x": 1}, {"x": 2}]}}) == [{"x": 1}, {"x": 2}]
    assert _rows([{"id": 1}]) == [{"id": 1}]
    assert _rows(None) == []


def test_to_ts_variants():
    assert _to_ts(1797310750) == 1797310750
    assert _to_ts(1797310750000) == 1797310750
    assert _to_ts("2026-12-15 10:00:00") is not None
    assert _to_ts("2026-12-15") is not None
    assert _to_ts(20261215) is not None


def test_fetch_activities_filters_running_and_maps_fields():
    today = date.today()

    def sport_records(args):
        if args["endDate"] != today.isoformat():  # 只有覆盖今天的窗口有数据
            return {"dataList": []}
        return {"dataList": [
            {"labelId": 12345, "name": "有氧跑", "sportType": 100,
             "startTime": int(datetime(today.year, today.month, today.day, 7, 0,
                                       tzinfo=timezone.utc).timestamp()),
             "duration": 1800, "distance": 5000.0, "avgHr": 140, "maxHr": 160,
             "trainingLoad": 55, "avgCadence": 178},
            {"labelId": 222, "name": "骑行", "sportType": 200,
             "startTime": 1797310750, "duration": 3600, "distance": 30000},
            {"labelId": 333, "name": "跑步", "sportTypeCode": "101",
             "startTime": "2020-01-01 07:00:00", "duration": 1000, "distance": 3000},
        ]}

    a = _adapter({"querySportRecords": sport_records})
    since = datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc) - timedelta(days=200)
    acts = a.fetch_activities(since)
    assert [x.external_id for x in acts] == ["12345@100"]
    x = acts[0]
    assert x.distance_m == 5000.0 and x.duration_s == 1800.0
    assert x.avg_pace_s_km == 360.0
    assert x.avg_hr == 140 and x.max_hr == 160
    assert x.exercise_load == 55 and x.avg_cadence == 178


def test_fetch_activity_detail_uses_laps_and_fit_samples():
    fit_bytes = FIXTURE_FIT.read_bytes()

    class S:
        def get(self, url, timeout=None, headers=None):
            assert url == "https://example.com/a.fit"
            return Resp(200, fit_bytes)

    canned = {
        "getActivityDetail": {"data": {"labelId": 12345, "name": "阈值课",
                                       "startTime": "2026-12-10 06:30:00",
                                       "duration": 1800, "distance": 5000,
                                       "avgHr": 150, "maxHr": 170}},
        "queryActivityLapData": {"dataList": [
            {"distance": 2000, "duration": 420, "avgHr": 165},
            {"distance": 3000, "duration": 900, "avgHr": 145},
        ]},
        "queryActivityFitFileDownloadUrls": {"data": {"downloadUrl": "https://example.com/a.fit"}},
    }
    a = _adapter(canned, session=S())
    d = a.fetch_activity_detail("12345@100")
    assert d.name == "阈值课"
    assert d.duration_s == 1800 and d.distance_m == 5000 and d.avg_hr == 150
    assert len(d.laps) == 2
    assert d.laps[0]["pace_s_km"] == 210.0  # 420s / 2km
    assert d.samples, "FIT 下载应带来采样"
    call_names = [c[0] for c in a.calls]
    assert call_names[0] == "getActivityDetail"
    assert a.calls[0][1]["labelId"] == "12345" and a.calls[0][1]["sportType"] == 100


def test_fetch_activity_detail_all_fail_raises():
    a = _adapter({})
    with pytest.raises(AdapterError):
        a.fetch_activity_detail("1@100")


def test_fetch_daily_health_merges_tools():
    today = date.today()
    d0 = today.isoformat()
    canned = {
        "querySleepOverview": {"dataList": [{
            "calendarDate": d0, "totalSleepSeconds": 27000, "deepSleepSeconds": 5400,
            "remSleepSeconds": 5000, "lightSleepSeconds": 16000, "awakeSleepSeconds": 600,
            "sleepScore": 85, "sleepStartTimestamp": 1797290000, "sleepEndTimestamp": 1797318000}]},
        "querySleepHrv": {"dataList": [{"date": d0, "avgHrv": 55, "assessment": "NORMAL"}]},
        "queryDailyHealthData": {"dataList": [{"date": d0, "steps": 12000, "avgHr": 62}]},
        "queryRestingHeartRate": {"dataList": [{"date": d0, "restingHr": 46}]},
        "queryStressLevel": {"dataList": [{"date": d0, "avgStress": 28}]},
    }
    a = _adapter(canned)
    days = a.fetch_daily_health(today, today)
    assert len(days) == 1
    h = days[0]
    assert h.sleep_duration_s == 27000 and h.deep_s == 5400 and h.rem_s == 5000
    assert h.sleep_score == 85
    assert h.hrv_avg_ms == 55 and h.hrv_status == "normal"
    assert h.resting_hr == 46 and h.stress_avg == 28
    assert h.steps == 12000 and h.avg_hr == 62


def test_fetch_daily_health_all_tools_fail_raises():
    a = _adapter({})
    with pytest.raises(AdapterError):
        a.fetch_daily_health(date.today(), date.today())


def test_fetch_profile_maps_fields():
    canned = {
        "queryUserInfo": {"data": {"nickname": "跑者乙", "gender": "男", "birthday": "2004-05-01",
                                   "height": 175, "weight": 62.0}},
        "queryFitnessAssessmentOverview": {"data": {"vo2max": 61}},
    }
    p = _adapter(canned).fetch_profile()
    assert p["nickname"] == "跑者乙" and p["sex"] == "male" and p["birth_year"] == 2004
    assert p["height_cm"] == 175 and p["weight_kg"] == 62.0 and p["vo2max"] == 61


def test_token_refresh_on_expiry_updates_and_persists(monkeypatch):
    saved = {}
    expired = {"access_token": "old", "refresh_token": "rt-1", "client_id": "cid",
               "expires_at": time.time() - 10}
    a = CorosAdapter(expired, on_tokens=lambda t: saved.update(t))

    def fake_refresh(session, client_id, refresh_token):
        assert client_id == "cid" and refresh_token == "rt-1"
        return {"access_token": "new-at", "refresh_token": "rt-2",
                "expires_at": time.time() + 3600}

    monkeypatch.setattr(ca, "refresh_access_token", fake_refresh)
    a._ensure_token()
    assert a._tokens["access_token"] == "new-at"
    assert a._tokens["refresh_token"] == "rt-2"
    assert saved["access_token"] == "new-at"


def test_expired_without_refresh_raises_friendly():
    a = CorosAdapter({"access_token": "old", "expires_at": time.time() - 10})
    with pytest.raises(AdapterError) as ei:
        a._ensure_token()
    assert "重新连接高驰" in str(ei.value)
