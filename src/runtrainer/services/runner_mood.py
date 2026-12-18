"""仪表盘像素跑者状态：身体状态动作 + 节日/生日装扮（装扮只叠加，不覆盖状态动作）。"""
from __future__ import annotations

from datetime import date, timedelta

from ..db.repos import health_repo, more_repo, profile_repo
from ..utils import dates as date_utils

OUTFIT_META = {
    "christmas": ("圣诞装扮", "圣诞快乐", ["圣诞帽", "红围巾"]),
    "spring": ("春节喜庆装", "新春快乐", ["金边唐装", "红灯笼"]),
    "newyear": ("元旦新年装", "新年快乐", ["新年快乐挂件", "红灯笼"]),
    "birthday": ("生日限定装扮", "生日快乐！", ["生日蛋糕", "派对帽", "彩蛋与彩带"]),
    "halloween": ("万圣搞怪装", "万圣节快乐", ["南瓜帽", "小披风"]),
    "midautumn": ("中秋团圆装", "中秋快乐", ["圆月", "月饼", "兔耳"]),
    "dragonboat": ("端午安康装", "端午安康", ["粽子", "五彩绳"]),
    "nationalday": ("国庆红装", "国庆快乐", ["小国旗", "红围巾"]),
    "valentine": ("情人节浪漫装", "情人节快乐", ["爱心挂件", "粉色头带"]),
    "qixi": ("七夕浪漫装", "七夕快乐", ["爱心", "星河"]),
    "lantern": ("元宵灯会装", "元宵快乐", ["花灯", "金色头带"]),
    "children": ("六一童心装", "儿童节快乐", ["彩色风车"]),
    "teacher": ("教师节感恩装", "教师节快乐", ["小花束"]),
    "double11": ("双十一耐力装", "跑者节快乐", ["金色头带"]),
}
MOODS = {
    "radiant":     {"label": "PB 后神采奕奕", "action": "举臂欢呼 · 星星眼", "reason": "刚刷新了个人最好成绩"},
    "energetic":   {"label": "精力充沛", "action": "原地蹦跳 · 举臂", "reason": "睡眠与恢复指标不错"},
    "normal":      {"label": "平平无奇", "action": "正常待机", "reason": "状态平稳，按计划训练"},
    "dark_circles": {"label": "黑眼圈", "action": "半睁眼打哈欠", "reason": "昨晚没睡够 / 睡眠评分偏低"},
    "tired":       {"label": "累得眯眼", "action": "眯眼撑住 · 冒汗", "reason": "恢复指标或压力显示偏疲劳"},
}

# 节日日期表（公历固定 / 农历按 2025-2027 年）
_LUNAR = {
    "spring": {"2025-01-28", "2025-01-29", "2025-01-30", "2025-01-31", "2025-02-01", "2025-02-02", "2025-02-03", "2025-02-04",
               "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20", "2026-02-21", "2026-02-22",
               "2027-02-05", "2027-02-06", "2027-02-07", "2027-02-08", "2027-02-09", "2027-02-10", "2027-02-11"},
    "lantern": {"2025-02-12", "2026-03-03", "2027-02-22"},
    "dragonboat": {"2025-05-31", "2026-06-19", "2027-06-09"},
    "qixi": {"2025-08-29", "2026-08-19", "2027-08-08"},
    "midautumn": {"2025-10-06", "2026-09-25", "2027-09-15"},
}
_FIXED = [
    ("valentine", "情人节浪漫装", "情人节快乐", (2, 14), ["爱心挂件", "粉色头带"]),
    ("children", "六一童心装", "儿童节快乐", (6, 1), ["彩色风车"]),
    ("teacher", "教师节感恩装", "教师节快乐", (9, 10), ["小花束"]),
    ("nationalday", "国庆红装", "国庆快乐", (10, 1), ["小国旗", "红围巾"]),
    ("nationalday", "国庆红装", "国庆快乐", (10, 2), ["小国旗", "红围巾"]),
    ("nationalday", "国庆红装", "国庆快乐", (10, 3), ["小国旗", "红围巾"]),
    ("halloween", "万圣搞怪装", "万圣节快乐", (10, 31), ["南瓜帽", "小披风"]),
    ("double11", "双十一耐力装", "跑者节快乐", (11, 11), ["金色头带"]),
    ("christmas", "圣诞装扮", "圣诞快乐", (12, 24), ["圣诞帽", "红围巾"]),
    ("christmas", "圣诞装扮", "圣诞快乐", (12, 25), ["圣诞帽", "红围巾"]),
    ("christmas", "圣诞装扮", "圣诞快乐", (12, 26), ["圣诞帽", "红围巾"]),
    ("newyear", "元旦新年装", "新年快乐", (12, 30), ["新年快乐挂件", "红灯笼"]),
    ("newyear", "元旦新年装", "新年快乐", (12, 31), ["新年快乐挂件", "红灯笼"]),
    ("newyear", "元旦新年装", "新年快乐", (1, 1), ["新年快乐挂件", "红灯笼"]),
    ("newyear", "元旦新年装", "新年快乐", (1, 2), ["新年快乐挂件", "红灯笼"]),
]
_LUNAR_META = {
    "spring": ("春节喜庆装", "新春快乐", ["金边唐装", "红灯笼"]),
    "lantern": ("元宵灯会装", "元宵快乐", ["花灯", "金色头带"]),
    "dragonboat": ("端午安康装", "端午安康", ["粽子", "五彩绳"]),
    "qixi": ("七夕浪漫装", "七夕快乐", ["爱心", "星河"]),
    "midautumn": ("中秋团圆装", "中秋快乐", ["圆月", "月饼", "兔耳"]),
}


