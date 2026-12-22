"""「更多」业务：跑者日记 / 路线（GPX + 预置路线解锁）/ 装备 / 身份名片事件 / 配速换算。"""
from __future__ import annotations

import base64
import json
import logging
import math
import re
import uuid
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone

from .. import config
from ..db.repos import activity_repo, more_repo
from ..domain import pace_tools
from ..utils import dates as date_utils
from . import weather_service

log = logging.getLogger(__name__)

MAX_IMAGE_CHARS = 8 * 1024 * 1024  # data URL 字符上限（约 6MB 原图）


def _today_str() -> str:
    return date.today().isoformat()


def _activity_date(act: dict) -> str:
    try:
        d = date_utils.ts_to_date(act["start_ts"])
        return d.isoformat() if hasattr(d, "isoformat") else str(d)
    except Exception:  # noqa: BLE001
        return _today_str()


# ==================== 路线 ====================
BUILTIN_ROUTES = [
    ("track_3k", "操场晨跑", 3000, "校园操场 7 圈半，适合恢复跑与配速课热身。", "oval", "max_single_km", 3.0),
    ("campus_5k", "校园环线", 5000, "从宿舍楼绕教学楼一圈，起起伏伏的日常 5 公里。", "loop", "max_single_km", 5.0),
    ("river_10k", "江畔折返", 10000, "沿江跑 5 公里折返，风大注意配速。", "out_back", "max_single_km", 10.0),
    ("half_21k", "半马模拟线", 21100, "半程马拉松模拟路线，适合周末长距离。", "big_loop", "max_single_km", 21.0975),
    ("lake_30k", "湖畔长线", 30000, "湖畔 8 字长线，补给点少，出门带水。", "figure8", "max_single_km", 30.0),
    ("full_42k", "全马路线", 42200, "42.195 公里全马路线，赛前最后一次长距离。", "double_loop", "max_single_km", 42.195),
    ("month_100k", "百公里月", 100000, "单月累计跑量达到 100 公里解锁。", "spiral", "month_km", 100.0),
    ("total_1000k", "千公里之路", 1000000, "累计跑量达到 1000 公里解锁。", "long_road", "total_km", 1000.0),
]


def _shape_points(shape: str, n: int = 48) -> list[list[float]]:
    pts: list[list[float]] = []
    for i in range(n):
        t = 2 * math.pi * i / n
        if shape == "oval":
            x, y = 0.5 + 0.42 * math.cos(t), 0.5 + 0.28 * math.sin(t)
        elif shape == "loop":
            x = 0.5 + 0.36 * math.cos(t) + 0.06 * math.cos(3 * t)
            y = 0.5 + 0.34 * math.sin(t) + 0.05 * math.sin(2 * t)
        elif shape == "out_back":
            k = i / max(1, n - 1)
            x = 0.08 + 0.84 * (k if k <= 0.5 else 1 - k)
            y = 0.5 + 0.16 * math.sin(k * 4 * math.pi)
        elif shape == "big_loop":
            x = 0.5 + 0.42 * math.cos(t) + 0.05 * math.sin(5 * t)
            y = 0.5 + 0.4 * math.sin(t) + 0.04 * math.cos(4 * t)
        elif shape == "figure8":
            x = 0.5 + 0.36 * math.sin(2 * t)
            y = 0.5 + 0.36 * math.sin(t)
        elif shape == "double_loop":
            x = 0.5 + 0.38 * math.cos(t) + 0.12 * math.cos(2 * t)
            y = 0.5 + 0.32 * math.sin(t) + 0.12 * math.sin(2 * t)
        elif shape == "spiral":
            r = 0.04 + 0.38 * (i / max(1, n - 1))
            x, y = 0.5 + r * math.cos(4 * t), 0.5 + r * math.sin(4 * t)
        else:  # long_road
            x = 0.06 + 0.88 * (i / max(1, n - 1))
            y = 0.5 + 0.22 * math.sin(i / max(1, n - 1) * 6 * math.pi)
        pts.append([round(min(0.98, max(0.02, x)), 4), round(min(0.98, max(0.02, y)), 4)])
    return pts


