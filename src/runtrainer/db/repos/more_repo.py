"""「更多」模块数据访问：事件键值 / 日记 / 路线 / 装备 / 天气缓存 / 成就 / PB 卡。"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from ..database import get_conn, row_to_dict


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------- 键值事件（身份配置、工具使用记录、天气地点等） ----------------
def get_event(key: str, default=None):
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM more_events WHERE key = ?", (key,)).fetchone()
    if not row or row["value"] is None:
        return default
    try:
        return json.loads(row["value"])
    except (TypeError, json.JSONDecodeError):
        return row["value"]


def set_event(key: str, value) -> None:
    raw = json.dumps(value, ensure_ascii=False)
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO more_events (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, raw, _now()))


def delete_event(key: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM more_events WHERE key = ?", (key,))


def list_events(prefix: str = "") -> dict:
    with get_conn() as conn:
        if prefix:
            rows = conn.execute(
                "SELECT key, value FROM more_events WHERE key LIKE ?", (prefix + "%",)).fetchall()
        else:
            rows = conn.execute("SELECT key, value FROM more_events").fetchall()
    out = {}
    for r in rows:
        try:
            out[r["key"]] = json.loads(r["value"]) if r["value"] is not None else None
        except (TypeError, json.JSONDecodeError):
            out[r["key"]] = r["value"]
    return out


# ---------------- 日记 ----------------
def list_diaries(limit: int = 200) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT d.*, a.name AS activity_name, a.start_ts AS activity_start_ts, "
            "a.distance_m AS activity_distance_m, a.duration_s AS activity_duration_s, "
            "r.name AS route_name, r.points_json AS route_points_json, "
            "g.gear_id AS gear_id, gi.name AS gear_name "
            "FROM diary_entries d "
            "LEFT JOIN activities a ON a.id = d.activity_id "
            "LEFT JOIN routes r ON r.id = d.route_id "
            "LEFT JOIN gear_usage g ON g.activity_id = d.activity_id "
            "LEFT JOIN gear_items gi ON gi.id = g.gear_id "
            "ORDER BY COALESCE(d.entry_date, '0000') DESC, d.id DESC LIMIT ?", (limit,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        for k in ("tags", "weather_json"):
            if d.get(k):
                try:
                    d[k] = json.loads(d[k])
                except (TypeError, json.JSONDecodeError):
                    pass
        if d.get("route_points_json"):
            try:
                d["route_points"] = json.loads(d["route_points_json"])
            except (TypeError, json.JSONDecodeError):
                d["route_points"] = []
        out.append(d)
    return out


def get_diary(diary_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM diary_entries WHERE id = ?", (diary_id,)).fetchone()
    return dict(row) if row else None


def save_diary(data: dict) -> int:
    now = _now()
    tags = data.get("tags")
    tags_s = json.dumps(tags, ensure_ascii=False) if isinstance(tags, (list, dict)) else (tags or None)
    weather_s = data.get("weather_json")
    if isinstance(weather_s, (list, dict)):
        weather_s = json.dumps(weather_s, ensure_ascii=False)
    with get_conn() as conn:
        if data.get("id"):
            conn.execute(
                "UPDATE diary_entries SET activity_id=?, entry_date=?, title=?, content=?, "
                "bg_image=?, route_id=?, rating=?, tags=?, weather_json=?, updated_at=? WHERE id=?",
                (data.get("activity_id"), data.get("entry_date"), data.get("title"),
                 data.get("content"), data.get("bg_image"), data.get("route_id"),
                 data.get("rating"), tags_s, weather_s, now, int(data["id"])))
            return int(data["id"])
        cur = conn.execute(
            "INSERT INTO diary_entries (activity_id, entry_date, title, content, bg_image, "
            "route_id, rating, tags, weather_json, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (data.get("activity_id"), data.get("entry_date"), data.get("title"),
             data.get("content"), data.get("bg_image"), data.get("route_id"),
             data.get("rating"), tags_s, weather_s, now, now))
        return cur.lastrowid


def delete_diary(diary_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM diary_entries WHERE id = ?", (diary_id,))
        return cur.rowcount > 0


# ---------------- 路线 ----------------
def list_routes() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM routes ORDER BY builtin DESC, distance_m ASC, id ASC").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["points"] = json.loads(d.pop("points_json") or "[]")
        except (TypeError, json.JSONDecodeError):
            d["points"] = []
        out.append(d)
    return out


def get_route(route_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM routes WHERE id = ?", (route_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    try:
        d["points"] = json.loads(d.pop("points_json") or "[]")
    except (TypeError, json.JSONDecodeError):
        d["points"] = []
    return d


def get_route_by_key(key: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM routes WHERE key = ?", (key,)).fetchone()
    return dict(row) if row else None


def insert_route(data: dict) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO routes (key, name, distance_m, description, points_json, builtin, "
            "unlock_rule, unlock_value, unlocked_at, source_activity_id, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (data.get("key"), data.get("name"), data.get("distance_m"),
             data.get("description"), json.dumps(data.get("points") or []),
             1 if data.get("builtin") else 0, data.get("unlock_rule"),
             data.get("unlock_value"), data.get("unlocked_at"),
             data.get("source_activity_id"), _now()))
        return cur.lastrowid


def update_route(route_id: int, data: dict) -> None:
    sets, vals = [], []
    for k in ("name", "distance_m", "description", "unlocked_at", "unlock_rule", "unlock_value"):
        if k in data:
            sets.append(f"{k} = ?")
            vals.append(data[k])
    if "points" in data:
        sets.append("points_json = ?")
        vals.append(json.dumps(data["points"] or []))
    if not sets:
        return
    vals.append(int(route_id))
    with get_conn() as conn:
        conn.execute(f"UPDATE routes SET {', '.join(sets)} WHERE id = ?", tuple(vals))


def delete_builtin_routes() -> int:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM routes WHERE builtin = 1")
        return cur.rowcount


def delete_route(route_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM routes WHERE id = ? AND builtin = 0", (route_id,))
        return cur.rowcount > 0


# ---------------- 装备 ----------------
def list_gear() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT g.*, COALESCE(u.km, 0) AS used_km, COALESCE(u.cnt, 0) AS used_count, "
            "COALESCE(u.avg_feel, NULL) AS avg_feel, u.last_date AS last_used "
            "FROM gear_items g LEFT JOIN ("
            "  SELECT gu.gear_id AS gear_id, SUM(COALESCE(a.distance_m, 0))/1000.0 AS km, "
            "  COUNT(*) AS cnt, AVG(gu.feel) AS avg_feel, MAX(date(a.start_ts, 'unixepoch', 'localtime')) AS last_date "
            "  FROM gear_usage gu JOIN activities a ON a.id = gu.activity_id GROUP BY gu.gear_id"
            ") u ON u.gear_id = g.id ORDER BY g.retired ASC, g.id DESC").fetchall()
    return [dict(r) for r in rows]


def get_gear(gear_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM gear_items WHERE id = ?", (gear_id,)).fetchone()
    return dict(row) if row else None


def save_gear(data: dict) -> int:
    now = _now()
    fields = ("name", "brand", "model", "kind", "color", "image", "purchase_date",
              "price", "initial_km", "retired", "notes")
    vals = [data.get(f) for f in fields]
    with get_conn() as conn:
        if data.get("id"):
            conn.execute(
                "UPDATE gear_items SET name=?, brand=?, model=?, kind=?, color=?, image=?, "
                "purchase_date=?, price=?, initial_km=?, retired=?, notes=?, updated_at=? WHERE id=?",
                (*vals, now, int(data["id"])))
            return int(data["id"])
        cur = conn.execute(
            "INSERT INTO gear_items (name, brand, model, kind, color, image, purchase_date, "
            "price, initial_km, retired, notes, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (*vals, now, now))
        return cur.lastrowid


def delete_gear(gear_id: int) -> bool:
    with get_conn() as conn:
        cur = conn.execute("DELETE FROM gear_items WHERE id = ?", (gear_id,))
        return cur.rowcount > 0


def set_gear_usage(activity_id: int, gear_id: int | None, feel=None, note: str | None = None) -> None:
    now = _now()
    with get_conn() as conn:
        if gear_id is None:
            conn.execute("DELETE FROM gear_usage WHERE activity_id = ?", (activity_id,))
            return
        conn.execute(
            "INSERT INTO gear_usage (activity_id, gear_id, feel, note, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?) ON CONFLICT(activity_id) DO UPDATE SET "
            "gear_id=excluded.gear_id, feel=excluded.feel, note=excluded.note, updated_at=excluded.updated_at",
            (activity_id, gear_id, feel, note, now, now))


def list_gear_usage_activities(limit: int = 60) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT a.id, a.name, a.start_ts, a.distance_m, a.duration_s, a.avg_pace_s_km, "
            "gu.gear_id, gu.feel, gu.note "
            "FROM activities a LEFT JOIN gear_usage gu ON gu.activity_id = a.id "
            "WHERE a.distance_m IS NOT NULL ORDER BY a.start_ts DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_gear_usage(activity_id: int) -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT gu.*, g.name AS gear_name FROM gear_usage gu "
            "LEFT JOIN gear_items g ON g.id = gu.gear_id WHERE gu.activity_id = ?",
            (activity_id,)).fetchone()
    return dict(row) if row else None


def gear_feel_logs(gear_id: int, limit: int = 30) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT gu.activity_id, gu.feel, gu.note, gu.updated_at, a.start_ts, a.name, a.distance_m "
            "FROM gear_usage gu JOIN activities a ON a.id = gu.activity_id "
            "WHERE gu.gear_id = ? AND (gu.feel IS NOT NULL OR gu.note IS NOT NULL AND gu.note <> '') "
            "ORDER BY a.start_ts DESC LIMIT ?", (gear_id, limit)).fetchall()
    return [dict(r) for r in rows]


# ---------------- 天气缓存 ----------------
def upsert_weather_rows(rows: list[dict]) -> int:
    now = _now()
    n = 0
    with get_conn() as conn:
        for w in rows:
            if not w.get("date"):
                continue
            conn.execute(
                "INSERT INTO daily_weather (date, tmax, tmin, tmean, precip, rain, snow, wind, "
                "code, descr, sunrise, sunset, source, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(date) DO UPDATE SET tmax=excluded.tmax, tmin=excluded.tmin, "
                "tmean=excluded.tmean, precip=excluded.precip, rain=excluded.rain, snow=excluded.snow, "
                "wind=excluded.wind, code=excluded.code, descr=excluded.descr, sunrise=excluded.sunrise, "
                "sunset=excluded.sunset, source=excluded.source, fetched_at=excluded.fetched_at",
                (w["date"], w.get("tmax"), w.get("tmin"), w.get("tmean"), w.get("precip"),
                 w.get("rain"), w.get("snow"), w.get("wind"), w.get("code"), w.get("descr"),
                 w.get("sunrise"), w.get("sunset"), w.get("source"), now))
            n += 1
    return n


def clear_weather() -> None:
    """清空天气缓存（切换城市时必须清掉旧地点缓存，否则日期齐全导致不重新拉取）。"""
    with get_conn() as conn:
        conn.execute("DELETE FROM daily_weather")


def get_weather(date_str: str) -> dict | None:
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM daily_weather WHERE date = ?", (date_str,)).fetchone()
    return dict(row) if row else None


def list_weather(start: str | None = None, end: str | None = None) -> list[dict]:
    with get_conn() as conn:
        if start and end:
            rows = conn.execute(
                "SELECT * FROM daily_weather WHERE date BETWEEN ? AND ? ORDER BY date", (start, end)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM daily_weather ORDER BY date").fetchall()
    return [dict(r) for r in rows]


def weather_date_bounds() -> tuple[str | None, str | None]:
    with get_conn() as conn:
        row = conn.execute("SELECT MIN(date) AS lo, MAX(date) AS hi FROM daily_weather").fetchone()
    return (row["lo"], row["hi"]) if row else (None, None)


# ---------------- 成就 / PB 卡 ----------------
def list_achievements() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM achievements").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        if d.get("meta_json"):
            try:
                d["meta"] = json.loads(d["meta_json"])
            except (TypeError, json.JSONDecodeError):
                d["meta"] = None
        out.append(d)
    return out


def unlock_achievement(ach_id: str, tier: str, progress: float | None = None, meta: dict | None = None) -> bool:
    now = _now()
    with get_conn() as conn:
        row = conn.execute("SELECT id FROM achievements WHERE id = ?", (ach_id,)).fetchone()
        if row:
            return False
        conn.execute(
            "INSERT INTO achievements (id, unlocked_at, tier, progress, meta_json) VALUES (?,?,?,?,?)",
            (ach_id, now, tier, progress, json.dumps(meta, ensure_ascii=False) if meta else None))
        return True


def list_pb_cards(distance_key: str | None = None) -> list[dict]:
    with get_conn() as conn:
        if distance_key:
            rows = conn.execute(
                "SELECT * FROM pb_cards WHERE distance_key = ? ORDER BY time_s ASC, achieved_date DESC",
                (distance_key,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM pb_cards ORDER BY achieved_date DESC, id DESC").fetchall()
    return [dict(r) for r in rows]


def get_pb_card_keys() -> set[str]:
    with get_conn() as conn:
        rows = conn.execute("SELECT card_key FROM pb_cards").fetchall()
    return {r["card_key"] for r in rows}


def insert_pb_card(card: dict) -> int | None:
    now = _now()
    with get_conn() as conn:
        try:
            cur = conn.execute(
                "INSERT OR IGNORE INTO pb_cards (card_key, distance_key, distance_label, distance_m, "
                "time_s, prev_time_s, activity_id, activity_name, achieved_date, tier, milestone, "
                "pace_s_km, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (card["card_key"], card["distance_key"], card["distance_label"],
                 card["distance_m"], card["time_s"], card.get("prev_time_s"),
                 card.get("activity_id"), card.get("activity_name"), card.get("achieved_date"),
                 card.get("tier"), card.get("milestone"), card.get("pace_s_km"), now))
            return cur.lastrowid if cur.rowcount else None
        except Exception:
            return None
