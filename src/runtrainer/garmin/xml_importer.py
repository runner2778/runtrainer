"""TCX / GPX 文件解析 → RawActivity。

这两个格式是各家的公共出口：佳明 Connect、COROS、Suunto、Polar、Zepp、
华为运动健康、Strava 导出都能给 TCX，GPX 更是通用轨迹格式。用户换表后
不必为了「数据进得来」而等某家的 API 接入。

只解析本地文件，不联网、不猜缺项：读不到的字段留 None，由导入侧决定跳过。
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree as ET

from .adapter import RawActivity

_EARTH_R_M = 6371000.0

_SPORT_MAP = {
    "running": "running", "run": "running", "jogging": "running",
    "cycling": "cycling", "biking": "cycling", "bike": "cycling",
    "walking": "walking", "hiking": "hiking", "swimming": "swimming",
}


def _local(tag) -> str:
    """去掉 XML 命名空间后的本地标签名（各家前缀不一致，不能按全名匹配）。"""
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _children(el, name: str) -> list:
    return [c for c in list(el) if _local(c.tag) == name]


def _desc(el, name: str):
    for c in el:
        if _local(c.tag) == name:
            return c
    return None


def _num(el) -> float | None:
    if el is None or el.text is None:
        return None
    try:
        return float(el.text.strip())
    except (TypeError, ValueError):
        return None


def _nested_num(el, *path: str) -> float | None:
    """取嵌套值，如 <AverageHeartRateBpm><Value>150</Value>。"""
    cur = el
    for name in path:
        cur = _desc(cur, name) if cur is not None else None
    return _num(cur)


def _text(el) -> str | None:
    return el.text.strip() if el is not None and el.text else None


def _ts(text: str | None) -> int | None:
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)  # 多数导出省略时区，按 UTC 处理
    return int(dt.timestamp())


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * _EARTH_R_M * math.asin(min(1.0, math.sqrt(a)))


_TCX_SPLIT = {
    "active": "INTERVAL_ACTIVE", "resting": "INTERVAL_REST",
    "warmup": "INTERVAL_WARMUP", "cooldown": "INTERVAL_COOLDOWN",
}


def _tcx_split(text: str | None) -> str | None:
    """TCX 圈强度 → 与佳明 splitSummaries 同名的 split_type（结构识别用）。"""
    return _TCX_SPLIT.get(text.strip().lower()) if text else None


def _sport(raw: str | None) -> str:
    if not raw:
        return "running"
    return _SPORT_MAP.get(raw.strip().lower(), raw.strip().lower())


def _elevation_delta(points: list[dict]) -> tuple[float | None, float | None]:
    """累计爬升/下降；<0.5 m 的抖动不计（气压高度计的常态噪声）。"""
    gain = loss = 0.0
    prev = None
    for p in points:
        alt = p.get("altitude_m")
        if alt is None:
            continue
        if prev is not None:
            d = alt - prev
            if d > 0.5:
                gain += d
            elif d < -0.5:
                loss -= d
        prev = alt
    if prev is None:
        return None, None
    return round(gain, 1), round(loss, 1)


def _samples(points: list[dict], start_ts: int) -> list[dict]:
    """轨迹点 → 采样行；速度由相邻点位移/时间推得（TCX/GPX 一般不存速度）。"""
    out = []
    prev = None
    for p in points:
        ts = p.get("ts")
        if ts is None:
            continue
        speed = None
        if prev is not None:
            dt = ts - prev["ts"]
            if dt > 0 and p.get("dist_m") is not None and prev.get("dist_m") is not None:
                speed = max(0.0, (p["dist_m"] - prev["dist_m"]) / dt)
        out.append({
            "t_offset_s": ts - start_ts,
            "hr": p.get("hr"),
            "speed_mps": speed,
            "cadence": p.get("cadence"),
            "altitude_m": p.get("altitude_m"),
        })
        prev = p
    return out


def _mean(vals: list[float]) -> float | None:
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), 1) if vals else None


def _activity(name: str, sport: str, start_ts: int, points: list[dict],
              totals: dict, laps: list[dict]) -> RawActivity | None:
    if start_ts <= 0:
        return None
    duration = totals.get("duration_s")
    if not duration and points:
        ts_list = [p["ts"] for p in points if p.get("ts")]
        if len(ts_list) >= 2:
            duration = float(max(ts_list) - min(ts_list))
    distance = totals.get("distance_m")
    if not distance and points:
        dists = [p["dist_m"] for p in points if p.get("dist_m") is not None]
        distance = dists[-1] if dists else None
    avg_pace = (duration / (distance / 1000.0)) if duration and distance else None
    hrs = [p.get("hr") for p in points]
    cads = [p.get("cadence") for p in points]
    gain, loss = _elevation_delta(points)
    max_hr = totals.get("max_hr") or (max([h for h in hrs if h is not None], default=None))
    return RawActivity(
        external_id="",  # 由 import_service 按文件哈希生成
        name=name,
        sport=sport,
        start_ts=start_ts,
        tz_offset_min=_tz_offset(start_ts),
        duration_s=duration,
        distance_m=round(distance, 1) if distance else distance,
        avg_pace_s_km=avg_pace,
        avg_hr=totals.get("avg_hr") or _mean(hrs),
        max_hr=max_hr,
        avg_cadence=totals.get("avg_cadence") or _mean(cads),
        max_cadence=max([c for c in cads if c is not None], default=None),
        elevation_gain_m=totals.get("elevation_gain_m") or gain,
        elevation_loss_m=totals.get("elevation_loss_m") or loss,
        calories=int(totals["calories"]) if totals.get("calories") else None,
        laps=laps,
        samples=_samples(points, start_ts),
    )


def _tz_offset(ts: int) -> int:
    from ..utils import dates
    off = dates.local_tz().utcoffset(datetime.fromtimestamp(ts, timezone.utc))
    return int(off.total_seconds() // 60) if off else 0


# ---------------- TCX ----------------

def parse_tcx(path: Path | str) -> list[RawActivity]:
    """TCX 可含多个 Activity（一节多课/一次导出全部），逐条返回。"""
    root = ET.parse(str(path)).getroot()
    out: list[RawActivity] = []
    for act in root.iter():
        if _local(act.tag) != "Activity":
            continue
        points: list[dict] = []
        for tp in act.iter():
            if _local(tp.tag) != "Trackpoint":
                continue
            ts = _ts(_text(_desc(tp, "Time")))
            if ts is None:
                continue
            pos = _desc(tp, "Position")
            lat = _num(_desc(pos, "LatitudeDegrees")) if pos is not None else None
            lon = _num(_desc(pos, "LongitudeDegrees")) if pos is not None else None
            points.append({
                "ts": ts,
                "lat": lat, "lon": lon,
                "altitude_m": _num(_desc(tp, "AltitudeMeters")),
                "dist_m": _num(_desc(tp, "DistanceMeters")),
                "hr": _nested_num(tp, "HeartRateBpm", "Value"),
                "cadence": _num(_desc(tp, "Cadence")),
            })
        # 没有逐点距离时用轨迹坐标补（部分 App 只写位置）
        _fill_distance(points)

        laps: list[dict] = []
        totals: dict = {}
        lap_avgs: list[float] = []
        lap_cads: list[float] = []
        for lap in _children(act, "Lap"):
            dist = _num(_desc(lap, "DistanceMeters"))
            dur = _num(_desc(lap, "TotalTimeSeconds"))
            if dist or dur:
                laps.append({
                    "distance_m": dist,
                    "elapsed_s": dur,
                    "avg_hr": _nested_num(lap, "AverageHeartRateBpm", "Value"),
                    "pace_s_km": (dur / (dist / 1000.0)) if dur and dist else None,
                    "split_type": _tcx_split(_text(_desc(lap, "Intensity"))),
                })
            totals["distance_m"] = (totals.get("distance_m") or 0) + (dist or 0)
            totals["duration_s"] = (totals.get("duration_s") or 0) + (dur or 0)
            totals["calories"] = (totals.get("calories") or 0) + (_num(_desc(lap, "Calories")) or 0)
            lap_max = _nested_num(lap, "MaximumHeartRateBpm", "Value")
            if lap_max:
                totals["max_hr"] = max(totals.get("max_hr") or 0, lap_max)
            lap_avg = _nested_num(lap, "AverageHeartRateBpm", "Value")
            if lap_avg:
                lap_avgs.append(lap_avg)
            lap_cad = _num(_desc(lap, "Cadence"))
            if lap_cad:
                lap_cads.append(lap_cad)
        if lap_avgs:
            totals["avg_hr"] = _mean(lap_avgs)
        if lap_cads:
            totals["avg_cadence"] = _mean(lap_cads)
        if not totals.get("distance_m"):
            totals.pop("distance_m", None)
        if not totals.get("duration_s"):
            totals.pop("duration_s", None)

        start_ts = _ts(_text(_desc(act, "Id")))
        if start_ts is None and points:
            start_ts = min(p["ts"] for p in points)
        if start_ts is None:
            first_lap = _desc(act, "Lap")
            start_ts = _ts(first_lap.get("StartTime") if first_lap is not None else None)
        a = _activity(Path(path).stem, _sport(act.get("Sport")), start_ts or 0,
                      points, totals, laps)
        if a is not None:
            out.append(a)
    return out


# ---------------- GPX ----------------

def parse_gpx(path: Path | str) -> RawActivity | None:
    """GPX 只有一个轨迹；取第一条 trk（多段 trkseg 合并）。无轨迹返回 None。"""
    root = ET.parse(str(path)).getroot()
    trk = next((el for el in root.iter() if _local(el.tag) == "trk"), None)
    points: list[dict] = []
    if trk is not None:
        for pt in trk.iter():
            if _local(pt.tag) != "trkpt":
                continue
            ts = _ts((_desc(pt, "time").text if _desc(pt, "time") is not None else None))
            if ts is None:
                continue
            points.append({
                "ts": ts,
                "lat": _num_attr(pt, "lat"), "lon": _num_attr(pt, "lon"),
                "altitude_m": _num(_desc(pt, "ele")),
                "dist_m": None,
                "hr": None, "cadence": None,
            })
            # 心率/步频在各家的扩展命名空间里（gpxtpx:hr / gpxx:...），按本地名取
            for ext in pt.iter():
                nm = _local(ext.tag)
                if nm in ("hr", "heartrate"):
                    points[-1]["hr"] = _num(ext) or points[-1]["hr"]
                elif nm in ("cad", "cadence"):
                    points[-1]["cadence"] = _num(ext) or points[-1]["cadence"]
    if not points:
        return None
    _fill_distance(points)
    name = _text(_desc(trk, "name")) if trk is not None else None
    sport = _sport(_text(_desc(trk, "type")) if trk is not None else None)
    return _activity((name or Path(path).stem).strip(), sport, points[0]["ts"], points, {}, [])


def _num_attr(el, name: str) -> float | None:
    try:
        return float(el.get(name))
    except (TypeError, ValueError):
        return None


def _fill_distance(points: list[dict]) -> None:
    """为缺逐点距离的轨迹补累计里程（原位写入 dist_m）。"""
    if not points or all(p.get("dist_m") is not None for p in points):
        return
    total = 0.0
    prev = None
    for p in points:
        if p.get("lat") is not None and p.get("lon") is not None:
            if prev is not None:
                total += _haversine_m(prev["lat"], prev["lon"], p["lat"], p["lon"])
            prev = p
        p["dist_m"] = round(total, 1)