def _seed_points(seed: int | str, n: int = 36) -> list[list[float]]:
    """没有 GPS 数据时为活动生成一条稳定的示意路线（按 id/名称做种子）。"""
    import zlib
    h = zlib.crc32(str(seed).encode("utf-8")) % 1000
    pts = []
    for i in range(n):
        t = 2 * math.pi * i / n
        r1 = 0.30 + 0.08 * math.sin(3 * t + h)
        r2 = 0.26 + 0.07 * math.cos(2 * t + h * 0.5)
        pts.append([round(0.5 + r1 * math.cos(t), 4), round(0.5 + r2 * math.sin(t), 4)])
    return pts


def _activity_stats_for_routes() -> dict:
    acts = activity_repo.list_activities("2000-01-01", limit=5000)
    total_km = 0.0
    max_single = 0.0
    month_km: dict[str, float] = {}
    for a in acts:
        km = float(a.get("distance_m") or 0) / 1000.0
        if km <= 0:
            continue
        total_km += km
        max_single = max(max_single, km)
        m = _activity_date(a)[:7]
        month_km[m] = month_km.get(m, 0.0) + km
    return {"total_km": total_km, "max_single_km": max_single,
            "max_month_km": max(month_km.values()) if month_km else 0.0}


def ensure_builtin_routes() -> None:
    """清理旧版虚构的内置路线：路线库只保留用户自己添加/GPX 导入的真实路线。"""
    try:
        more_repo.delete_builtin_routes()
    except Exception:  # noqa: BLE001
        pass


def list_routes() -> dict:
    ensure_builtin_routes()
    stats = _activity_stats_for_routes()
    routes = [r for r in more_repo.list_routes() if not r.get("builtin")]
    for r in routes:
        r["unlocked"] = True
    return {"routes": routes, "stats": stats, "newly_unlocked": []}



def parse_gpx(text: str) -> dict:
    """解析 GPX：抽 trkpt/rtept，返回归一化折线点 + 距离（米）。"""
    if not text or "<gpx" not in text.lower():
        raise ValueError("不是有效的 GPX 文件")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise ValueError(f"GPX 解析失败：{e}")
    coords: list[tuple[float, float]] = []
    for el in root.iter():
        tag = el.tag.split("}")[-1]
        if tag in ("trkpt", "rtept"):
            try:
                coords.append((float(el.attrib["lat"]), float(el.attrib["lon"])))
            except (KeyError, ValueError):
                continue
    if len(coords) < 2:
        raise ValueError("GPX 里没有足够的轨迹点")
    # 简化到最多 ~160 点，避免体积过大
    step = max(1, len(coords) // 160)
    coords = coords[::step] + ([coords[-1]] if coords[-1] != coords[::step][-1] else [])
    dist_m = 0.0
    for (lat1, lon1), (lat2, lon2) in zip(coords, coords[1:]):
        dist_m += _haversine_m(lat1, lon1, lat2, lon2)
    lats = [c[0] for c in coords]; lons = [c[1] for c in coords]
    min_lat, max_lat = min(lats), max(lats)
    min_lon, max_lon = min(lons), max(lons)
    span_lat = max(max_lat - min_lat, 1e-6); span_lon = max(max_lon - min_lon, 1e-6)
    span = max(span_lat, span_lon)
    pts = []
    for lat, lon in coords:
        x = 0.06 + 0.88 * ((lon - min_lon) / span + 0.5 * (span - span_lon) / span)
        y = 0.94 - 0.88 * ((lat - min_lat) / span + 0.5 * (span - span_lat) / span)
        pts.append([round(x, 4), round(y, 4)])
    return {"points": pts, "distance_m": round(dist_m, 1), "n_points": len(coords), "kind": "gpx"}


def _haversine_m(lat1, lon1, lat2, lon2) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1); dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def save_route(payload: dict) -> dict:
    """新增用户自己的路线：上传 GPX 轨迹，或只写文字路书（无轨迹不伪造地图）。"""
    name = (payload.get("name") or "").strip()
    if not name:
        raise ValueError("请填写路线名称")
    points = payload.get("points")
    distance_m = payload.get("distance_m")
    if payload.get("gpx_text"):
        g = parse_gpx(payload["gpx_text"])
        points = g["points"]
        if not distance_m:
            distance_m = g["distance_m"]
    elif not points:
        points = []
        if payload.get("activity_id"):
            # 现有活动采样未保存 GPS 经纬度——不生成虚假轨迹；只提示用户上传 GPX
            raise ValueError("现有跑步记录没有保存 GPS 轨迹，无法生成真实路线；请上传 GPX 轨迹文件，或只填写路线名称/距离作为文字路书")
    if distance_m is None or distance_m == "":
        raise ValueError("请填写路线距离（km）")
    dist = float(distance_m)
    if dist < 100:  # 传的是 km
        dist *= 1000.0
    if dist <= 0:
        raise ValueError("路线距离需大于 0")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rid = more_repo.insert_route({
        "key": None, "name": name, "distance_m": round(dist, 1),
        "description": (payload.get("description") or "").strip() or None,
        "points": points, "builtin": False, "unlocked_at": now,
        "source_activity_id": None})
    return {"id": rid, "name": name, "distance_m": round(dist, 1), "unlocked": True,
            "has_gpx": bool(points)}



