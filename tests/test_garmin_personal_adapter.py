"""佳明官方 Personal API 适配器（离线桩，不联网）：令牌交换/缓存、活动、详情、健康。"""
from __future__ import annotations

import base64
import io
import json
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from runtrainer.garmin.adapter import AdapterError
from runtrainer.garmin.personal_api_adapter import (
    BASE_URL_CN, BASE_URL_GLOBAL, TOKEN_PATH, GarminPersonalApiAdapter, _day_key,
)

FIXTURE_FIT = Path(__file__).parent / "fixtures" / "sample_run.fit"


def _jwt(exp: float) -> str:
    payload = base64.urlsafe_b64encode(
        json.dumps({"exp": exp}).encode()).rstrip(b"=").decode()
    return f"eyJhbGciOiJub25lIn0.{payload}.sig"


class Resp:
    def __init__(self, status=200, json_data=None, text="", content=None, headers=None):
        self.status_code = status
        self._json = json_data
        self.text = text if text else (json.dumps(json_data) if json_data is not None else "")
        self.content = content if content is not None else self.text.encode("utf-8")
        self.headers = headers or {}
        self.ok = 200 <= status < 300

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json


class FakeSession:
    def __init__(self, post_fn=None, get_fn=None):
        self.post_fn = post_fn
        self.get_fn = get_fn
        self.posts: list[dict] = []
        self.gets: list[dict] = []

    def post(self, url, headers=None, timeout=None, **kw):
        self.posts.append({"url": url, "headers": headers or {}})
        return self.post_fn(url, headers or {})

    def get(self, url, params=None, headers=None, timeout=None, **kw):
        self.gets.append({"url": url, "params": params or {}, "headers": headers or {}})
        return self.get_fn(url, params or {}, headers or {})


def _ok_token(sess: FakeSession, exp_offset=86400, counter=None):
    def post_fn(url, headers):
        n = len(sess.posts)
        return Resp(200, text=_jwt(time.time() + exp_offset + n))
    sess.post_fn = post_fn
    return sess


def test_login_exchanges_key_and_caches_token(tmp_path):
    sess = FakeSession(post_fn=lambda url, h: Resp(200, text=_jwt(time.time() + 86400)))
    store = str(tmp_path / "tok.json")
    a = GarminPersonalApiAdapter("KEY-ABC", is_cn=True, tokenstore=store, session=sess)
    a.login()
    assert len(sess.posts) == 1
    assert sess.posts[0]["url"] == BASE_URL_CN + TOKEN_PATH
    assert sess.posts[0]["headers"]["Authorization"] == "ApiKey KEY-ABC"
    assert Path(store).exists()
    cached = json.loads(Path(store).read_text(encoding="utf-8"))
    assert "KEY-ABC" not in json.dumps(cached)  # Key 本身不落盘
    # 同 Key 第二次登录：复用缓存，不重复换令牌
    a2 = GarminPersonalApiAdapter("KEY-ABC", is_cn=True, tokenstore=store, session=sess)
    a2.login()
    assert len(sess.posts) == 1
    # 换 Key：指纹不匹配 → 重新换
    a3 = GarminPersonalApiAdapter("KEY-OTHER", is_cn=True, tokenstore=store, session=sess)
    a3.login()
    assert len(sess.posts) == 2


def test_global_region_base_url():
    a = GarminPersonalApiAdapter("K", is_cn=False, tokenstore="x", session=FakeSession())
    assert a.base_url == BASE_URL_GLOBAL


def test_bad_key_401_friendly_error(tmp_path):
    sess = FakeSession(post_fn=lambda url, h: Resp(401, text=""))
    a = GarminPersonalApiAdapter("BAD", tokenstore=str(tmp_path / "t.json"), session=sess)
    with pytest.raises(AdapterError) as ei:
        a.login()
    assert "无效" in str(ei.value) or "过期" in str(ei.value)


def test_526_region_mismatch_hint(tmp_path):
    sess = FakeSession(post_fn=lambda url, h: Resp(526, text=""))
    a = GarminPersonalApiAdapter("K", tokenstore=str(tmp_path / "t.json"), session=sess)
    with pytest.raises(AdapterError) as ei:
        a.login()
    assert "区域" in str(ei.value)


