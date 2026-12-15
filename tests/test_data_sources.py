"""决赛新增：多数据源（佳明官方 Personal API / 账号密码 / 高驰 MCP）、自定义 AI 接口、
教练按需读运动数据。均为离线测试。"""
from __future__ import annotations

import time
from datetime import date, datetime

import pytest

from runtrainer.db.repos import activity_repo, health_repo
from runtrainer.services import coach_service, settings_service
from runtrainer.utils import dates


# ---- 设置层 ----
def test_garmin_api_key_and_coros_tokens_roundtrip(fake_keyring):
    assert settings_service.get_garmin_api_key() is None
    settings_service.set_garmin_api_key("  KEY-XYZ  ")
    assert settings_service.get_garmin_api_key() == "KEY-XYZ"
    settings_service.clear_garmin_api_key()
    assert settings_service.get_garmin_api_key() is None

    assert settings_service.get_coros_tokens() is None
    tok = {"access_token": "at-1", "refresh_token": "rt-1", "client_id": "cid",
           "expires_at": time.time() + 3600}
    settings_service.set_coros_tokens(tok)
    got = settings_service.get_coros_tokens()
    assert got["access_token"] == "at-1" and got["refresh_token"] == "rt-1"
    settings_service.clear_coros_tokens()
    assert settings_service.get_coros_tokens() is None


def test_data_source_default_and_validation():
    assert settings_service.get_data_source() == "garmin_account"
    settings_service.set_data_source("garmin_personal")
    assert settings_service.get_data_source() == "garmin_personal"
    settings_service.set_data_source("coros")
    assert settings_service.get_data_source() == "coros"
    with pytest.raises(ValueError):
        settings_service.set_data_source("strava")


def test_bridge_settings_exposes_new_fields_and_saves(fake_keyring):
    from runtrainer.api.bridge import Api
    api = Api()
    s = api.get_settings()["data"]
    for k in ("data_source", "data_sources", "has_garmin_api_key", "coros_connected",
              "ai_custom_base_url"):
        assert k in s
    assert len(s["data_sources"]) == 3
    assert api.save_garmin_api_key("  ")["ok"] is False  # 空 Key 拒绝
    assert api.save_garmin_api_key("KEY-1")["ok"] is True
    assert api.get_settings()["data"]["has_garmin_api_key"] is True
    assert api.clear_garmin_api_key()["ok"] is True
    assert api.set_setting("data_source", "garmin_personal")["ok"] is True
    assert settings_service.get_data_source() == "garmin_personal"
    assert api.set_setting("ai_custom_base_url", "https://api.example.com/v1")["ok"] is True
    assert settings_service.get_ai_custom_base_url() == "https://api.example.com/v1"
    assert api.save_ai_key("custom", "sk-custom")["ok"] is True
    assert settings_service.get_ai_key("custom") == "sk-custom"


# ---- 适配器选择 ----
def test_get_adapter_selects_by_data_source(monkeypatch, fake_keyring):
    from runtrainer.garmin import sync_service
    from runtrainer.garmin.adapter import AdapterError
    from runtrainer.garmin.coros_adapter import CorosAdapter
    from runtrainer.garmin.garminconnect_adapter import GarminConnectAdapter
    from runtrainer.garmin.personal_api_adapter import GarminPersonalApiAdapter
    monkeypatch.setattr(settings_service, "is_mock_mode", lambda: False)

    settings_service.set_data_source("garmin_personal")
    with pytest.raises(AdapterError):
        sync_service.get_adapter()  # 没 Key
    settings_service.set_garmin_api_key("KEY-1")
    a = sync_service.get_adapter()
    assert isinstance(a, GarminPersonalApiAdapter)
    assert a._api_key == "KEY-1"

    settings_service.set_data_source("coros")
    with pytest.raises(AdapterError):
        sync_service.get_adapter()  # 没授权
    settings_service.set_coros_tokens({"access_token": "at", "expires_at": time.time() + 99})
    a2 = sync_service.get_adapter()
    assert isinstance(a2, CorosAdapter)

    settings_service.set_data_source("garmin_account")
    with pytest.raises(AdapterError):
        sync_service.get_adapter()
    settings_service.set_garmin_credentials("user@x.com", "pw")
    a3 = sync_service.get_adapter()
    assert isinstance(a3, GarminConnectAdapter)


def test_activity_source_label():
    from runtrainer.garmin.mock_adapter import MockAdapter
    from runtrainer.garmin.coros_adapter import CorosAdapter
    from runtrainer.garmin.garminconnect_adapter import GarminConnectAdapter
    from runtrainer.garmin.personal_api_adapter import GarminPersonalApiAdapter
    from runtrainer.garmin.sync_service import _activity_source
    assert _activity_source(MockAdapter()) == "garmin"
    assert _activity_source(GarminConnectAdapter("u", "p")) == "garmin"
    assert _activity_source(GarminPersonalApiAdapter("k", tokenstore="x")) == "garmin"
    assert _activity_source(CorosAdapter({"access_token": "a"})) == "coros"


