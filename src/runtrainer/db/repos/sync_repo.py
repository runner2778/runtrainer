"""同步状态读写（断点续传 + 状态页展示）。"""
from __future__ import annotations

from datetime import datetime, timezone

from ...utils import jsonutil
from ..database import begin_immediate, get_conn, row_to_dict


def _now_ts() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def get_sync_state(source: str) -> dict:
    with get_conn() as conn:
        row = row_to_dict(conn.execute("SELECT * FROM sync_state WHERE source = ?", (source,)).fetchone())
        if row is None:
            return {"source": source, "last_sync_ts": None, "last_error": None, "meta_json": None}
        return row


def set_sync_state(source: str, meta: dict | None = None, error: str | None = None) -> None:
    """成功时记录断点：meta 存游标/上次成功日期等（JSON 序列化）。"""
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO sync_state (source, last_sync_ts, last_error, meta_json) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(source) DO UPDATE SET last_sync_ts = excluded.last_sync_ts, "
            "last_error = excluded.last_error, meta_json = excluded.meta_json",
            (source, _now_ts(), error, jsonutil.dumps(meta) if meta is not None else None),
        )


def record_sync_error(source: str, error: str) -> None:
    """失败时只记错误并刷新尝试时间，保留 meta_json 断点。

    失败不得推进增量游标（否则下次同步会跳过失败窗口），也不得清空
    last_health_date（否则健康数据会被重新回溯拉取）。
    """
    cur = get_sync_state(source)
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO sync_state (source, last_sync_ts, last_error, meta_json) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(source) DO UPDATE SET last_sync_ts = excluded.last_sync_ts, "
            "last_error = excluded.last_error, meta_json = excluded.meta_json",
            (source, _now_ts(), error, cur["meta_json"]),
        )


def merge_sync_meta(source: str, patch: dict, clear_keys: tuple[str, ...] = ()) -> dict:
    """原子地只改 meta 的部分键（读-合并-写在一个写事务里）。

    同步线程写 cursor_ts/last_stats，后台分析线程写 last_analysis_act_ts。
    两边各自「先读全量再回写」时，后写的一方会把对方刚写的键抹掉：分析
    游标被回滚会重复分析（重复计费），cursor 被回滚会重复拉活动。
    """
    with get_conn() as conn:
        begin_immediate(conn)
        row = conn.execute(
            "SELECT meta_json FROM sync_state WHERE source = ?", (source,)).fetchone()
        meta = jsonutil.loads(row[0]) if row and row[0] else {}
        meta = dict(meta) if isinstance(meta, dict) else {}
        meta.update(patch)
        for k in clear_keys:
            meta.pop(k, None)
        conn.execute(
            "INSERT INTO sync_state (source, last_sync_ts, last_error, meta_json) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(source) DO UPDATE SET last_sync_ts = excluded.last_sync_ts, "
            "last_error = NULL, meta_json = excluded.meta_json",
            (source, _now_ts(), None, jsonutil.dumps(meta)),
        )
    return meta


def list_sync_states() -> list[dict]:
    with get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM sync_state")]
