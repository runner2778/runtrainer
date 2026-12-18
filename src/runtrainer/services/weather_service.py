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
# 常用城市内置坐标（避免地理编码网络抖动导致地点错误/失败；也支持自由经纬度）
CITY_PRESETS = {
    "北京": (39.9042, 116.4074), "上海": (31.2304, 121.4737), "广州": (23.1291, 113.2644),
    "深圳": (22.5431, 114.0579), "杭州": (30.2741, 120.1551), "南京": (32.0603, 118.7969),
    "苏州": (31.2989, 120.5853), "成都": (30.5728, 104.0668), "重庆": (29.5630, 106.5516),
    "武汉": (30.5928, 114.3055), "西安": (34.3416, 108.9398), "天津": (39.3434, 117.3616),
    "长沙": (28.2282, 112.9388), "郑州": (34.7466, 113.6253), "济南": (36.6512, 117.1201),
    "青岛": (36.0671, 120.3826), "厦门": (24.4798, 118.0894), "福州": (26.0745, 119.2965),
    "合肥": (31.8206, 117.2272), "昆明": (24.8801, 102.8329), "沈阳": (41.8057, 123.4315),
    "大连": (38.9140, 121.6147), "哈尔滨": (45.8038, 126.5349), "长春": (43.8171, 125.3235),
    "石家庄": (38.0428, 114.5149), "太原": (37.8706, 112.5489), "南昌": (28.6820, 115.8579),
    "南宁": (22.8170, 108.3665), "贵阳": (26.6470, 106.6302), "兰州": (36.0611, 103.8343),
    "乌鲁木齐": (43.8256, 87.6168), "呼和浩特": (40.8424, 111.7490), "海口": (20.0440, 110.1999),
    "宁波": (29.8683, 121.5440), "无锡": (31.4912, 120.3119), "佛山": (23.0215, 113.1214),
    "东莞": (23.0207, 113.7518), "珠海": (22.2710, 113.5767), "香港": (22.3193, 114.1694),
    "澳门": (22.1987, 113.5439), "台北": (25.0330, 121.5654), "东京": (35.6762, 139.6503),
    "伦敦": (51.5074, -0.1278), "纽约": (40.7128, -74.0060), "波士顿": (42.3601, -71.0589),
    "巴黎": (48.8566, 2.3522), "柏林": (52.5200, 13.4050), "悉尼": (-33.8688, 151.2093),
    # 浙江地市（避免地理编码把「绍兴」匹配到外省同名点）
    "绍兴": (30.0023, 120.5811), "嘉兴": (30.7461, 120.7555), "湖州": (30.8926, 120.0868),
    "金华": (29.0791, 119.6474), "台州": (28.6564, 121.4207), "温州": (27.9949, 120.6994),
    "衢州": (28.9359, 118.8742), "丽水": (28.4677, 119.9229), "舟山": (29.9853, 122.2072),
    "义乌": (29.3069, 120.0756), "余杭": (30.4190, 120.3010), "萧山": (30.1838, 120.2644),
    "滨江": (30.2084, 120.2119), "西湖区": (30.2590, 120.1300), "钱塘": (30.3085, 120.3550),
    "临平": (30.4194, 120.2994), "富阳": (30.0499, 119.9604), "临安": (30.2345, 119.7248),
    # 其他常见城市
    "南通": (31.9802, 120.8943), "常州": (31.8107, 119.9741), "徐州": (34.2044, 117.2858),
    "扬州": (32.3932, 119.4129), "镇江": (32.1878, 119.4250), "泰州": (32.4558, 119.9230),
    "盐城": (33.3496, 120.1616), "淮安": (33.6104, 119.0153), "连云港": (34.5967, 119.2216),
    "宿迁": (33.9630, 118.2752), "芜湖": (31.3526, 118.4331), "温州": (27.9949, 120.6994),
    "泉州": (24.8741, 118.6757), "漳州": (24.5130, 117.6471), "惠州": (23.1115, 114.4162),
    "中山": (22.5176, 113.3926), "江门": (22.5787, 113.0819), "汕头": (23.3541, 116.6820),
    "湛江": (21.2707, 110.3594), "桂林": (25.2736, 110.2900), "三亚": (18.2528, 109.5119),
    "绵阳": (31.4675, 104.6796), "宜宾": (28.7513, 104.6432), "遵义": (27.7256, 106.9272),
    "大理": (25.6065, 100.2676), "丽江": (26.8550, 100.2278), "洛阳": (34.6197, 112.4540),
    "开封": (34.7973, 114.3076), "宜昌": (30.6919, 111.2865), "襄阳": (32.0089, 112.1224),
    "岳阳": (29.3571, 113.1289), "株洲": (27.8274, 113.1340), "湘潭": (27.8297, 112.9440),
    "烟台": (37.4638, 121.4479), "潍坊": (36.7069, 119.1618), "临沂": (35.1047, 118.3564),
    "济宁": (35.4154, 116.5871), "威海": (37.5130, 122.1204), "唐山": (39.6309, 118.1802),
    "保定": (38.8740, 115.4646), "廊坊": (39.5380, 116.6837), "秦皇岛": (39.9354, 119.6005),
    "包头": (40.6580, 109.8403), "鄂尔多斯": (39.6083, 109.7813), "银川": (38.4872, 106.2309),
    "西宁": (36.6171, 101.7782), "拉萨": (29.6525, 91.1721), "延吉": (42.8913, 129.5089),
    "吉林": (43.8378, 126.5496), "鞍山": (41.1087, 123.0000), "锦州": (41.0951, 121.1270),
    "香港": (22.3193, 114.1694), "澳门": (22.1987, 113.5439), "台北": (25.0330, 121.5654),
    "高雄": (22.6273, 120.3014), "新加坡": (1.3521, 103.8198), "大阪": (34.6937, 135.5023),
    "京都": (35.0116, 135.7681), "首尔": (37.5665, 126.9780), "洛杉矶": (34.0522, -118.2437),
    "芝加哥": (41.8781, -87.6298), "旧金山": (37.7749, -122.4194), "华盛顿": (38.9072, -77.0369),
    "温哥华": (49.2827, -123.1207), "多伦多": (43.6532, -79.3832), "墨尔本": (-37.8136, 144.9631),
    "米兰": (45.4642, 9.1900), "罗马": (41.9028, 12.4964), "马德里": (40.4168, -3.7038),
    "苏黎世": (47.3769, 8.5417), "维也纳": (48.2082, 16.3738), "阿姆斯特丹": (52.3676, 4.9041),
}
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
    key = city.strip().replace("市", "")
    if key in CITY_PRESETS:
        lat, lon = CITY_PRESETS[key]
        return {"city": key, "lat": lat, "lon": lon, "country": "中国" if key not in ("东京", "伦敦", "纽约", "波士顿", "巴黎", "柏林", "悉尼") else ""}
    q = urllib.parse.urlencode({"name": key, "count": 8, "language": "zh", "format": "json"})
    data = _get_json(f"https://geocoding-api.open-meteo.com/v1/search?{q}", timeout=timeout)
    results = (data or {}).get("results") or []
    if not results:
        return None
    # 优先：同名 + 中国境内；其次同名；再退第一个（避免把中文城市匹配到外省同名小镇）
    def _norm(nm):
        return str(nm or "").replace("市", "").strip()
    exact = [r for r in results if _norm(r.get("name")) == key or str(r.get("name") or "").startswith(key)]
    cn_exact = [r for r in exact if r.get("country") == "中国"]
    r = (cn_exact or exact or results)[0]
    return {"city": key or r.get("name") or city, "lat": r.get("latitude"), "lon": r.get("longitude"),
            "country": r.get("country")}