def delete_route(route_id: int) -> dict:
    return {"deleted": more_repo.delete_route(int(route_id))}


def activity_route(activity_id: int) -> dict:
    """某次活动的路线：当前活动采样没有 GPS，如实返回空轨迹，不再生成虚假路线。"""
    a = activity_repo.get_activity(int(activity_id))
    if not a:
        raise ValueError("活动不存在")
    return {"activity_id": a["id"], "name": a.get("name") or "跑步路线",
            "distance_m": a.get("distance_m") or 0, "points": [],
            "is_simulated": False, "note": "该活动未保存 GPS 轨迹，可上传 GPX 路线文件"}



# ==================== 跑者日记 ====================
def _merge_activity_weather(payload: dict) -> dict | None:
    aid = payload.get("activity_id")
    if not aid:
        return None
    a = activity_repo.get_activity(int(aid))
    if not a:
        return None
    w = weather_service.for_activity(a)
    return w


def save_diary(payload: dict) -> dict:
    content = (payload.get("content") or "").strip()
    title = (payload.get("title") or "").strip()
    if not content and not title and not payload.get("activity_id"):
        raise ValueError("日记至少填写标题或内容")
    bg = payload.get("bg_image") or None
    if bg and len(bg) > MAX_IMAGE_CHARS:
        raise ValueError("背景图片过大（请压缩到 6MB 以内）")
    if bg and not str(bg).startswith(("data:image", "http")):
        # 允许只保存颜色/空；非法路径忽略
        bg = None
    aid = payload.get("activity_id")
    aid = int(aid) if aid not in (None, "") else None
    act = activity_repo.get_activity(aid) if aid else None
    entry_date = payload.get("entry_date") or (_activity_date(act) if act else _today_str())
    route_id = payload.get("route_id")
    route_id = int(route_id) if route_id not in (None, "") else None
    rating = payload.get("rating")
    try:
        rating = max(1, min(5, int(rating))) if rating not in (None, "") else None
    except (TypeError, ValueError):
        rating = None
    tags = payload.get("tags")
    if isinstance(tags, str):
        tags = [t.strip() for t in re.split(r"[,，\s]+", tags) if t.strip()]
    weather = _merge_activity_weather(payload)
    saved = more_repo.save_diary({
        "id": payload.get("id"), "activity_id": aid, "entry_date": entry_date,
        "title": title or (act.get("name") if act else None) or "训练日记",
        "content": content, "bg_image": bg, "route_id": route_id,
        "rating": rating, "tags": tags or [], "weather_json": weather})
    # 日记关联跑鞋：有 gear_id 时同时写入装备使用记录
    if aid and payload.get("gear_id") not in (None, ""):
        assign_gear(aid, int(payload["gear_id"]), payload.get("gear_feel"), payload.get("gear_note"))
    return {"id": saved}


def list_diaries() -> dict:
    rows = more_repo.list_diaries()
    for d in rows:
        if d.get("activity_start_ts"):
            d["activity_date"] = _activity_date({"start_ts": d["activity_start_ts"]})
    return {"diaries": rows}


def delete_diary(diary_id: int) -> dict:
    return {"deleted": more_repo.delete_diary(int(diary_id))}


def save_share_image(data_url: str, filename: str | None = None) -> dict:
    """保存分享卡片 PNG（data URL）到数据目录 shares/，返回路径。"""
    if not data_url or not str(data_url).startswith("data:image/"):
        raise ValueError("分享图片数据无效")
    if len(data_url) > MAX_IMAGE_CHARS:
        raise ValueError("图片过大")
    m = re.match(r"data:image/(png|jpe?g|webp);base64,(.+)", data_url, re.S)
    if not m:
        raise ValueError("仅支持 PNG/JPG/WEBP")
    ext = "jpg" if m.group(1) in ("jpeg", "jpg") else m.group(1)
    raw = base64.b64decode(m.group(2))
    folder = config.DATA_DIR / "shares"
    folder.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w\-.一-鿿]", "_", filename or f"diary_{uuid.uuid4().hex[:8]}")
    if not safe.lower().endswith("." + ext):
        safe += "." + ext
    path = folder / safe
    path.write_bytes(raw)
    record_event("share_diary")
    return {"path": str(path)}


