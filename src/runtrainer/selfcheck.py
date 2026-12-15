"""打包产物自检（不弹窗口）：迁移 + bridge 冒烟。

console=False 打包后 sys.stdout 可能为 None：先写日志文件，有控制台时才 print。
"""
from __future__ import annotations

import logging
import sys

from . import config
from .api.bridge import Api
from .db import database

log = logging.getLogger("runtrainer.selfcheck")


def _emit(msg: str) -> None:
    log.info(msg)
    try:
        if sys.stdout is not None:
            print(msg)
            sys.stdout.flush()
    except Exception:  # noqa: BLE001 —— 无控制台环境下静默
        pass


def run() -> int:
    config.ensure_dirs()
    config.init_logging()
    database.migrate()
    api = Api()
    s = api.get_settings()
    if not s["ok"]:
        _emit(f"SELFCHECK FAIL: {s['error']}")
        return 1
    ctx = api.get_goal_wizard_context()
    if not ctx["ok"]:
        _emit(f"SELFCHECK FAIL: {ctx['error']}")
        return 1
    _emit("SELFCHECK OK")
    return 0
