"""课表自适应规则引擎（自动提议→人工批准）与 AI 教练实时读取数据源。"""
from __future__ import annotations

import copy
import json
from datetime import date, timedelta

import pytest

from runtrainer.db.repos import adjustment_repo, plan_repo
from runtrainer.services import adapt_service, coach_service, plan_service
from runtrainer.utils import dates

REAL_TODAY = dates.today()


@pytest.fixture()
def plan():
    race = REAL_TODAY + timedelta(days=84)
    payload = plan_service.create_goal_and_plan({
        "goal": {"distance_m": 21097, "race_date": race.isoformat(),
                 "target_seconds": None, "vdot": 45.0, "name": "半马"},
        "plan": {"base_weekly_km": 40.0},
    })
    p = plan_repo.get_plan(payload["plan_id"])
    return p, plan_repo.get_workouts(p["id"])


def _hard_day(ws):
    for w in ws:
        if w["kind"] in ("T", "I") and 2 <= int(w["week_index"]) <= 8:
            return w
    raise RuntimeError("未找到强度课")


def _fake_gather(monkeypatch, verdict: str, score: int):
    real_gather = coach_service._gather

    def wrapped(today, extra=False, note=""):
        ctx = real_gather(today, extra, note)
        assert ctx is not None
        ctx = copy.deepcopy(ctx)
        ctx["today_decision"] = {
            "date": today.isoformat(), "verdict": verdict, "verdict_label": "降低负荷",
            "score": score,
            "signals": [{"name": "HRV 偏低", "evidence": "连续 3 天低于基线"}],
            "note": "疲劳信号明显：质量课降为阈值以下或减量约 30%",
        }
        return ctx
    monkeypatch.setattr(coach_service, "_gather", wrapped)


def test_adapt_propose_creates_pending_then_requires_approval(monkeypatch, plan):
    p, ws = plan
    hw = _hard_day(ws)
    d = date.fromisoformat(hw["date"])
    monkeypatch.setattr("runtrainer.utils.dates.today", lambda: d)
    _fake_gather(monkeypatch, "reduce", 2)
    res = adapt_service.propose(today=d, force=True)
    assert res is not None and res["adjustments"] >= 1
    adv = coach_service.load_advice(d.isoformat())
    assert adv["model"] == adapt_service.MODEL_TAG and len(adv["ids"]) >= 1
    rows = [adjustment_repo.get_adjustment(i) for i in adv["ids"]]
    target = next(r for r in rows if r["workout_id"] == hw["id"])
    assert target["status"] == "pending" and target["action"] == "modify"
    changes = json.loads(target["changes_json"])
    assert changes["kind"] == "E"  # reduce 下质量课降为轻松跑
    assert "HRV" in target["reason"]
    # 未批准前课表不变
    assert plan_repo.get_workout(hw["id"])["kind"] == hw["kind"]
    # 人工批准后才生效
    out = coach_service.decide_advice(True)
    assert out["applied"] >= 1
    assert plan_repo.get_workout(hw["id"])["kind"] == "E"


def test_adapt_propose_unchanged_when_inputs_same(monkeypatch, plan):
    p, ws = plan
    hw = _hard_day(ws)
    d = date.fromisoformat(hw["date"])
    monkeypatch.setattr("runtrainer.utils.dates.today", lambda: d)
    _fake_gather(monkeypatch, "reduce", 2)
    r1 = adapt_service.propose(today=d, force=True)
    assert r1 and r1.get("adjustments") is not None
    r2 = adapt_service.propose(today=d)
    assert r2 == {"unchanged": True}


def test_adapt_propose_no_change_writes_summary_only(monkeypatch, plan):
    p, ws = plan
    # 取一个普通计划日（非强度课优先）
    w = next((x for x in ws if x["kind"] == "E" and 2 <= int(x["week_index"]) <= 8), ws[0])
    d = date.fromisoformat(w["date"])
    monkeypatch.setattr("runtrainer.utils.dates.today", lambda: d)
    _fake_gather(monkeypatch, "execute", 0)
    res = adapt_service.propose(today=d, force=True)
    assert res is not None and res["adjustments"] == 0
    adv = coach_service.load_advice(d.isoformat())
    assert adv["model"] == adapt_service.MODEL_TAG
    assert adv["ids"] == []
    assert "无需调整" in adv["summary"]


def test_adapt_does_not_overwrite_ai_advice(monkeypatch, plan):
    p, ws = plan
    d = date.fromisoformat(ws[0]["date"])
    from runtrainer.db.repos import kv_repo
    from runtrainer.utils import jsonutil
    key = coach_service._advice_key(d.isoformat())
    kv_repo.set_app_state(key, jsonutil.dumps({
        "ids": [], "summary": "AI 今日建议", "readiness": "good",
        "key_signals": [], "weekly_notes": "", "guardrail_log": [],
        "extra_requested": False, "model": "deepseek-v4-pro"}))
    kv_repo.set_app_state(coach_service._latest_key(d.isoformat()), key)
    res = adapt_service.propose(today=d, force=False)
    assert res and "skipped" in res
    assert coach_service.load_advice(d.isoformat())["model"] == "deepseek-v4-pro"


def test_live_refresh_via_data_source_and_prompt_block(monkeypatch):
    from runtrainer.services import settings_service
    from runtrainer.garmin import sync_service
    from runtrainer.ai import prompt_builder as pb
    monkeypatch.setattr(settings_service, "is_mock_mode", lambda: False)
    monkeypatch.setattr(settings_service, "get_data_source", lambda: "garmin_personal")
    calls = []

    def fake_refresh(hours=48):
        calls.append(hours)
        return {"source": "garmin", "source_label": "佳明官方 Personal API",
                "activities": 3, "activities_new": 1, "health_days": 2}

    monkeypatch.setattr(sync_service, "refresh_recent", fake_refresh)
    r = coach_service._maybe_live_refresh("帮我看看最新手表数据")
    assert r["ok"] and r["activities_new"] == 1 and calls == [48]
    r2 = coach_service._maybe_live_refresh("再看一眼最新数据")
    assert r2["recently_refreshed"] is True and calls == [48]  # 60s 冷却内不重复打接口
    assert coach_service._maybe_live_refresh("今天训练很累") is None  # 非实时类消息不触发

    monkeypatch.setattr(pb, "_context_blocks", lambda ctx: [])
    prompt = pb.build_chat({"today": "2026-12-15", "user_note": "看看最新数据",
                            "live_refresh": r}, history=[])
    assert "【实时数据源读取】" in prompt["user"]
    assert "佳明官方 Personal API" in prompt["user"] and "新增 1 条" in prompt["user"]


def test_live_refresh_failure_degrades_gracefully(monkeypatch):
    from runtrainer.services import settings_service
    from runtrainer.garmin import sync_service
    from runtrainer.ai import prompt_builder as pb
    monkeypatch.setattr(settings_service, "is_mock_mode", lambda: False)
    monkeypatch.setattr(settings_service, "get_data_source", lambda: "coros")

    def boom(hours=48):
        raise RuntimeError("接口超时")

    monkeypatch.setattr(sync_service, "refresh_recent", boom)
    r = coach_service._maybe_live_refresh("同步一下手表最新数据")
    assert r["ok"] is False and "接口超时" in r["error"]
    monkeypatch.setattr(pb, "_context_blocks", lambda ctx: [])
    prompt = pb.build_chat({"today": "2026-12-15", "user_note": "同步最新数据",
                            "live_refresh": r}, history=[])
    assert "读取最新数据失败" in prompt["user"]