# ==================== 装备 ====================
def save_gear(payload: dict) -> dict:
    name = (payload.get("name") or "").strip()
    if not name:
        raise ValueError("请填写跑鞋名称")
    img = payload.get("image") or None
    if img and len(img) > MAX_IMAGE_CHARS:
        raise ValueError("图片过大（请压缩到 6MB 以内）")
    if img and not str(img).startswith(("data:image", "http")):
        img = None
    try:
        initial = float(payload.get("initial_km") or 0)
    except (TypeError, ValueError):
        initial = 0.0
    price = payload.get("price")
    try:
        price = float(price) if price not in (None, "") else None
    except (TypeError, ValueError):
        price = None
    gid = more_repo.save_gear({
        "id": payload.get("id"), "name": name, "brand": (payload.get("brand") or "").strip() or None,
        "model": (payload.get("model") or "").strip() or None,
        "kind": payload.get("kind") or "daily", "color": payload.get("color") or None,
        "image": img, "purchase_date": payload.get("purchase_date") or None,
        "price": price, "initial_km": initial,
        "retired": 1 if payload.get("retired") else 0,
        "notes": (payload.get("notes") or "").strip() or None})
    return {"id": gid}


def list_gear() -> dict:
    items = more_repo.list_gear()
    for g in items:
        g["total_km"] = round(float(g.get("initial_km") or 0) + float(g.get("used_km") or 0), 1)
        g["retired"] = bool(g.get("retired"))
    return {"gear": items}


def gear_detail(gear_id: int) -> dict:
    g = more_repo.get_gear(int(gear_id))
    if not g:
        raise ValueError("装备不存在")
    for row in more_repo.list_gear():
        if row["id"] == g["id"]:
            g = row
            break
    g["total_km"] = round(float(g.get("initial_km") or 0) + float(g.get("used_km") or 0), 1)
    g["feel_logs"] = more_repo.gear_feel_logs(int(gear_id))
    return g


def delete_gear(gear_id: int) -> dict:
    return {"deleted": more_repo.delete_gear(int(gear_id))}


def assign_gear(activity_id: int, gear_id: int | None, feel=None, note: str | None = None) -> dict:
    if gear_id is not None:
        if not activity_repo.get_activity(int(activity_id)):
            raise ValueError("跑步记录不存在")
        if not more_repo.get_gear(int(gear_id)):
            raise ValueError("装备不存在")
    try:
        feel = int(feel) if feel not in (None, "") else None
        if feel is not None:
            feel = max(1, min(5, feel))
    except (TypeError, ValueError):
        feel = None
    more_repo.set_gear_usage(int(activity_id), int(gear_id) if gear_id is not None else None,
                             feel, (note or "").strip() or None)
    return {"saved": True}


def list_gear_activities(limit: int = 60) -> dict:
    rows = more_repo.list_gear_usage_activities(int(limit))
    for r in rows:
        r["date"] = _activity_date(r)
    return {"activities": rows}


# ==================== 跑者身份 / 事件 ====================
DEFAULT_IDENTITY = {
    "avatar_image": None,
    "avatar_crop": {"x": 0.5, "y": 0.5, "zoom": 1.0},
    "nickname": "",
    "motto": "每一步都算数",
    "club": "跑算组",
    "pixel": {
        "gender": "male", "skin": "#f2c9a0", "body": "normal",
        "hair_style": "short", "hair_color": "#1f2937",
        "hair_highlight": "none", "hair_highlight_color": "#fde047",
        "expression": "smile",
        "top_type": "singlet", "top_color": "#e03131", "bib": True,
        "bottom_type": "shorts", "bottom_color": "#1f2937",
        "socks": "white",
        "shoes_type": "carbon", "shoes_color": "#22d3ee", "shoes_accent": "#f8fafc",
        "watch": "garmin", "watch_color": "#0ea5e9",
        "headlamp_color": "#facc15",
        "shoes_pattern": [],
        "headwear": "none", "headwear_color": "#111827",
        "glasses_type": "none", "earphones": "none", "beard": "none",
        "neckwear": "none", "neckwear_color": "#e03131",
        "armband": False, "hydration_vest": False, "running_belt": False,
        "gloves": False, "knee_band": False,
        "arm_sleeves": "none", "reflective_vest": False, "headlamp": False,
        "sash": False, "sash_color": "#facc15", "cape": False, "cape_color": "#111827",
        "tattoo": False, "freckles": False,
        "style_pack": "none", "outfit_pref": "none",
        "cap": False, "glasses": False, "kenya_bracelet": False, "socks_toggle": True,
    },
}


