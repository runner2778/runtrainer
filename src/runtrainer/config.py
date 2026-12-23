"""应用配置：数据目录、常量与日志初始化。"""
from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

APP_NAME = "RunTrainer"  # 数据目录/凭据服务名保持不变（改名会丢数据）
APP_TITLE = "SuperTrainer"
ENGINE_VERSION = "1.5.0"  # 批20：10 位大师理论结晶落地——LT1 术语操作义统一为巡航阈、FM final LR-M M 段前/中/后位置轮换（Canova 调制）、双阈值/恢复等引注纠偏（数值锚与 1.3.0 相同）

def _default_data_dir() -> Path:
    """跨平台数据目录：Windows %APPDATA%\\RunTrainer；macOS ~/Library/Application Support/RunTrainer；
    Linux ~/.local/share/RunTrainer。环境变量 RUNTRAINER_DATA_DIR 仅作覆盖（其下再挂 RunTrainer）。"""
    override = os.environ.get("RUNTRAINER_DATA_DIR")
    if override:
        return Path(override) / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / APP_NAME
    return Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share"))) / APP_NAME


DATA_DIR = _default_data_dir()
DB_PATH = DATA_DIR / "runtrainer.db"
RAW_DIR = DATA_DIR / "raw"  # 导入的 FIT/CSV 原文件归档
LOG_DIR = DATA_DIR / "logs"

DEBUG = "--debug" in sys.argv


def web_dir() -> Path:
    """web 前端目录：打包后取 PyInstaller 数据目录，源码运行取仓库内 web/。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass) / "web"
    return Path(__file__).resolve().parents[2] / "web"


def icon_path() -> Path:
    """应用图标（黑红闪电，tools/make_icon.py 生成的多尺寸 ICO）。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass) / "assets" / "supertrainer.ico"
    return Path(__file__).resolve().parents[2] / "assets" / "supertrainer.ico"


def ensure_dirs() -> None:
    for d in (DATA_DIR, RAW_DIR, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)


def init_logging() -> None:
    ensure_dirs()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if DEBUG else logging.INFO)
    fh = RotatingFileHandler(LOG_DIR / "runtrainer.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if DEBUG:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)