# ---- 自定义 AI（OpenAI 兼容）----
def test_custom_ai_provider_uses_internal_base_url_and_model(monkeypatch, fake_keyring):
    from runtrainer.ai.deepseek_client import PROVIDERS, DeepSeekClient
    assert "custom" in PROVIDERS and PROVIDERS["custom"]["free_text"]
    monkeypatch.setattr(settings_service, "is_mock_mode", lambda: False)
    monkeypatch.setattr(settings_service, "get_ai_provider", lambda: "custom")
    monkeypatch.setattr(settings_service, "get_ai_key", lambda p: "sk-test")
    monkeypatch.setattr(settings_service, "get_ai_model", lambda: "qwen-plus")
    monkeypatch.setattr(settings_service, "get_ai_custom_base_url", lambda: "")
    with pytest.raises(RuntimeError) as ei:
        coach_service._make_client(False)
    assert "Base URL" in str(ei.value)
    monkeypatch.setattr(settings_service, "get_ai_custom_base_url",
                        lambda: "https://api.example.com/v1")
    c = coach_service._make_client(False)
    assert isinstance(c, DeepSeekClient)
    assert c.model == "qwen-plus"
    assert "api.example.com" in str(c._client.base_url)


# ---- 教练按需读取运动数据 ----
def _insert_act(day: date, km: float, eid: str, hr=150.0, name="晨跑"):
    activity_repo.upsert_activity({
        "source": "garmin", "external_id": eid, "file_path": None,
        "name": name, "sport": "跑步",
        "start_ts": dates.date_to_ts(day) + 7 * 3600, "tz_offset_min": 0,
        "duration_s": int(km * 330), "distance_m": km * 1000,
        "avg_pace_s_km": 330.0, "avg_hr": hr, "laps_json": None, "has_samples": 0,
    })


def test_on_demand_data_queries_month():
    _insert_act(date(2026, 11, 3), 10.0, "a1", hr=150.0, name="阈值课")
    _insert_act(date(2026, 11, 10), 5.0, "a2", hr=135.0, name="轻松跑")
    _insert_act(date(2026, 12, 1), 8.0, "a3", hr=140.0, name="十二月跑")
    health_repo.upsert_daily_health("2026-11-03", {
        "source": "garmin", "sleep_duration_s": 27000.0, "hrv_avg_ms": 55.0,
        "resting_hr": 46.0, "stress_avg": 30.0})
    dq = coach_service._on_demand_data(date(2026, 12, 15), "我11月跑了多少公里")
    assert dq is not None
    assert dq["start"] == "2026-11-01" and dq["end"] == "2026-11-30"
    assert dq["totals"]["count"] == 2
    assert dq["totals"]["km"] == 15.0
    assert [a["date"] for a in dq["activities"]] == ["2026-11-10", "2026-11-03"]
    assert dq["health"]["avg_resting_hr"] == 46.0
    assert dq["health"]["avg_sleep_h"] == 7.5


def test_on_demand_data_none_for_non_query():
    assert coach_service._on_demand_data(date(2026, 12, 15), "你好") is None
    assert coach_service._on_demand_data(date(2026, 12, 15), "今天该跑什么") is None


def test_build_chat_includes_on_demand_block(monkeypatch):
    from runtrainer.ai import prompt_builder as pb
    monkeypatch.setattr(pb, "_context_blocks", lambda ctx: [])
    ctx = {
        "today": "2026-12-15",
        "user_note": "我11月跑了多少公里",
        "data_query": {
            "label": "2026年11月", "start": "2026-11-01", "end": "2026-11-30",
            "totals": {"count": 2, "km": 15.0, "hours": 1.7, "avg_pace_s_km": 330.0,
                       "avg_hr": 142.5, "longest_km": 10.0, "longest_date": "2026-11-03"},
            "activities": [
                {"date": "2026-11-10", "name": "轻松跑", "distance_km": 5.0,
                 "duration_min": 27.5, "avg_pace_s_km": 330.0, "avg_hr": 135.0,
                 "max_hr": None, "rpe": 5},
                {"date": "2026-11-03", "name": "阈值课", "distance_km": 10.0,
                 "duration_min": 55.0, "avg_pace_s_km": 330.0, "avg_hr": 150.0,
                 "max_hr": 170.0, "rpe": None},
            ],
            "truncated": False,
            "health": {"days": 1, "avg_sleep_h": 7.5, "avg_hrv_ms": 55.0,
                       "avg_resting_hr": 46.0, "avg_stress": 30.0},
        },
    }
    prompt = pb.build_chat(ctx, history=[])
    user = prompt["user"]
    assert "【按需检索的训练数据" in user
    assert "2026年11月" in user
    assert "共 2 次跑步" in user and "合计 15.0 km" in user
    assert "2026-11-10 5km" in user and "「轻松跑」" in user
    assert "平均静息心率 46 bpm" in user
    assert "我11月跑了多少公里" in user
