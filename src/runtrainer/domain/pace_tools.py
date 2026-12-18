"""配速/成绩换算工具（纯函数）：总成绩↔配速↔400/1000/5000 分段，跑机时速↔配速。"""
from __future__ import annotations

from ..utils import dates as _dates  # noqa: F401  (保留统一模块路径)


def parse_time(text) -> float | None:
    """'2:40:00' / '1:17:00' / '17:40' / '3:48' → 秒；纯数字按秒。失败返回 None。"""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text) if text >= 0 else None
    s = str(text).strip().replace("：", ":").replace("′", ":").replace("'", ":")
    if not s:
        return None
    parts = s.split(":")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return None
    if any(n < 0 for n in nums) or len(nums) > 3:
        return None
    if len(nums) == 1:
        return nums[0]
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    return nums[0] * 3600 + nums[1] * 60 + nums[2]


def fmt_time(seconds, with_frac: bool = False) -> str:
    """秒 → 紧凑时间文本：mm:ss 或 h:mm:ss（>1 小时）。"""
    if seconds is None:
        return "—"
    s = max(0.0, float(seconds))
    if with_frac:
        if s >= 3600:
            h = int(s // 3600); m = int((s % 3600) // 60); sec = s % 60
            return f"{h}:{m:02d}:{sec:04.1f}"
        m = int(s // 60); sec = s % 60
        return f"{m}:{sec:04.1f}"
    total = int(round(s))
    h, rem = divmod(total, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def fmt_pace(seconds_per_km) -> str:
    """秒/公里 → m:ss。"""
    if seconds_per_km is None:
        return "—"
    total = int(round(float(seconds_per_km)))
    return f"{total // 60}:{total % 60:02d}"


def pace_from_time(distance_m: float, time_s: float) -> float | None:
    if not distance_m or distance_m <= 0 or time_s is None or time_s <= 0:
        return None
    return float(time_s) / (float(distance_m) / 1000.0)


def splits_from_pace(pace_s_km: float) -> dict:
    """给定每公里配速（秒），给出 400m / 1000m / 5000m 用时与跑机时速。"""
    if pace_s_km is None or pace_s_km <= 0:
        return {}
    return {
        "pace_s_km": round(pace_s_km, 1),
        "pace_text": fmt_pace(pace_s_km),
        "speed_kmh": round(3600.0 / pace_s_km, 2),
        "splits": {
            "400m": {"distance_m": 400, "seconds": round(pace_s_km * 0.4, 1),
                     "text": fmt_time(pace_s_km * 0.4)},
            "1000m": {"distance_m": 1000, "seconds": round(pace_s_km, 1),
                      "text": fmt_time(pace_s_km)},
            "5000m": {"distance_m": 5000, "seconds": round(pace_s_km * 5.0, 1),
                      "text": fmt_time(pace_s_km * 5.0)},
        },
    }


def treadmill_speed_to_pace(speed_kmh: float) -> dict:
    """跑步机时速（km/h）→ 每公里配速。"""
    if not speed_kmh or float(speed_kmh) <= 0:
        raise ValueError("时速需大于 0")
    pace = 3600.0 / float(speed_kmh)
    return {"speed_kmh": round(float(speed_kmh), 2), "pace_s_km": round(pace, 1),
            "pace_text": fmt_pace(pace),
            **{k: v for k, v in splits_from_pace(pace).items() if k != "speed_kmh"}}


def pace_to_treadmill_speed(pace_s_km: float) -> dict:
    if not pace_s_km or float(pace_s_km) <= 0:
        raise ValueError("配速需大于 0")
    speed = 3600.0 / float(pace_s_km)
    return {"pace_s_km": round(float(pace_s_km), 1), "pace_text": fmt_pace(pace_s_km),
            "speed_kmh": round(speed, 2)}


def convert(payload: dict) -> dict:
    """统一换算入口。

    payload 支持：
      {"mode": "race", "distance_m": 42195, "time": "2:40:00"}
      {"mode": "split", "distance_m": 400, "time": "1:31"}
      {"mode": "pace", "pace": "3:48"} / {"pace_s_km": 228}
      {"mode": "treadmill", "speed_kmh": 12.5}
      {"mode": "treadmill_to_pace", "speed_kmh": 12.5}（同 treadmill）
      {"mode": "pace_to_treadmill", "pace_s_km": 252} / {"pace": "4:12"}
    返回 {pace_s_km, pace_text, speed_kmh, splits:{400m,1000m,5000m}}。
    """
    mode = (payload or {}).get("mode") or "race"
    if mode in ("treadmill", "speed"):
        try:
            speed = float(payload.get("speed_kmh"))
        except (TypeError, ValueError):
            raise ValueError("请输入跑步机时速（km/h）")
        return treadmill_speed_to_pace(speed)
    if mode == "pace_to_treadmill":
        pace = _resolve_pace(payload)
        return pace_to_treadmill_speed(pace)
    if mode == "pace":
        return splits_from_pace(_resolve_pace(payload))
    if mode == "split":
        dist = _resolve_distance_m(payload)
        secs = parse_time(payload.get("time"))
        if secs is None:
            raise ValueError("请输入时间（如 1:31 或 3:48）")
        return {**splits_from_pace(pace_from_time(dist, secs)), "input": {
            "distance_m": dist, "time_s": secs, "time_text": fmt_time(secs)}}
    # race / total
    dist = _resolve_distance_m(payload)
    secs = parse_time(payload.get("time"))
    if secs is None or secs <= 0:
        raise ValueError("请输入有效成绩时间（如 2:40:00）")
    pace = pace_from_time(dist, secs)
    out = splits_from_pace(pace)
    out["input"] = {"distance_m": dist, "time_s": secs, "time_text": fmt_time(secs)}
    return out


def _resolve_pace(payload: dict) -> float:
    if payload.get("pace_s_km") is not None:
        try:
            v = float(payload["pace_s_km"])
        except (TypeError, ValueError):
            raise ValueError("配速无效")
        if v <= 0:
            raise ValueError("配速需大于 0")
        return v
    p = parse_time(payload.get("pace"))
    if p is None or p <= 0:
        raise ValueError("请输入配速（如 3:48）")
    return p


def _resolve_distance_m(payload: dict) -> float:
    if payload.get("distance_m") is not None:
        d = float(payload["distance_m"])
    elif payload.get("distance_km") is not None:
        d = float(payload["distance_km"]) * 1000.0
    else:
        raise ValueError("请输入距离（km 或 m）")
    if d <= 0:
        raise ValueError("距离需大于 0")
    return d