def test_get_refreshes_token_on_401_once(tmp_path):
    calls = {"get": 0}

    def get_fn(url, params, headers):
        calls["get"] += 1
        if calls["get"] == 1:
            return Resp(401, text="")
        return Resp(200, json_data=[{"activityId": 1, "type": {"typeKey": "running"},
                                     "startTimeLocal": "2026-12-01 06:30:00",
                                     "duration": 1800, "distance": 5000}])

    sess = _ok_token(FakeSession(get_fn=get_fn))
    a = GarminPersonalApiAdapter("K", tokenstore=str(tmp_path / "t.json"), session=sess)
    since = datetime(2026, 11, 1, tzinfo=timezone.utc)
    acts = a.fetch_activities(since)
    assert len(acts) == 1
    assert len(sess.posts) == 2  # 首换 + 401 后强换
    assert sess.gets[0]["headers"]["Authorization"].startswith("Bearer ")


def test_fetch_activities_parses_and_paginates(tmp_path):
    page1 = [
        {"activityId": 101, "activityName": "阈值课", "activityType": {"typeKey": "running"},
         "startTimeLocal": "2026-12-10T06:30:00.0", "duration": 3000.0, "distance": 10000.0,
         "averageHR": 165.0, "maxHR": 178.0, "calories": 650,
         "averageRunningCadenceInStepsPerMinute": 180.0},
        {"activityId": 102, "activityName": "骑行", "activityType": {"typeKey": "cycling"},
         "startTimeLocal": "2026-12-10 08:00:00", "duration": 3600.0, "distance": 30000.0},
    ]
    page2 = [
        {"activityId": 100, "activityName": "轻松跑", "type": {"typeKey": "treadmill_running"},
         "startTimeLocal": "2026-11-20 07:00:00", "duration": 1800.0, "distance": 5000.0},
    ]
    pages = [page1, page2, []]

    def get_fn(url, params, headers):
        assert url.endswith("/activitylist-service/activities/search/activities")
        return Resp(200, json_data=pages.pop(0))

    sess = _ok_token(FakeSession(get_fn=get_fn))
    a = GarminPersonalApiAdapter("K", tokenstore=str(tmp_path / "t.json"), session=sess)
    acts = a.fetch_activities(datetime(2026, 11, 1, tzinfo=timezone.utc), limit=1)
    assert len(acts) == 2  # 骑行被过滤
    by_id = {x.external_id: x for x in acts}
    assert by_id["101"].distance_m == 10000.0
    assert by_id["101"].avg_pace_s_km == 300.0
    assert by_id["101"].avg_hr == 165.0
    assert by_id["100"].name == "轻松跑"
    assert sess.gets[0]["params"]["limit"] == 1


def test_fetch_activity_detail_with_summary_and_fit_zip(tmp_path):
    fit_bytes = FIXTURE_FIT.read_bytes()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("activity.fit", fit_bytes)
    zip_bytes = buf.getvalue()

    def get_fn(url, params, headers):
        if "/download-service/files/activity/" in url:
            assert "application/zip" in headers.get("Accept", "")
            return Resp(200, content=zip_bytes)
        return Resp(200, json_data={
            "activityName": "间歇课",
            "summaryDTO": {"duration": 1800.0, "distance": 5000.0, "averageHR": 150.0,
                           "maxHR": 170.0, "calories": 300, "workoutFeel": 4, "workoutRpe": 7},
            "splitSummaries": None,
        })

    sess = _ok_token(FakeSession(get_fn=get_fn))
    a = GarminPersonalApiAdapter("K", tokenstore=str(tmp_path / "t.json"), session=sess)
    d = a.fetch_activity_detail("555")
    assert d.duration_s == 1800.0 and d.distance_m == 5000.0
    assert d.avg_hr == 150.0
    assert d.name == "间歇课"
    assert d.feel == 4 and d.rpe == 7
    assert d.samples, "应从 FIT 解出逐点采样"
    assert len(d.samples) > 10
    assert all("t_offset_s" in s and "hr" in s for s in d.samples[:3])
    assert d.laps and all(l.get("pace_s_km") for l in d.laps if l.get("distance_m"))