def set_location(city: str, lat=None, lon=None) -> dict:
    """设置天气地点；地点变化时清空旧缓存，避免旧城市的天气继续用于新地点。"""
    cur = get_location()
    loc = {"city": (city or cur.get("city") or "杭州").strip().replace("市", ""),
           "lat": float(lat) if lat not in (None, "") else cur["lat"],
           "lon": float(lon) if lon not in (None, "") else cur["lon"]}
    old_lat, old_lon = float(cur.get("lat", 0)), float(cur.get("lon", 0))
    changed = (abs(old_lat - loc["lat"]) > 0.01 or abs(old_lon - loc["lon"]) > 0.01
               or cur.get("city") != loc["city"])
    more_repo.set_event("weather:location", loc)
    if changed:
        more_repo.clear_weather()
        more_repo.delete_event("weather:current")
    return {**loc, "changed": changed}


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
    cur_date = str(cur.get("time") or "")[:10] or date.today().isoformat()
    return {
        "ok": True, "city": loc.get("city"), "date": cur_date,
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
    if code in (51, 53, 55, 56, 57):
        tags.append("drizzle")
    if tmax is not None and tmax >= 35:
        tags.append("scorching")
    if tmax is not None and tmin is not None and tmin >= 5 and 15 <= tmax <= 24:
        tags.append("mild")
    if wind is not None and wind >= 15:
        tags.append("breezy")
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
