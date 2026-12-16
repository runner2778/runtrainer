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
    # 服务商上限保持 8192（deepseek-flash 的隐藏 reasoning tokens 也计入 max_tokens，
    # 上限太小会截断 JSON）；聊天调用单独压到 4096
    assert PROVIDERS["deepseek"]["max_tokens"] == 8192
    assert coach_service.CHAT_MAX_TOKENS == 4096


def test_make_client_defaults_to_flash(monkeypatch, fake_keyring):
    from runtrainer.ai.deepseek_client import resolve_extra_body
    monkeypatch.setattr(settings_service, "is_mock_mode", lambda: False)
    monkeypatch.setattr(settings_service, "get_ai_provider", lambda: "deepseek")
    monkeypatch.setattr(settings_service, "get_ai_key", lambda p: "sk-test")
    c = coach_service._make_client(False)
    assert c.model == "deepseek-flash"
    assert c.max_tokens == 8192
    # deepseek-flash 默认关闭深度思考（否则隐藏 reasoning tokens 会拖慢到数十秒）
    assert c.extra_body == {"thinking": {"type": "disabled"}}
    assert resolve_extra_body("deepseek", "deepseek-flash") == {"thinking": {"type": "disabled"}}
    # v4-pro 保留默认思考（手动切换即为了更强推理）
    assert resolve_extra_body("deepseek", "deepseek-v4-pro") is None


def test_limit_client_tokens_caps_chat_output():
    c = SimpleNamespace(max_tokens=8192)
    out = coach_service._limit_client_tokens(c, coach_service.CHAT_MAX_TOKENS)
    assert out.max_tokens == 4096 and coach_service.CHAT_MAX_TOKENS == 4096
    # 已经是更小上限：不动；没有该属性的桩/Mock：原样返回
    c2 = SimpleNamespace(max_tokens=1024)
    assert coach_service._limit_client_tokens(c2, 4096).max_tokens == 1024
    assert coach_service._limit_client_tokens(object(), 4096) is not None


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


def test_openai_client_is_reused_across_messages():
    """同一 base_url+key 的两次聊天复用同一个 OpenAI 客户端（httpx 连接池 keep-alive），
    避免每条消息重新 DNS/TCP/TLS 握手导致偶发数十秒延迟。"""
    from runtrainer.ai import deepseek_client as dc
    c1 = dc.DeepSeekClient(api_key="sk-shared-test", model="deepseek-flash", base_url="https://example.invalid/v1")
    c2 = dc.DeepSeekClient(api_key="sk-shared-test", model="deepseek-flash", base_url="https://example.invalid/v1")
    c3 = dc.DeepSeekClient(api_key="sk-other-test", model="deepseek-flash", base_url="https://example.invalid/v1")
    assert c1._client is c2._client
    assert c1._client is not c3._client


def test_chat_json_bumps_max_tokens_when_truncated():
    """deepseek-flash 的隐藏 reasoning tokens 计入 max_tokens：被截断（finish_reason=length）
    时自动把上限加倍重试一次，而不是同参再截断一次。"""
    from runtrainer.ai import deepseek_client as dc
    calls = []

    def create(**kwargs):
        calls.append(kwargs["max_tokens"])
        if len(calls) == 1:
            return SimpleNamespace(choices=[SimpleNamespace(
                finish_reason="length",
                message=SimpleNamespace(content='{"reply":"被截断的回复'))])
        return SimpleNamespace(choices=[SimpleNamespace(
            finish_reason="stop", message=SimpleNamespace(content='{"reply":"好的"}'))])

    c = dc.DeepSeekClient(api_key="x", model="deepseek-flash", max_tokens=4096)
    c._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    assert c.chat_json("s", "u") == {"reply": "好的"}
    assert calls == [4096, 8192]


def test_chat_system_prompt_trimmed_but_keeps_key_rules():
    p = pb.CHAT_SYSTEM_PROMPT
    assert len(p) < 5000                      # 原 ~6075 字，精简到 ~3900 字
    for k in ("不用老板、兄弟", "事实纪律", "核对方向", "零基础"):
        assert k in p
    assert "训练者是老板" not in p
    assert '"reply"' in p and "adjustments" in p and "json_object" in p