def test_fetch_activity_detail_falls_back_to_fit_when_summary_missing(tmp_path):
    def get_fn(url, params, headers):
        if "/download-service/files/" in url:
            return Resp(200, content=FIXTURE_FIT.read_bytes())  # 直接 FIT 字节也可以
        return Resp(500, text="")

    sess = _ok_token(FakeSession(get_fn=get_fn))
    a = GarminPersonalApiAdapter("K", tokenstore=str(tmp_path / "t.json"), session=sess)
    d = a.fetch_activity_detail("777")
    assert d.distance_m and d.duration_s
    assert d.samples


def test_fetch_activity_detail_both_fail_raises(tmp_path):
    sess = _ok_token(FakeSession(get_fn=lambda url, p, h: Resp(500, text="")))
    a = GarminPersonalApiAdapter("K", tokenstore=str(tmp_path / "t.json"), session=sess)
    with pytest.raises(AdapterError):
        a.fetch_activity_detail("999")


def test_fetch_daily_health_maps_ranges(tmp_path):
    def get_fn(url, params, headers):
        if "/v2/dailysummaries" in url:
            return Resp(200, json_data={"data": [{
                "calendarDate": "2026-12-01",
                "heartRate": {"restingValue": 45.0, "maxValue": 181.0},
                "stress": {"avgLevel": 31.0},
                "bodyBattery": {"lowestValue": 22.0, "highestValue": 96.0},
                "movement": {"steps": 9123},
            }]})
        if "dailySleepSummariesByDate" in url:
            return Resp(200, json_data={"sleepSummaries": [
                {"calendarDate": "2026-12-01", "sleepTimeSeconds": 27000.0,
                 "deepSleepSeconds": 5400.0, "lightSleepSeconds": 13500.0,
                 "remSleepSeconds": 5400.0, "awakeSleepSeconds": 300.0,
                 "sleepScores": {"overall": {"value": 82}}},
                {"calendarDate": None, "sleepTimeSeconds": 1.0},  # 已知脏行应跳过
            ]})
        if "/hrv-service/hrv/daily/" in url:
            return Resp(200, json_data={"hrvSummaries": [{
                "calendarDate": "2026-12-01", "lastNightAvg": 58.0,
                "weeklyAvg": 60.0, "status": "BALANCED"}]})
        raise AssertionError(url)

    sess = _ok_token(FakeSession(get_fn=get_fn))
    a = GarminPersonalApiAdapter("K", tokenstore=str(tmp_path / "t.json"), session=sess)
    days = a.fetch_daily_health(date(2026, 12, 1), date(2026, 12, 2))
    assert [d.date.isoformat() for d in days] == ["2026-12-01", "2026-12-02"]
    d1, d2 = days
    assert d1.sleep_duration_s == 27000.0 and d1.deep_s == 5400.0
    assert d1.sleep_score == 82.0
    assert d1.resting_hr == 45.0 and d1.max_hr == 181.0
    assert d1.stress_avg == 31.0
    assert d1.body_battery_min == 22.0 and d1.body_battery_max == 96.0
    assert d1.steps == 9123
    assert d1.hrv_avg_ms == 58.0 and d1.hrv_status == "balanced"
    assert d2.sleep_duration_s is None and d2.hrv_avg_ms is None  # 无数据日占位（不编造）


def test_fetch_daily_health_empty_204_returns_placeholder_days(tmp_path):
    sess = _ok_token(FakeSession(get_fn=lambda url, p, h: Resp(204, text="", content=b"")))
    a = GarminPersonalApiAdapter("K", tokenstore=str(tmp_path / "t.json"), session=sess)
    days = a.fetch_daily_health(date(2026, 12, 1), date(2026, 12, 1))
    assert len(days) == 1 and days[0].date == date(2026, 12, 1)
    assert days[0].sleep_duration_s is None


