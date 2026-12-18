"""仪表盘像素跑者状态 / 节日与生日装扮 / 个人信息头像。"""
from __future__ import annotations

from datetime import date

from runtrainer.db.repos import more_repo, profile_repo
from runtrainer.services import runner_mood


def _patch_health(monkeypatch, **kw):
    monkeypatch.setattr(runner_mood.health_repo, "get_health_for_date", lambda d: kw or None)


def test_moods_follow_health_and_pb(monkeypatch):
    today = date(2026, 12, 17)
    monkeypatch.setattr(runner_mood, "_pb_recent", lambda t: None)
    # 没数据 → 平平无奇
    _patch_health(monkeypatch)
    s = runner_mood.get_state(today)
    assert s["mood"] == "normal" and s["action"]
    # 睡眠不足 → 黑眼圈
    _patch_health(monkeypatch, sleep_duration_s=5 * 3600, sleep_score=55, stress_avg=30)
    s = runner_mood.get_state(today)
    assert s["mood"] == "dark_circles" and "黑眼圈" in s["mood_label"]
    # 压力/疲劳 → 累得眯眼
    _patch_health(monkeypatch, sleep_duration_s=7 * 3600, sleep_score=75, stress_avg=65, hrv_avg_ms=45)
    s = runner_mood.get_state(today)
    assert s["mood"] == "tired" and "眯眼" in s["action"]
    # 睡得足 → 精力充沛
    _patch_health(monkeypatch, sleep_duration_s=8 * 3600, sleep_score=88, stress_avg=25, hrv_avg_ms=55)
    s = runner_mood.get_state(today)
    assert s["mood"] == "energetic"
    # PB 后 → 神采奕奕（即使睡得一般也优先）
    _patch_health(monkeypatch, sleep_duration_s=6.5 * 3600, sleep_score=70)
    monkeypatch.setattr(runner_mood, "_pb_recent", lambda t: {"distance": "5000m", "milestone": "中国国家三级 17:40", "date": "2026-12-16", "cards": 1})
    s = runner_mood.get_state(today)
    assert s["mood"] == "radiant" and "PB" in s["reason"]


def test_outfits_layer_on_top_of_action(monkeypatch):
    monkeypatch.setattr(runner_mood, "_pb_recent", lambda t: None)
    # 圣诞节 + 没睡好 → 圣诞装扮不覆盖黑眼圈动作
    _patch_health(monkeypatch, sleep_duration_s=5 * 3600, sleep_score=50)
    s = runner_mood.get_state(date(2026, 12, 25))
    assert s["outfit"] == "christmas" and s["mood"] == "dark_circles"
    assert "圣诞帽" in s["props"] and s["greeting"] == "圣诞快乐"
    # 元旦
    s = runner_mood.get_state(date(2027, 1, 1))
    assert s["outfit"] == "newyear" and s["greeting"] == "新年快乐"
    assert any("新年快乐" in p for p in s["props"])
    # 春节
    s = runner_mood.get_state(date(2026, 2, 17))
    assert s["outfit"] == "spring" and s["greeting"] == "新春快乐"
    # 生日优先于节日（12-25 生日 + 圣诞）
    profile_repo.upsert_profile({"birthday": "12-25", "nickname": "阿龙"})
    s = runner_mood.get_state(date(2026, 12, 25))
    assert s["outfit"] == "birthday" and s["is_birthday"] is True
    assert s["greeting"] == "生日快乐！" and "生日蛋糕" in s["props"] and any("彩蛋" in p for p in s["props"])
    assert s["mood"] == "dark_circles"  # 动作依然保留
    assert s["nickname"] == "阿龙"


def test_birthday_saved_and_avatar_state_bridge():
    from runtrainer.api import bridge
    profile_repo.upsert_profile({"birthday": "03-14"})
    assert profile_repo.get_profile()["birthday"] == "03-14"
    api = bridge.Api()
    r = api.get_avatar_state()
    assert r["ok"] is True
    d = r["data"]
    assert "mood" in d and "outfit" in d and "pixel" in d and d["nickname"]
    # get_dashboard 也带 runner
    r2 = api.get_dashboard()
    assert r2["ok"] is True and "runner" in r2["data"]