def _merge_dict(base: dict, patch: dict) -> dict:
    out = dict(base)
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge_dict(out[k], v)
        else:
            out[k] = v
    return out


def get_identity() -> dict:
    cur = more_repo.get_event("identity")
    ident = _merge_dict(DEFAULT_IDENTITY, cur if isinstance(cur, dict) else {})
    px = ident.get("pixel") or {}
    if px.get("watch") not in ("garmin", "none"):
        px["watch"] = "garmin"
    if not px.get("watch_color"):
        px["watch_color"] = "#0ea5e9"
    if px.get("hair_highlight") not in ("none", "all", "left", "right"):
        px["hair_highlight"] = "none"
    if not px.get("hair_highlight_color"):
        px["hair_highlight_color"] = "#fde047"
    if not px.get("headlamp_color"):
        px["headlamp_color"] = "#facc15"
    if not isinstance(px.get("shoes_pattern"), list):
        px["shoes_pattern"] = []
    ident["pixel"] = px
    ident["events"] = {k.replace("event:", ""): v for k, v in more_repo.list_events("event:").items()}
    return ident


def save_identity(payload: dict) -> dict:
    cur = more_repo.get_event("identity")
    base = _merge_dict(DEFAULT_IDENTITY, cur if isinstance(cur, dict) else {})
    patch = dict(payload or {})
    if "avatar_image" in patch and patch["avatar_image"]:
        if len(patch["avatar_image"]) > MAX_IMAGE_CHARS:
            raise ValueError("头像图片过大（请压缩到 6MB 以内）")
        if not str(patch["avatar_image"]).startswith("data:image"):
            patch["avatar_image"] = None
        else:
            record_event("custom_avatar")
    ident = _merge_dict(base, patch)
    px = ident.get("pixel") or {}
    for key in ("skin", "top_color", "bottom_color", "shoes_color", "shoes_accent", "hair_color", "hair_highlight_color", "headwear_color", "neckwear_color", "watch_color", "headlamp_color", "sash_color", "cape_color"):
        if key in px and not re.fullmatch(r"#[0-9a-fA-F]{6}", str(px.get(key) or "")):
            px[key] = DEFAULT_IDENTITY["pixel"][key]
    if px.get("kenya_bracelet"):
        record_event("kenya_bracelet")
    if (px.get("style_pack") and px.get("style_pack") != "none") or (px.get("outfit_pref") and px.get("outfit_pref") != "none"):
        record_event("style_pack")
    if px.get("top_type") == "shirtless" and px.get("gender") == "male":
        record_event("shirtless")
    more_repo.set_event("identity", ident)
    return {"saved": True, "identity": get_identity()}


OUTFIT_SLOTS_KEY = "identity:outfit_slots"
OUTFIT_SLOT_COUNT = 3


def _normalize_slots(raw) -> list[dict]:
    arr = raw if isinstance(raw, list) else []
    out = []
    for i in range(OUTFIT_SLOT_COUNT):
        item = arr[i] if i < len(arr) and isinstance(arr[i], dict) else {}
        px = item.get("pixel") if isinstance(item.get("pixel"), dict) else None
        out.append({
            "slot": i + 1,
            "name": str(item.get("name") or f"方案 {i + 1}"),
            "pixel": px,
            "saved_at": item.get("saved_at") if px else None,
        })
    return out


def get_outfit_slots() -> list[dict]:
    """3 个固定装扮方案槽位（存 more_events，与当前身份分开，不影响当前装扮）。"""
    return _normalize_slots(more_repo.get_event(OUTFIT_SLOTS_KEY))


