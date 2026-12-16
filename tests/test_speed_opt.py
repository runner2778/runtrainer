"""AI 教练提速（均衡方案）回归：默认快档模型、输出上限、提示精简、能力快照复用。"""
from __future__ import annotations

from types import SimpleNamespace

from runtrainer.ai import prompt_builder as pb
from runtrainer.ai.deepseek_client import PROVIDERS
from runtrainer.services import coach_service, settings_service


def test_default_chat_model_is_fast_tier():
    # 全新库没有 ai_model 设置 → 默认快档 deepseek-flash；v4-pro 仍保留为可选
    assert settings_service.get_ai_model() == "deepseek-flash"
    models = PROVIDERS["deepseek"]["models"]
    assert models[0] == "deepseek-flash" and "deepseek-v4-pro" in models
    assert PROVIDERS["deepseek"]["max_tokens"] <= 4096
    assert PROVIDERS["zhipu"]["max_tokens"] <= 4096
    assert PROVIDERS["custom"]["max_tokens"] <= 4096


def test_make_client_defaults_to_flash(monkeypatch, fake_keyring):
    monkeypatch.setattr(settings_service, "is_mock_mode", lambda: False)
    monkeypatch.setattr(settings_service, "get_ai_provider", lambda: "deepseek")
    monkeypatch.setattr(settings_service, "get_ai_key", lambda p: "sk-test")
    c = coach_service._make_client(False)
    assert c.model == "deepseek-flash"
    assert c.max_tokens == 4096


def test_limit_client_tokens_caps_chat_output():
    c = SimpleNamespace(max_tokens=8192)
    out = coach_service._limit_client_tokens(c, coach_service.CHAT_MAX_TOKENS)
    assert out.max_tokens == 2048 and coach_service.CHAT_MAX_TOKENS == 2048
    # 已经是更小上限：不动；没有该属性的桩/Mock：原样返回
    c2 = SimpleNamespace(max_tokens=1024)
    assert coach_service._limit_client_tokens(c2, 2048).max_tokens == 1024
    assert coach_service._limit_client_tokens(object(), 2048) is not None


def test_ability_for_chat_prefers_quick_cache(monkeypatch):
    from runtrainer.services import plan_service
    payload = {"vdot": 59.8, "predictions": {"5K": 1029}, "zones": [],
               "evidence": [{"source": "x"}], "max_hr": 199, "as_of": "2026-12-15",
               "year_bests": [{"distance": "5K"}], "consistency": {"run_weeks": 53},
               "mode": "quick"}
    monkeypatch.setattr(plan_service, "quick_assessment_cached", lambda today=None: payload)
    def _boom():
        raise AssertionError("有缓存时不应重算 wizard_context")
    monkeypatch.setattr(plan_service, "wizard_context", _boom)
    ab = coach_service._ability_for_chat("2026-12-15")
    assert ab["vdot"] == 59.8 and ab["year_bests"] and ab["consistency"]
    # 未命中缓存 → 回退 wizard_context
    monkeypatch.setattr(plan_service, "quick_assessment_cached", lambda today=None: None)
    monkeypatch.setattr(plan_service, "wizard_context", lambda: {"ability": {"vdot": 60.0}})
    assert coach_service._ability_for_chat("2026-12-15")["vdot"] == 60.0


def test_chat_system_prompt_trimmed_but_keeps_key_rules():
    p = pb.CHAT_SYSTEM_PROMPT
    assert len(p) < 5000                      # 原 ~6075 字，精简到 ~3900 字
    for k in ("不用老板、兄弟", "事实纪律", "核对方向", "零基础"):
        assert k in p
    assert "训练者是老板" not in p
    assert '"reply"' in p and "adjustments" in p and "json_object" in p
