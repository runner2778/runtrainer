"""天气读取：Open-Meteo 免费接口（无需 Key），缓存到本地 daily_weather。

- 当前天气 / 未来当天：forecast API（含当前实况 + 近 7 天 + 今天）
- 历史活动日期：archive API 按日期范围一次拉齐
- 无网络时静默降级（返回缓存或 ok=False），不影响核心功能
- AI 教练通过 coach_brief() 读取缓存中的今日天气与近期天气；聊天问到天气时尝试刷新
"""
from __future__ import annotations

import json
import logging
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

from ..db.repos import activity_repo, more_repo

log = logging.getLogger(__name__)

DEFAULT_LOCATION = {"city": "杭州", "lat": 30.2741, "lon": 120.1551}
HTTP_TIMEOUT_S = 10
CURRENT_TTL_S = 900

WMO_CODES = {
    0: "晴", 1: "大部晴朗", 2: "多云", 3: "阴",
    45: "雾", 48: "雾凇",
    51: "小毛毛雨", 53: "毛毛雨", 55: "大毛毛雨", 56: "冻毛毛雨", 57: "冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨", 66: "冻雨", 67: "冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "雪粒",
    80: "阵雨", 81: "强阵雨", 82: "暴雨", 85: "阵雪", 86: "强阵雪",
    95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "强雷阵雨伴冰雹",
}
RAIN_CODES = {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
SNOW_CODES = {71, 73, 75, 77, 85, 86}
WEATHER_WORDS = ("天气", "气温", "温度", "下雨", "雨天", "下雪", "雪", "风", "热", "冷", "晒", "雨")


def describe_code(code) -> str:
    try:
        c = int(code)
    except (TypeError, ValueError):
        return "未知"
    return WMO_CODES.get(c, f"天气代码 {c}")


def get_location() -> dict:
    loc = more_repo.get_event("weather:location")
    if not isinstance(loc, dict):
        loc = dict(DEFAULT_LOCATION)
    else:
        loc = {**DEFAULT_LOCATION, **loc}
    return loc


def geocode_city(city: str, timeout: int = HTTP_TIMEOUT_S) -> dict | None:
    """城市名 → 经纬度（Open-Meteo Geocoding，中文优先；失败返回 None）。"""
    q = urllib.parse.urlencode({"name": city, "count": 1, "language": "zh", "format": "json"})
    data = _get_json(f"https://geocoding-api.open-meteo.com/v1/search?{q}", timeout=timeout)
    results = (data or {}).get("results") or []
    if not results:
        return None
    r = results[0]
    return {"city": r.get("name") or city, "lat": r.get("latitude"), "lon": r.get("longitude"),
            "country": r.get("country")}


def set_location(city: str, lat=None, lon=None) -> dict:
    cur = get_location()
    loc = {"city": (city or cur.get("city") or "杭州").strip(),
           "lat": float(lat) if lat not in (None, "") else cur["lat"],
           "lon": float(lon) if lon not in (None, "") else cur["lon"]}
    more_repo.set_event("weather:location", loc)
    return loc


def _get_json(url: str, timeout: int = HTTP_TIMEOUT_S, retries: int = 2) -> dict:
    """带一次重试的 GET JSON（网络偶发 TLS 握手超时）。"""
    last = None
    for i in range(max(1, retries)):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "SuperTrainer/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            last = e
            if i + 1 < retries:
                time.sleep(0.6)
    raise last


def _daily_to_rows(d: dict, source: str) -> list[dict]:
    daily = (d or {}).get("daily") or {}
    times = daily.get("time") or []
    rows = []
    for i, ds in enumerate(times):
        def _at(key):
            vals = daily.get(key) or []
            return vals[i] if i < len(vals) else None
        code = _at("weather_code")
        rows.append({
            "date": ds,
            "tmax": _at("temperature_2m_max"),
            "tmin": _at("temperature_2m_min"),
            "tmean": _at("temperature_2m_mean"),
            "precip": _at("precipitation_sum"),
            "rain": _at("rain_sum"),
            "snow": _at("snowfall_sum"),
            "wind": _at("wind_speed_10m_max"),
            "code": code,
            "descr": describe_code(code) if code is not None else None,
            "sunrise": _at("sunrise"),
            "sunset": _at("sunset"),
            "source": source,
        })
    return rows


def _archive_url(loc: dict, start: str, end: str) -> str:
    q = urllib.parse.urlencode({
        "latitude": loc["lat"], "longitude": loc["lon"],
        "start_date": start, "end_date": end,
        "daily": "temperature_2m_max,temperature_2m_min,temperature_2m_mean,"
                 "precipitation_sum,rain_sum,snowfall_sum,wind_speed_10m_max,weather_code",
        "timezone": "auto",
    })
    return f"https://archive-api.open-meteo.com/v1/archive?{q}"


def _forecast_range_url(loc: dict, start: str, end: str) -> str:
    q = urllib.parse.urlencode({
        "latitude": loc["lat"], "longitude": loc["lon"],
        "start_date": start, "end_date": end,
        "daily": "temperature_2m_max,temperature_2m_min,weather_code,precipitation_sum,"
                 "rain_sum,snowfall_sum,wind_speed_10m_max,sunrise,sunset",
        "timezone": "auto",
    })
    return f"https://api.open-meteo.com/v1/forecast?{q}"


def _forecast_url(loc: dict) -> str:
    q = urllib.parse.urlencode({
        "latitude": loc["lat"], "longitude": loc["lon"],
        "current": "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,"
                   "weather_code,wind_speed_10m",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,rain_sum,snowfall_sum,"
                 "wind_speed_10m_max,weather_code,sunrise,sunset",
        "timezone": "auto", "past_days": 7, "forecast_days": 1,
    })
    return f"https://api.open-meteo.com/v1/forecast?{q}"


def _parse_forecast_current(data: dict, loc: dict) -> dict | None:
    cur = (data or {}).get("current") or {}
    if not cur:
        return None
    code = cur.get("weather_code")
    t = cur.get("temperature_2m")
    return {
        "ok": True, "city": loc.get("city"), "date": date.today().isoformat(),
        "temp": t, "feels_like": cur.get("apparent_temperature"),
        "humidity": cur.get("relative_humidity_2m"),
        "wind": cur.get("wind_speed_10m"), "precip": cur.get("precipitation"),
        "code": code, "descr": describe_code(code),
        "updated_ts": int(time.time()),
    }


def sync_range(start: str, end: str) -> dict:
    """同步 [start, end] 的逐日天气到 daily_weather 缓存（archive + forecast 两段）。"""
    loc = get_location()
    today = date.today()
    try:
        s_d = date.fromisoformat(start)
        e_d = date.fromisoformat(end)
    except (TypeError, ValueError):
        return {"ok": False, "error": "日期格式应为 YYYY-MM-DD", "fetched": 0}
    if s_d > e_d:
        return {"ok": False, "error": "开始日期晚于结束日期", "fetched": 0}
    rows, errors = [], []
    recent_start = today - timedelta(days=6)
    old_end = min(e_d, recent_start - timedelta(days=1))
    if s_d <= old_end:
        try:
            data = _get_json(_archive_url(loc, s_d.isoformat(), old_end.isoformat()))
            rows.extend(_daily_to_rows(data, "archive"))
        except Exception as e:  # noqa: BLE001
            log.warning("天气历史接口失败，尝试预报范围接口兜底：%s", e)
            try:
                data = _get_json(_forecast_range_url(loc, s_d.isoformat(), old_end.isoformat()))
                rows.extend(_daily_to_rows(data, "forecast_range"))
            except Exception as e2:  # noqa: BLE001
                log.warning("天气预报范围接口也失败：%s", e2)
                errors.append(f"{e}; {e2}")
    if e_d >= recent_start:
        try:
            data = _get_json(_forecast_url(loc))
            rows.extend(_daily_to_rows(data, "forecast"))
        except Exception as e:  # noqa: BLE001
            log.warning("天气预报接口失败：%s", e)
            errors.append(str(e))
    # 只保留请求范围内
    keep = [r for r in rows if start <= r["date"] <= end]
    fetched = more_repo.upsert_weather_rows(keep)
    return {"ok": fetched > 0, "fetched": fetched, "error": "; ".join(errors) if errors and not keep else None,
            "location": loc}


def refresh_current(force: bool = True) -> dict:
    loc = get_location()
    try:
        data = _get_json(_forecast_url(loc))
    except Exception as e:  # noqa: BLE001
        log.warning("当前天气读取失败：%s", e)
        return {"ok": False, "error": str(e)}
    rows = _daily_to_rows(data, "forecast")
    more_repo.upsert_weather_rows(rows)
    cur = _parse_forecast_current(data, loc)
    if cur:
        more_repo.set_event("weather:current", cur)
    return {"ok": bool(cur), "current": cur, "fetched": len(rows)}


def get_current(force: bool = False) -> dict | None:
    if force:
        r = refresh_current(True)
        if r.get("ok"):
            return r["current"]
    cached = more_repo.get_event("weather:current")
    if isinstance(cached, dict) and cached.get("updated_ts") and time.time() - cached["updated_ts"] < CURRENT_TTL_S:
        return cached
    # 用今日 daily_weather 兜底（不联网）
    row = more_repo.get_weather(date.today().isoformat())
    if row:
        loc = get_location()
        return {"ok": True, "city": loc.get("city"), "date": row["date"],
                "temp": row.get("tmean") if row.get("tmean") is not None else row.get("tmax"),
                "tmax": row.get("tmax"), "tmin": row.get("tmin"),
                "wind": row.get("wind"), "precip": row.get("precip"),
                "code": row.get("code"), "descr": row.get("descr"),
                "updated_ts": int(time.time())}
    return cached if isinstance(cached, dict) else None


def for_activity(activity: dict) -> dict | None:
    """给活动附加当日天气与标签（从本地缓存读取，不联网）。"""
    from ..utils import dates
    try:
        d = dates.ts_to_date(activity["start_ts"])
    except Exception:  # noqa: BLE001
        return None
    ds = d.isoformat() if hasattr(d, "isoformat") else str(d)
    row = more_repo.get_weather(ds)
    if not row:
        return None
    tz_min = int(activity.get("tz_offset_min") or 0)
    dt = datetime.fromtimestamp(int(activity["start_ts"]) + tz_min * 60, tz=timezone.utc)
    hour, minute = dt.hour, dt.minute
    tags = weather_tags(row, hour, minute, hour + minute / 60.0)
    return {**row, "tags": tags, "hour": hour, "minute": minute}


def weather_tags(row: dict, hour: int | None = None, minute: int = 0, hour_f: float | None = None) -> list[str]:
    tags: list[str] = []
    try:
        code = int(row.get("code")) if row.get("code") is not None else None
    except (TypeError, ValueError):
        code = None
    precip = float(row.get("precip") or 0)
    rain = float(row.get("rain") or 0)
    snow = float(row.get("snow") or 0)
    tmax = row.get("tmax")
    tmin = row.get("tmin")
    wind = row.get("wind")
    if rain >= 0.5 or precip >= 0.5 or (code in RAIN_CODES):
        tags.append("rain")
    if snow >= 0.5 or (code in SNOW_CODES):
        tags.append("snow")
    if tmax is not None and tmax >= 30:
        tags.append("hot")
    if tmin is not None and tmin <= 0:
        tags.append("cold")
    if wind is not None and wind >= 30:
        tags.append("wind")
    if code in (45, 48):
        tags.append("fog")
    if code in (0, 1):
        tags.append("clear")
    if code in (2, 3):
        tags.append("cloudy")
    if hour is not None:
        h = hour_f if hour_f is not None else hour + minute / 60.0
        if _near_time(row.get("sunrise"), h, 1.0):
            tags.append("sunrise")
        if _near_time(row.get("sunset"), h, 1.0):
            tags.append("sunset")
    return tags


def _near_time(iso: str | None, hour_f: float, window_h: float) -> bool:
    if not iso:
        return False
    try:
        t = iso.split("T")[-1] if "T" in iso else iso
        hh, mm = t[:5].split(":")
        target = int(hh) + int(mm) / 60.0
    except Exception:  # noqa: BLE001
        return False
    diff = abs(hour_f - target)
    diff = min(diff, 24 - diff)
    return diff <= window_h


def refresh_for_activities(force: bool = False) -> dict:
    """按活动日期同步天气：只补缓存缺失日期；已齐时只刷新当前天气（快）。
    用于成就与教练缓存。"""
    acts = activity_repo.list_activities("2000-01-01", limit=5000)
    dates_set = set()
    for a in acts:
        try:
            from ..utils import dates as _d
            dates_set.add(_d.ts_to_date(a["start_ts"]).isoformat())
        except Exception:  # noqa: BLE001
            continue
    today_s = date.today().isoformat()
    dates_set.add(today_s)
    cached_bounds = more_repo.weather_date_bounds()
    cached_dates = {r["date"] for r in more_repo.list_weather()}
    missing = sorted(dates_set - cached_dates)
    fetched = 0
    errors = []
    if force or missing:
        # 缺哪天补哪段（历史一次范围，近 7 天一次预报）
        s_start, s_end = (missing[0], missing[-1]) if missing else (min(dates_set), max(dates_set))
        r = sync_range(s_start, s_end)
        fetched = r.get("fetched", 0)
        if r.get("error"):
            errors.append(r["error"])
    if force or missing:
        cur = refresh_current(True)
        cur_data = cur.get("current")
        ok = bool(fetched or cur.get("ok"))
    else:
        # 已全部缓存：不再联网（网络抖动时最多可卡 20 秒），直接返回缓存
        cur_data = get_current(False)
        ok = cur_data is not None
    return {"ok": ok, "fetched": fetched, "cached_dates": len(cached_dates) + fetched,
            "cached": not missing and not force,
            "current": cur_data,
            "error": "; ".join(errors) if errors and not fetched else None}


def coach_brief() -> dict:
    """AI 教练可读的天气快报（只读缓存，不阻塞）。"""
    loc = get_location()
    cur = get_current(False)
    today = date.today()
    recent = []
    for i in range(3, -1, -1):
        ds = (today - timedelta(days=i)).isoformat()
        row = more_repo.get_weather(ds)
        if row:
            recent.append({"date": ds, "tmax": row.get("tmax"), "tmin": row.get("tmin"),
                           "descr": row.get("descr"), "precip": row.get("precip"),
                           "wind": row.get("wind"), "code": row.get("code")})
    if not cur and not recent:
        return {"available": False, "city": loc.get("city")}
    return {"available": True, "city": loc.get("city"), "current": cur, "recent": recent}


def maybe_refresh_for_chat(message: str) -> None:
    """聊天提到天气时尝试刷新当前天气（失败静默；短超时）。"""
    low = (message or "").lower()
    if any(w in low for w in WEATHER_WORDS):
        try:
            refresh_current(True)
        except Exception:  # noqa: BLE001
            pass