def _parse_birthday(raw) -> tuple[int, int] | None:
    """支持 MM-DD / YYYY-MM-DD / MM/DD。"""
    if not raw:
        return None
    s = str(raw).strip().replace("/", "-").replace(".", "-")
    parts = [p for p in s.split("-") if p != ""]
    try:
        if len(parts) == 2:
            mo, dd = int(parts[0]), int(parts[1])
        elif len(parts) == 3:
            mo, dd = int(parts[1]), int(parts[2])
        elif len(parts) == 1 and len(parts[0]) == 4:
            mo, dd = int(parts[0][:2]), int(parts[0][2:])
        else:
            return None
        if 1 <= mo <= 12 and 1 <= dd <= 31:
            return mo, dd
    except (TypeError, ValueError):
        return None
    return None


def _outfit_for(today: date, profile: dict) -> dict | None:
    md = (today.month, today.day)
    bday = _parse_birthday(profile.get("birthday"))
    if bday and bday == md:
        return {"outfit": "birthday", "outfit_label": "生日限定装扮", "greeting": "生日快乐！",
                "props": ["生日蛋糕", "派对帽", "彩蛋与彩带"], "is_birthday": True}
    ds = today.isoformat()
    for key, dates in _LUNAR.items():
        if ds in dates:
            label, greet, props = _LUNAR_META[key]
            return {"outfit": key, "outfit_label": label, "greeting": greet, "props": props, "is_birthday": False}
    for key, label, greet, m, props in _FIXED:
        if md == m:
            return {"outfit": key, "outfit_label": label, "greeting": greet, "props": props, "is_birthday": False}
    return None


def _pb_recent(today: date) -> dict | None:
    """近 2 天内的 PB 卡（首次调用会轻量结算一次，保证新跑出的 PB 不延迟）。"""
    today_s = today.isoformat()
    try:
        if more_repo.get_event("achievements:last_eval") != today_s:
            from . import achievement_service
            achievement_service.evaluate()
            more_repo.set_event("achievements:last_eval", today_s)
    except Exception:  # noqa: BLE001
        pass
    lo = (today - timedelta(days=1)).isoformat()
    try:
        cards = [c for c in more_repo.list_pb_cards() if (c.get("achieved_date") or "") >= lo]
    except Exception:  # noqa: BLE001
        cards = []
    if not cards:
        return None
    cards.sort(key=lambda c: (c.get("achieved_date") or "", c["id"]), reverse=True)
    c = cards[0]
    return {"distance": c.get("distance_label"), "time": c.get("time_s"),
            "milestone": c.get("milestone"), "date": c.get("achieved_date"),
            "cards": len(cards)}