def test_fetch_daily_health_all_endpoints_fail_raises(tmp_path):
    sess = _ok_token(FakeSession(get_fn=lambda url, p, h: Resp(403, text="")))
    a = GarminPersonalApiAdapter("K", tokenstore=str(tmp_path / "t.json"), session=sess)
    with pytest.raises(AdapterError):
        a.fetch_daily_health(date(2026, 12, 1), date(2026, 12, 1))


def test_daily_health_chunks_by_28_days(tmp_path):
    seen = []

    def get_fn(url, params, headers):
        if "/v2/dailysummaries" in url:
            seen.append((params["startDate"], params["endDate"]))
            return Resp(200, json_data={"data": []})
        return Resp(204, text="", content=b"")

    sess = _ok_token(FakeSession(get_fn=get_fn))
    a = GarminPersonalApiAdapter("K", tokenstore=str(tmp_path / "t.json"), session=sess)
    a.fetch_daily_health(date(2026, 11, 1), date(2026, 12, 5))  # 35 天 → 28 + 7
    assert seen == [("2026-11-01", "2026-11-28"), ("2026-11-29", "2026-12-05")]


def test_fetch_profile_handles_userdata_and_flat_shapes(tmp_path):
    data = {"userData": {"displayName": "跑者甲", "gender": "MALE",
                         "birthDate": "2007-09-18", "height": 174.0,
                         "weight": 61000.0, "vo2MaxRunning": 63.0}}
    sess = _ok_token(FakeSession(get_fn=lambda url, p, h: Resp(200, json_data=data)))
    a = GarminPersonalApiAdapter("K", tokenstore=str(tmp_path / "t.json"), session=sess)
    p = a.fetch_profile()
    assert p["nickname"] == "跑者甲" and p["sex"] == "male" and p["birth_year"] == 2007
    assert p["height_cm"] == 174.0 and p["weight_kg"] == 61.0 and p["vo2max"] == 63.0

    flat = {"displayName": "flat", "gender": "FEMALE", "birthday": "1998-01-02",
            "heightCm": 165, "weightKg": 52, "vo2max": 48}
    sess2 = _ok_token(FakeSession(get_fn=lambda url, p, h: Resp(200, json_data=flat)))
    a2 = GarminPersonalApiAdapter("K", tokenstore=str(tmp_path / "t2.json"), session=sess2)
    p2 = a2.fetch_profile()
    assert p2["sex"] == "female" and p2["birth_year"] == 1998 and p2["weight_kg"] == 52


def test_fetch_profile_ignores_uuid_display_name_and_uses_owner_full_name(tmp_path):
    """实测 Personal API settings.displayName 是 GUID；昵称应从最近活动的 ownerFullName 取。"""
    uid = "6d441215-ab5c-4225-b1a0-d716580977bf"

    def get_fn(url, params, headers):
        if "/userprofile-service/userprofile/settings" in url:
            return Resp(200, json_data={"displayName": uid, "preferredLocale": "zh_CN"})
        if "/activitylist-service/activities/search/activities" in url:
            return Resp(200, json_data=[{"activityName": "操场跑步",
                                         "ownerDisplayName": uid,
                                         "ownerFullName": "龙宣亦"}])
        raise AssertionError(url)

    sess = _ok_token(FakeSession(get_fn=get_fn))
    a = GarminPersonalApiAdapter("K", tokenstore=str(tmp_path / "t.json"), session=sess)
    assert a.fetch_profile()["nickname"] == "龙宣亦"

    # 拿不到活动时宁可 None，也不能把 GUID 当昵称
    def get_no_acts(url, params, headers):
        if "/activitylist-service/" in url:
            return Resp(200, json_data=[])
        return Resp(200, json_data={"displayName": uid})

    sess2 = _ok_token(FakeSession(get_fn=get_no_acts))
    a2 = GarminPersonalApiAdapter("K", tokenstore=str(tmp_path / "t2.json"), session=sess2)
    assert a2.fetch_profile()["nickname"] is None


def test_day_key_formats():
    assert _day_key("2026-12-01") == "2026-12-01"
    assert _day_key("2026-12-01 23:00:00") == "2026-12-01"
    assert _day_key(None) is None
    assert _day_key("garbage") is None
