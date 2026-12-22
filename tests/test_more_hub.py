"""「更多」模块：成就/PB 卡/日记/路线/装备/配速换算/天气/身份名片。"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from runtrainer.db.repos import activity_repo, more_repo
from runtrainer.domain import pace_tools
from runtrainer.services import achievement_service, more_service, weather_service


def _add_run(ext: str, dist_m: float, dur_s: float, day: str = "2026-12-01", hour: int = 7, name: str = "测试跑"):
    dt = datetime.fromisoformat(f"{day}T{hour:02d}:00:00+08:00")
    ts = int(dt.timestamp())
    aid, _ = activity_repo.upsert_activity({
        "source": "manual", "external_id": ext, "name": name, "sport": "running",
        "start_ts": ts, "tz_offset_min": 480, "duration_s": dur_s, "distance_m": dist_m,
        "avg_pace_s_km": dur_s / (dist_m / 1000.0), "avg_hr": 150,
    })
    return aid


def test_achievement_catalog_has_100_plus_and_tiers():
    assert len(achievement_service.ACHIEVEMENTS) >= 100
    ids = [a["id"] for a in achievement_service.ACHIEVEMENTS]
    assert len(ids) == len(set(ids))
    cats = {a["category"] for a in achievement_service.ACHIEVEMENTS}
    assert cats == set(achievement_service.CATEGORIES)
    # 登峰之路 5000m 必须包含：首破 20 分 / 国家三级 17:40 / 国家二级 15:50 / 国家一级 14:40
    names = " ".join(a["name"] for a in achievement_service.ACHIEVEMENTS if a.get("extra", {}).get("distance_key") == "5000m")
    for k in ("20 分", "17:40", "15:50", "14:40"):
        assert k in names
    half = [a for a in achievement_service.ACHIEVEMENTS if a.get("extra", {}).get("distance_key") == "half"]
    assert len(half) >= 8 and len({a["tier"] for a in half}) >= 4


def test_pb_cards_append_and_multi_distance_same_run():
    # 第一次：5K 20:30 → 生成 5K PB 卡（未达 20:00 / 17:40）
    _add_run("a1", 5000, 1230, "2026-12-01")
    r1 = achievement_service.evaluate()
    assert r1["cards_total"] >= 1
    assert any(c["distance_key"] == "5000m" for c in r1["pb_cards"])
    a1_cards = [c for c in r1["pb_cards"] if c["activity_id"] == 1]
    old_card_ids = {c["id"] for c in r1["pb_cards"]}
    # 第二次：10K 35:00（5K 折算 17:30 破 17:40 国三；10K 35:00 同时破 10K）→ 一赛多破
    _add_run("a2", 10000, 2100, "2026-12-05")
    r2 = achievement_service.evaluate()
    assert {c["id"] for c in r1["pb_cards"]}.issubset({c["id"] for c in r2["pb_cards"]})  # 旧卡保留
    a2 = [c for c in r2["pb_cards"] if c["activity_id"] == 2]
    assert len(a2) >= 2
    assert {"5000m", "10000m"}.issubset({c["distance_key"] for c in a2})
    five_k_cards = [c for c in r2["pb_cards"] if c["distance_key"] == "5000m"]
    assert len(five_k_cards) == 2  # 两次 PB 两张卡，不覆盖
    assert any(c["milestone"] == "中国国家三级 17:40" for c in a2)
    unlocked_ids = {a["id"] for a in r2["achievements"] if a["unlocked"]}
    assert "pb_multi_1" in unlocked_ids
    # 再跑一次更快的 5K 15:40 → 国家二级 15:50，旧卡仍保留
    _add_run("a3", 5000, 940, "2026-12-10")
    r3 = achievement_service.evaluate()
    assert len([c for c in r3["pb_cards"] if c["distance_key"] == "5000m"]) == 3
    assert {c["id"] for c in r2["pb_cards"]}.issubset({c["id"] for c in r3["pb_cards"]})
    assert any(c["milestone"] == "中国国家二级 15:50" for c in r3["pb_cards"])
    assert r3["pb_best"]["5000m"]["best_text"] == "15:40"


def test_achievements_totals_diary_gear_routes_identity(monkeypatch, tmp_path):
    aid = _add_run("b1", 21100, 4620, "2026-12-06", name="半马测试")
    # 日记
    d = more_service.save_diary({"activity_id": aid, "title": "好状态", "content": "跑得很顺",
                                 "rating": 5, "tags": "比赛, 半马"})
    assert d["id"] > 0
    rows = more_service.list_diaries()["diaries"]
    assert rows and rows[0]["title"] == "好状态" and rows[0]["tags"] == ["比赛", "半马"]
    # 分享图
    import base64
    png = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\nfake").decode()
    sh = more_service.save_share_image(png, "test_share.png")
    assert sh["path"].endswith("test_share.png")
    # 装备
    g = more_service.save_gear({"name": "飞影 PB", "brand": "乔丹", "kind": "race", "initial_km": 100,
                                "image": None})
    more_service.assign_gear(aid, g["id"], 5, "回弹很足")
    gear = more_service.list_gear()["gear"][0]
    assert gear["total_km"] == pytest.approx(100 + 21.1, abs=0.2)
    assert gear["used_count"] == 1
    # 路线：只保留用户自己的路线（不再有虚构预置路线）；GPX 导入与文字路书
    assert more_service.list_routes()["routes"] == []
    gpx = ('<?xml version="1.0"?><gpx><trk><trkseg>'
           '<trkpt lat="30.27" lon="120.15"/><trkpt lat="30.28" lon="120.16"/>'
           '<trkpt lat="30.29" lon="120.17"/></trkseg></trk></gpx>')
    parsed = more_service.parse_gpx(gpx)
    assert parsed["n_points"] == 3 and parsed["distance_m"] > 0
    custom = more_service.save_route({"name": "自定义线", "gpx_text": gpx})
    assert custom["unlocked"] is True and custom["has_gpx"] is True
    text_route = more_service.save_route({"name": "文字路书", "distance_m": 5.0, "description": "绕湖一圈"})
    assert text_route["has_gpx"] is False
    with pytest.raises(ValueError):
        more_service.save_route({"name": "无距离", "description": "x"})
    # 身份
    more_service.pace_convert({"mode": "race", "distance_m": 42195, "time": "2:40:00"})
    more_service.save_identity({"nickname": "测试跑者", "pixel": {"kenya_bracelet": True, "top_color": "#2563eb"}})
    more_service.record_event("runner_card")
    r = achievement_service.evaluate()
    unlocked = {a["id"] for a in r["achievements"] if a["unlocked"]}
    assert "diary_1" in unlocked and "diary_share" in unlocked
    assert "gear_1" in unlocked and "gear_feel" in unlocked and "gear_km_100" in unlocked
    assert "route_1" in unlocked and "route_custom" in unlocked
    assert "pb_half_00" in unlocked or any(i.startswith("pb_half_") for i in unlocked)
    assert "tool_pace" in unlocked and "id_card" in unlocked
    assert "id_kenya" in unlocked


def test_pace_tools_examples():
    out = pace_tools.convert({"mode": "race", "distance_m": 42195, "time": "2:40:00"})
    assert out["pace_s_km"] == pytest.approx(227.5, abs=0.2)
    assert pace_tools.fmt_pace(out["pace_s_km"]) == "3:48"
    assert out["splits"]["400m"]["text"] == "1:31"
    assert out["splits"]["1000m"]["text"] == "3:48"
    assert out["splits"]["5000m"]["text"] == "18:58"
    # 400m 1:30 → 3:45/km（用户例子的 400m 130s 按 1:30 理解）
    sp = pace_tools.convert({"mode": "split", "distance_m": 400, "time": "1:30"})
    assert sp["pace_text"] == "3:45" and sp["splits"]["5000m"]["text"] == "18:45"
    # 跑步机 12 km/h → 5:00/km
    tm = pace_tools.convert({"mode": "treadmill", "speed_kmh": 12})
    assert tm["pace_text"] == "5:00" and tm["splits"]["400m"]["text"] == "2:00"
    back = pace_tools.convert({"mode": "pace_to_treadmill", "pace": "4:12"})
    assert back["speed_kmh"] == pytest.approx(14.29, abs=0.02)
    with pytest.raises(ValueError):
        pace_tools.convert({"mode": "treadmill", "speed_kmh": 0})
    with pytest.raises(ValueError):
        pace_tools.convert({"mode": "race", "distance_m": 0, "time": "1:00"})


def test_weather_tags_and_sync(monkeypatch):
    row = {"code": 61, "precip": 4, "rain": 4, "snow": 0, "tmax": 31, "tmin": 1,
           "wind": 35, "sunrise": "2026-06-01T05:30", "sunset": "2026-06-01T19:00"}
    tags = weather_service.weather_tags(row, 6, 0, 6.0)
    assert "rain" in tags and "hot" in tags and "wind" in tags and "sunrise" in tags
    # 用假数据测试写入缓存（不联网）；日期用「昨天」避免测试随系统日期推移失效
    from datetime import date, timedelta
    day = (date.today() - timedelta(days=1)).isoformat()
    fake_daily = {"daily": {
        "time": [day], "weather_code": [61], "temperature_2m_max": [12],
        "temperature_2m_min": [5], "temperature_2m_mean": [8], "precipitation_sum": [6],
        "rain_sum": [6], "snowfall_sum": [0], "wind_speed_10m_max": [20],
    }}
    monkeypatch.setattr(weather_service, "_get_json", lambda url, timeout=7: fake_daily)
    aid = _add_run("w1", 5000, 1500, day, hour=7, name="雨战")
    r = weather_service.sync_range(day, day)
    assert r["fetched"] >= 1
    brief = weather_service.coach_brief()
    assert brief["available"] is True and brief["city"] == "杭州"
    a = activity_repo.get_activity(aid)
    w = weather_service.for_activity(a)
    assert w and "rain" in w["tags"]
    res = achievement_service.evaluate()
    unlocked = {x["id"] for x in res["achievements"] if x["unlocked"]}
    assert "weather_rain" in unlocked


def test_prompt_builder_injects_weather_for_coach():
    from runtrainer.ai import prompt_builder
    ctx = {"today": "2026-12-15", "today_decision": {}, "user_note": "今天天气怎么样",
           "weather": {"available": True, "city": "杭州",
                       "current": {"descr": "小雨", "temp": 9, "tmax": 12, "tmin": 5, "wind": 18, "precip": 3},
                       "recent": [{"date": "2026-12-15", "descr": "小雨", "tmin": 5, "tmax": 12}]}}
    p = prompt_builder.build_chat(ctx, [])
    assert "【天气" in p["user"] and "杭州" in p["user"] and "小雨" in p["user"]


def test_bridge_envelope_methods_exist():
    from runtrainer.api import bridge
    api = bridge.Api()
    for name in ("get_achievements", "get_weather", "refresh_weather", "set_weather_location",
                 "list_diaries", "save_diary", "delete_diary", "save_share_image",
                 "list_routes", "save_route", "delete_route", "list_gear", "save_gear",
                 "delete_gear", "assign_gear", "list_gear_activities", "get_identity",
                 "save_identity", "record_more_event", "pace_convert", "pace_presets", "more_overview"):
        assert hasattr(api, name), name
    res = api.get_achievements()
    assert res["ok"] is True and res["data"]["total"] >= 100
    p = api.pace_convert({"mode": "treadmill", "speed_kmh": 10})
    assert p["ok"] and p["data"]["pace_text"] == "6:00"


def test_weather_location_change_clears_cache_and_uses_preset(monkeypatch):
    row = {"code": 1, "precip": 0, "rain": 0, "snow": 0, "tmax": 20, "tmin": 10, "wind": 8,
           "sunrise": "2026-06-01T05:00", "sunset": "2026-06-01T19:00"}
    more_repo.upsert_weather_rows([{**row, "date": "2026-12-15", "descr": "晴", "source": "test"}])
    assert more_repo.get_weather("2026-12-15") is not None
    lat, lon = weather_service.CITY_PRESETS["北京"]
    weather_service.set_location("北京", lat, lon)
    loc = weather_service.get_location()
    assert loc["city"] == "北京" and abs(loc["lat"] - 39.9042) < 0.01
    # 换城市必须清空旧缓存，避免"日期已全 → 不重新拉取"的同步错误
    assert more_repo.get_weather("2026-12-15") is None
    g = weather_service.geocode_city("上海市")
    assert g["city"] == "上海" and abs(g["lon"] - 121.4737) < 0.01
    weather_service.set_location("杭州")


def test_outfit_slots_and_new_avatar_fields():
    # 新字段默认值
    px = more_service.get_identity()["pixel"]
    assert px["hair_highlight"] == "none" and px["hair_highlight_color"]
    assert px["headlamp_color"] and px["shoes_pattern"] == []
    # 保存一个当前装扮到槽位 1（不应改动当前身份）
    more_service.save_identity({"pixel": {"hair_highlight": "left", "hair_highlight_color": "#22d3ee",
                                          "headlamp_color": "#ef4444", "shoes_pattern": ["#ff00dd"] * 24}})
    cur_before = more_service.get_identity()["pixel"]
    slots = more_service.save_outfit_slot(1, "黑红高挑染", cur_before)
    assert slots[0]["name"] == "黑红高挑染" and slots[0]["pixel"]["hair_highlight"] == "left"
    assert slots[1]["pixel"] is None and len(slots) == 3
    # 槽位 2、3 独立保存；不覆盖槽位 1
    slots = more_service.save_outfit_slot(2, "备用方案", {"hair_highlight": "right", "headlamp": True})
    assert slots[0]["pixel"]["hair_highlight"] == "left"
    assert slots[1]["pixel"]["hair_highlight"] == "right"
    assert slots[1]["pixel"]["headlamp"] is True
    assert slots[2]["pixel"] is None
    # 清空槽位 1 不影响槽位 2 和当前身份
    slots = more_service.clear_outfit_slot(1)
    assert slots[0]["pixel"] is None and slots[1]["pixel"] is not None
    assert more_service.get_identity()["pixel"]["hair_highlight"] == "left"
    with pytest.raises(ValueError):
        more_service.save_outfit_slot(4, "x", {"a": 1})
    with pytest.raises(ValueError):
        more_service.save_outfit_slot(1, "x", {})
    # bridge 可用
    from runtrainer.api import bridge
    api = bridge.Api()
    r = api.get_outfit_slots()
    assert r["ok"] and len(r["data"]["slots"]) == 3
    r2 = api.save_outfit_slot(3, "测试", {"hair_highlight": "all"})
    assert r2["ok"] and r2["data"]["slots"][2]["pixel"]["hair_highlight"] == "all"