def _mood_from_health(h: dict | None, pb: dict | None, today: date) -> dict:
    if pb:
        m = dict(MOODS["radiant"])
        m["reason"] = f"近两天刷新 {pb.get('distance')} PB（{pb.get('milestone') or ''}）"
        return {"mood": "radiant", "mood_label": m["label"], "action": m["action"], "label": m["label"], "reason": m["reason"], "pb": pb}
    h = h or {}
    sleep_h = None
    if h.get("sleep_duration_s"):
        try:
            sleep_h = float(h["sleep_duration_s"]) / 3600.0
        except (TypeError, ValueError):
            sleep_h = None
    try:
        sleep_score = float(h["sleep_score"]) if h.get("sleep_score") is not None else None
    except (TypeError, ValueError):
        sleep_score = None
    try:
        hrv = float(h["hrv_avg_ms"]) if h.get("hrv_avg_ms") is not None else None
    except (TypeError, ValueError):
        hrv = None
    try:
        stress = float(h["stress_avg"]) if h.get("stress_avg") is not None else None
    except (TypeError, ValueError):
        stress = None
    try:
        battery = float(h["body_battery_min"]) if h.get("body_battery_min") is not None else None
    except (TypeError, ValueError):
        battery = None
    hrv_status = str(h.get("hrv_status") or "")
    has_health = any(v is not None for v in (sleep_h, sleep_score, hrv, stress, battery))
    sleep_bad = (sleep_h is not None and sleep_h < 6.0) or (sleep_score is not None and sleep_score < 60)
    fatigue_bad = (
        (hrv is not None and hrv < 25)
        or any(k in hrv_status for k in ("低", "失衡", "unbalanced", "poor", "Low"))
        or (stress is not None and stress >= 50)
        or (battery is not None and battery <= 20)
    )
    if sleep_bad:
        detail = []
        if sleep_h is not None:
            detail.append(f"睡眠 {sleep_h:.1f}h")
        if sleep_score is not None:
            detail.append(f"睡眠评分 {sleep_score:.0f}")
        mood = "dark_circles"
        reason = " / ".join(detail) + "，黑眼圈都出来了" if detail else MOODS[mood]["reason"]
        return {"mood": mood, "mood_label": MOODS[mood]["label"], "action": MOODS[mood]["action"], "label": MOODS[mood]["label"], "reason": reason, "pb": None}
    if fatigue_bad:
        detail = []
        if hrv is not None:
            detail.append(f"HRV {hrv:.0f}ms")
        if stress is not None:
            detail.append(f"压力 {stress:.0f}")
        if battery is not None:
            detail.append(f"身体电量 {battery:.0f}")
        mood = "tired"
        reason = " / ".join(detail) + "，状态偏累" if detail else MOODS[mood]["reason"]
        return {"mood": mood, "mood_label": MOODS[mood]["label"], "action": MOODS[mood]["action"], "label": MOODS[mood]["label"], "reason": reason, "pb": None}
    good_sleep = (sleep_score is not None and sleep_score >= 80) or (sleep_h is not None and sleep_h >= 7.2)
    if has_health and good_sleep:
        return {"mood": "energetic", "mood_label": MOODS["energetic"]["label"], "action": MOODS["energetic"]["action"], "label": MOODS["energetic"]["label"],
                "reason": f"睡眠 {sleep_h:.1f}h，恢复不错" if sleep_h is not None else MOODS["energetic"]["reason"],
                "pb": None}
    reason = "暂无症状数据" if not has_health else "睡眠与恢复一般，平平无奇的一天"
    return {"mood": "normal", "mood_label": MOODS["normal"]["label"], "action": MOODS["normal"]["action"], "label": MOODS["normal"]["label"], "reason": reason, "pb": None}


def get_state(today: date | None = None) -> dict:
    """返回仪表盘/个人信息头像所需的完整状态（含像素配置与装扮）。"""
    today = today or date_utils.today()
    profile = profile_repo.get_profile() or {}
    h = None
    try:
        h = health_repo.get_health_for_date(today.isoformat())
    except Exception:  # noqa: BLE001
        h = None
    pb = _pb_recent(today)
    mood = _mood_from_health(h, pb, today)
    auto_outfit = _outfit_for(today, profile)
    try:
        from . import more_service
        ident = more_service.get_identity()
    except Exception:  # noqa: BLE001
        ident = {}
    if auto_outfit:
        outfit = auto_outfit
    else:
        pref = ((ident.get("pixel") or {}).get("outfit_pref")) or "none"
        if pref and pref != "none":
            label, greet, props = OUTFIT_META.get(pref, ("自定义装扮", "", []))
            outfit = {"outfit": pref, "outfit_label": label, "greeting": greet, "props": props, "is_birthday": pref == "birthday"}
        else:
            outfit = {"outfit": None, "outfit_label": "", "greeting": "", "props": [], "is_birthday": False}
    return {
        "date": today.isoformat(),
        **mood,
        **outfit,
        "pixel": ident.get("pixel") or {},
        "avatar_image": ident.get("avatar_image"),
        "nickname": profile.get("nickname") or ident.get("nickname") or "跑者",
        "birthday": profile.get("birthday"),
        "health": {
            "sleep_h": round(float(h["sleep_duration_s"]) / 3600, 1) if h and h.get("sleep_duration_s") else None,
            "sleep_score": h.get("sleep_score") if h else None,
            "hrv": h.get("hrv_avg_ms") if h else None,
            "rhr": h.get("resting_hr") if h else None,
            "stress": h.get("stress_avg") if h else None,
        } if h else {},
    }
