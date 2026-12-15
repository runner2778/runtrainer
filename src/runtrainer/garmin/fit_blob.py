"""FIT 字节流解析：官方 API 返回的原始 FIT（或含 FIT 的 ZIP）→ RawActivity。

用于佳明 Personal API 的 ``/download-service/files/activity/{id}`` 与高驰 MCP 的
FIT 下载链接：两者都可能直接给 FIT 字节，也可能给 ZIP 包。
只取 ZIP 里第一个 .fit 条目并用内存读取，不整包解压（防路径穿越）。
"""
from __future__ import annotations

import io
import logging
import os
import tempfile
import zipfile

from .adapter import RawActivity

log = logging.getLogger(__name__)


def parse_fit_blob(blob: bytes) -> RawActivity | None:
    """解析 FIT/ZIP 字节为 RawActivity；失败返回 None（调用方保留概要数据）。"""
    if not blob:
        return None
    from .fit_importer import parse_fit
    data = blob
    if blob[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(blob)) as zf:
                names = [n for n in zf.namelist() if n.lower().endswith(".fit")]
                if not names:
                    return None
                data = zf.read(names[0])
        except (zipfile.BadZipFile, KeyError) as e:
            log.debug("FIT ZIP 解析失败: %s", e)
            return None
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(suffix=".fit", prefix="runtrainer_fit_")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return parse_fit(tmp_path)
    except Exception as e:  # FIT 解析失败不影响概要数据
        log.debug("FIT 解析失败: %s", e)
        return None
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