def save_outfit_slot(slot: int, name: str | None, pixel: dict) -> list[dict]:
    try:
        slot = int(slot)
    except (TypeError, ValueError):
        raise ValueError("槽位编号必须是 1–3")
    if slot < 1 or slot > OUTFIT_SLOT_COUNT:
        raise ValueError("槽位编号必须是 1–3")
    if not isinstance(pixel, dict) or not pixel:
        raise ValueError("当前装扮数据为空，无法保存")
    slots = get_outfit_slots()
    px = dict(DEFAULT_IDENTITY["pixel"])
    px.update(pixel)
    for key in ("skin", "top_color", "bottom_color", "shoes_color", "shoes_accent", "hair_color",
                "hair_highlight_color", "headwear_color", "neckwear_color", "watch_color",
                "headlamp_color", "sash_color", "cape_color"):
        if key in px and not re.fullmatch(r"#[0-9a-fA-F]{6}", str(px.get(key) or "")):
            px[key] = DEFAULT_IDENTITY["pixel"][key]
    if px.get("watch") not in ("garmin", "none"):
        px["watch"] = "garmin"
    if px.get("hair_highlight") not in ("none", "all", "left", "right"):
        px["hair_highlight"] = "none"
    if not isinstance(px.get("shoes_pattern"), list):
        px["shoes_pattern"] = []
    slots[slot - 1] = {
        "slot": slot,
        "name": (str(name or "").strip() or f"方案 {slot}")[:30],
        "pixel": px,
        "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    more_repo.set_event(OUTFIT_SLOTS_KEY, slots)
    return slots


def clear_outfit_slot(slot: int) -> list[dict]:
    try:
        slot = int(slot)
    except (TypeError, ValueError):
        raise ValueError("槽位编号必须是 1–3")
    if slot < 1 or slot > OUTFIT_SLOT_COUNT:
        raise ValueError("槽位编号必须是 1–3")
    slots = get_outfit_slots()
    slots[slot - 1] = {"slot": slot, "name": f"方案 {slot}", "pixel": None, "saved_at": None}
    more_repo.set_event(OUTFIT_SLOTS_KEY, slots)
    return slots


def record_event(name: str) -> dict:
    key = "event:" + re.sub(r"[^\w\-]", "_", str(name or "").strip())
    if key == "event:":
        raise ValueError("事件名不能为空")
    more_repo.set_event(key, True)
    return {"recorded": key}


def get_events() -> dict:
    return {k.replace("event:", ""): v for k, v in more_repo.list_events("event:").items()}


# ==================== 配速换算 ====================
def pace_convert(payload: dict) -> dict:
    out = pace_tools.convert(payload or {})
    record_event("pace_converter")
    return out


def pace_presets() -> dict:
    return {"treadmill_ref": [{"speed_kmh": s, **pace_tools.treadmill_speed_to_pace(s)}
                              for s in (8, 9, 10, 11, 12, 13, 14, 15, 16)]}


def recent_activities(limit: int = 300) -> list[dict]:
    """最近活动下拉选项（日记/装备/路线用）。"""
    acts = activity_repo.list_activities("2000-01-01", limit=int(limit))
    out = []
    for a in acts:
        out.append({
            "id": a.get("id"), "name": a.get("name") or "跑步",
            "date": _activity_date(a), "start_ts": a.get("start_ts"),
            "distance_m": a.get("distance_m"), "duration_s": a.get("duration_s"),
            "avg_pace_s_km": a.get("avg_pace_s_km"), "avg_hr": a.get("avg_hr"),
            "feel": a.get("feel"), "rpe": a.get("rpe"),
        })
    return out


def more_overview() -> dict:
    """「更多」首页概览（天气 / 身份 / 数量）。"""
    identity = get_identity()
    routes = list_routes()["routes"]
    try:
        from . import runner_mood
        runner_state = runner_mood.get_state()
    except Exception:  # noqa: BLE001
        runner_state = None
    return {
        "runner": runner_state,
        "weather": weather_service.get_current(False),
        "weather_location": weather_service.get_location(),
        "weather_days": len(more_repo.list_weather()),
        "identity": identity,
        "identity_events": get_events(),
        "diary_count": len(more_repo.list_diaries()),
        "gear_count": len(more_repo.list_gear()),
        "routes_unlocked": sum(1 for r in routes if r.get("unlocked")),
        "routes_total": len(routes),
        "pb_card_count": len(more_repo.list_pb_cards()),
        "achievements_unlocked": len(more_repo.list_achievements()),
        "pace_presets": pace_presets(),
    }
