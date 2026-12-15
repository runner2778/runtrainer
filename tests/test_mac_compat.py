"""跨平台（macOS/Linux）兼容防护：数据目录、剪贴板、OCR 在非 Windows 上不崩。"""
from __future__ import annotations

import sys

import pytest


def test_data_dir_defaults_per_platform(monkeypatch):
    import runtrainer.config as config
    monkeypatch.delenv("RUNTRAINER_DATA_DIR", raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    assert str(config._default_data_dir()).replace("\\", "/").endswith("Library/Application Support/RunTrainer")
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", r"C:\Users\x\AppData\Roaming")
    assert str(config._default_data_dir()).replace("\\", "/").endswith("AppData/Roaming/RunTrainer")
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_DATA_HOME", "/home/x/.local/share")
    assert str(config._default_data_dir()).replace("\\", "/").endswith("/home/x/.local/share/RunTrainer")
    # 环境变量覆盖仍在其下挂 RunTrainer（测试隔离依赖此语义）
    monkeypatch.setenv("RUNTRAINER_DATA_DIR", "/tmp/rt")
    assert str(config._default_data_dir()).replace("\\", "/").endswith("/tmp/rt/RunTrainer")


def test_clipboard_read_text_safe_without_win32(monkeypatch):
    from runtrainer.utils import clipboard
    monkeypatch.setattr(clipboard, "_user32", None)
    assert clipboard.read_text() is None


def test_ocr_reports_clear_error_on_non_windows(monkeypatch):
    from runtrainer.services import ocr_service
    monkeypatch.setattr(sys, "platform", "darwin")
    with pytest.raises(RuntimeError) as ei:
        ocr_service.recognize_text("whatever.png")
    assert "仅支持 Windows" in str(ei.value)


def test_app_guards_non_windows(monkeypatch):
    import runtrainer.app as app
    monkeypatch.setattr(sys, "platform", "darwin")
    assert app._acquire_single_instance() is True  # 不在非 Windows 上碰 ctypes.windll
    app._apply_window_icon("x")  # 应安全空操作
    app._fallback_error("boom")  # 仅日志，不抛异常
