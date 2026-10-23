"""AI 上下文预算与传输层重试（不联网）。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from runtrainer.ai import deepseek_client as dc
from runtrainer.ai import prompt_builder as pb


def _resp(text: str):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))])


class _FakeClient:
    """按预设序列依次返回响应或抛异常，记录调用次数。"""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0
        completions = SimpleNamespace(create=self._create)
        self.chat = SimpleNamespace(completions=completions)

    def _create(self, **kwargs):
        self.calls += 1
        out = self.outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def _client(outcomes) -> tuple[dc.DeepSeekClient, _FakeClient]:
    c = dc.DeepSeekClient(api_key="x", model="deepseek-flash")
    fake = _FakeClient(outcomes)
    c._client = fake
    return c, fake


def test_transient_error_is_retried_then_succeeds(monkeypatch):
    monkeypatch.setattr(dc, "TRANSIENT_ERRORS", (ConnectionResetError,))
    monkeypatch.setattr(dc, "RETRY_BACKOFF_S", (0, 0))
    client, fake = _client([ConnectionResetError("断链"), _resp('{"a": 1}')])
    assert client.chat_json("s", "u") == {"a": 1}
    assert fake.calls == 2


def test_transient_error_gives_up_after_backoff_budget(monkeypatch):
    monkeypatch.setattr(dc, "TRANSIENT_ERRORS", (ConnectionResetError,))
    monkeypatch.setattr(dc, "RETRY_BACKOFF_S", (0, 0))
    client, fake = _client([ConnectionResetError("断链")] * 3)
    with pytest.raises(ConnectionResetError):
        client.chat_json("s", "u")
    assert fake.calls == 3          # 首次 + 两次退避重试


def test_non_transient_error_not_retried(monkeypatch):
    monkeypatch.setattr(dc, "TRANSIENT_ERRORS", (ConnectionResetError,))
    monkeypatch.setattr(dc, "RETRY_BACKOFF_S", (0, 0))
    client, fake = _client([PermissionError("key 无效")])
    with pytest.raises(PermissionError):
        client.chat_json("s", "u")
    assert fake.calls == 1


def test_invalid_json_still_retried_once(monkeypatch):
    """原有行为不变：JSON 解析失败用同参重试一次。"""
    client, fake = _client([_resp("不是 JSON"), _resp('{"ok": true}')])
    assert client.chat_json("s", "u") == {"ok": True}
    assert fake.calls == 2


def test_fit_budget_drops_droppable_block_first():
    user = "\n".join(
        ["【最近聊天记录（时间倒序）】"] + ["旧消息" * 200] * 10
        + ["【用户消息（本次，唯一需要回答的内容）】", "今天跑什么"])
    out = pb._fit_budget("sys", user, budget=800)
    assert "【最近聊天记录" not in out
    assert "今天跑什么" in out


def test_fit_budget_middle_truncates_and_keeps_user_message():
    """没有可丢的块时截中间段，尾部用户消息必须留下。"""
    user = "\n".join(["【当前水平预估】"] + ["课" * 300] * 60)
    user += "\n【用户消息（本次，唯一需要回答的内容）】\n明天能跑吗"
    out = pb._fit_budget("sys", user, budget=1000)
    assert "已省略中间部分" in out
    assert "明天能跑吗" in out
    assert len(out) < len(user)


def test_fit_budget_under_budget_returns_original():
    user = "【本周及未来 7 天课表】\n周一 5km"
    assert pb._fit_budget("sys", user, budget=24000) is user
