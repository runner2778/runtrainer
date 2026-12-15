"""智能训练识别与课表匹配：先识别「实际跑了什么」，再决定是否算对应某节计划课。

此前的自动完成判定只看「同一天跑了 ≥ 计划量一半」，会把「计划阈值课、实际
轻松跑 10km」也标成已完成。这里改为两步：

1. ``recognize_activity``：用 workout_analysis.classify_workout（结构分段 + 心率区）
   独立识别每次跑步的真实类型（间歇 / 重复 / 阈值 / 稳态有氧 / 轻松 / 恢复 / 长距离），
   不参考课表；
2. ``match_day`` / ``match_period``：按「类型相容 × 距离匹配度」把实际训练与当天
   计划课做二分贪心配对——类型不匹配的课不算完成，当天没匹配上的跑步标为
   「计划外自由训练」，如实展示识别结果。

纯函数、无 IO，便于单测；默认参数下不改动原有未接入识别层的调用方。
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date

from ..utils import dates
from . import workout_analysis as wa

# 实际训练类型（独立于计划课 kind）
TYPE_LABELS = {
    "interval": "间歇跑",
    "repeats": "重复跑/冲刺",
    "threshold": "阈值跑",
    "steady": "稳态高有氧（马配强度）",
    "aerobic": "中有氧跑",
    "easy": "低有氧轻松跑",
    "recovery": "恢复跑",
    "long": "长距离有氧跑",
    "unknown": "匀速跑（缺心率/结构，无法判定强度）",
}

# 长距离判定阈值（公里）：连续有氧跑达到该距离视为长距离
LONG_KM = 14.0

# 计划课 kind → {实际类型: 类型相容度(0~1)}
# 相容度为 0/缺失 = 类型不相容，不算完成该课
PLAN_COMPAT = {
    "E": {"easy": 0.95, "recovery": 0.80, "aerobic": 0.85, "long": 0.60, "unknown": 0.85},
    "RECOVERY": {"recovery": 1.0, "easy": 0.70, "unknown": 0.70},
    "M": {"steady": 1.0, "aerobic": 0.80, "threshold": 0.75, "long": 0.70, "easy": 0.50, "unknown": 0.55},
    "T1": {"threshold": 0.95, "steady": 0.80, "interval": 0.75},
    "T": {"threshold": 1.0, "steady": 0.80, "interval": 0.75},
    "I": {"interval": 1.0, "repeats": 0.80, "threshold": 0.50},
    "R": {"repeats": 1.0, "interval": 0.75},
    "LR": {"long": 1.0, "easy": 0.70, "aerobic": 0.65, "steady": 0.65, "unknown": 0.65},
    "TUNEUP": {"threshold": 0.90, "interval": 0.85, "repeats": 0.80, "steady": 0.70},
    "RACE": {"threshold": 0.80, "interval": 0.80, "long": 0.60, "steady": 0.60},
}

# 匹配得分下限（低于该值视为不匹配）
MATCH_THRESHOLD = 0.50
# 距离下限：实际 ≥ 计划量的一半（至少 0.8km），沿用原先的完成尺度
MIN_DIST_RATIO = 0.5
MIN_DIST_KM = 0.8

_QUALITY_TYPES = ("interval", "repeats", "threshold")
_NON_RUN_KINDS = ("STRENGTH", "CROSS")


def _parse_structure(act: dict) -> list[dict]:
    raw = act.get("structure_json")
    if isinstance(raw, str):
        try:
            val = json.loads(raw)
            return val if isinstance(val, list) else []
        except ValueError:
            return []
    return raw if isinstance(raw, list) else []


def _activity_day(act: dict) -> str | None:
    if act.get("date"):
        return str(act["date"])[:10]
    ts = act.get("start_ts")
    if ts:
        try:
            return dates.ts_to_date(int(ts)).isoformat()
        except (TypeError, ValueError, OSError):
            return None
    return None


def recognize_activity(act: dict, profile: dict | None = None) -> dict:
    """独立识别一次跑步的真实训练类型（不看课表）。返回识别结果 dict。"""
    prof = profile or {}
    segs = _parse_structure(act)
    max_hr = prof.get("max_hr") or wa.estimate_max_hr(prof.get("birth_year"))
    rest_hr = prof.get("rest_hr")
    cw = wa.classify_workout(segs, act.get("duration_s"), act.get("distance_m"),
                             act.get("avg_hr"), max_hr, rest_hr) or {}
    ck = cw.get("kind") or "unknown"
    mapping = {
        "interval": "interval", "repeats": "repeats", "tempo": "threshold",
        "anaerobic": "repeats", "high_aerobic": "steady", "aerobic": "aerobic",
        "easy": "easy", "recovery": "recovery",
    }
    atype = mapping.get(ck, "unknown")
    km = (act.get("distance_m") or 0) / 1000.0
    # 极短活动（<2km，常见于散步/误触/几组跨步）不当作质量课：分段里的小加速
    # 会被结构识别放大成「间歇」，如 0.46km 放松跑被识别成 2 组冲刺
    if km < 2.0 and atype in _QUALITY_TYPES:
        atype = "recovery"
    if atype in ("easy", "aerobic", "recovery") and km >= LONG_KM:
        atype = "long"
    return {
        "type": atype,
        "label": TYPE_LABELS.get(atype, atype),
        "raw_label": cw.get("label") or "",
        "classify_kind": ck,
        "is_quality": atype in _QUALITY_TYPES,
        "is_long": atype == "long",
        "distance_km": round(km, 2),
        "pace_s_km": act.get("avg_pace_s_km"),
        "hr_pct": cw.get("hr_pct"),
    }


def pair_score(planned: dict, recognized: dict) -> float:
    """一节计划课与一次实际训练的匹配得分（0 = 不相容）。"""
    kind = planned.get("kind")
    compat = PLAN_COMPAT.get(kind) or {}
    type_score = compat.get(recognized.get("type"))
    if not type_score:
        return 0.0
    p_km = float(planned.get("distance_km") or 0)
    a_km = float(recognized.get("distance_km") or 0)
    if a_km <= 0:
        return 0.0
    floor = max(p_km * MIN_DIST_RATIO, MIN_DIST_KM) if p_km > 0 else MIN_DIST_KM
    if a_km < floor:
        return 0.0
    if p_km > 0:
        ratio = a_km / p_km
        # 距离越接近计划量分越高；超量 30% 以上不再加分也不扣到 0
        dist_factor = max(0.55, 1.0 - abs(1.0 - min(ratio, 1.3)) * 0.5)
    else:
        dist_factor = 0.8
    return round(type_score * (0.75 + 0.25 * dist_factor), 3)


def match_day(planned_rows: list[dict], activities: list[dict],
              profile: dict | None = None) -> dict:
    """同一天内：计划课 × 实际训练 按得分贪心一对一配对。

    返回 {"matches": {workout_id: {"activity", "recognized", "score"}},
          "unmatched": [workout_rows...], "extra": [{"activity","recognized"}...]}
    """
    recognized = [(a, recognize_activity(a, profile)) for a in activities or []]
    candidates = []
    skipped = []
    for w in planned_rows or []:
        if w.get("status") == "skipped" or w.get("kind") in _NON_RUN_KINDS \
                or w.get("kind") not in PLAN_COMPAT:
            skipped.append(w)
            continue
        for i, (_a, rec) in enumerate(recognized):
            s = pair_score(w, rec)
            if s >= MATCH_THRESHOLD:
                candidates.append((s, w["id"], i, w))
    candidates.sort(key=lambda t: (-t[0], t[1], t[2]))
    used_w: set = set()
    used_a: set = set()
    matches: dict = {}
    for s, wid, ai, w in candidates:
        if wid in used_w or ai in used_a:
            continue
        used_w.add(wid)
        used_a.add(ai)
        act, rec = recognized[ai]
        matches[wid] = {"activity": act, "recognized": rec, "score": s}
    unmatched = [w for w in planned_rows or []
                 if w not in skipped and w["id"] not in used_w]
    extra = [{"activity": act, "recognized": rec}
             for i, (act, rec) in enumerate(recognized) if i not in used_a]
    return {"matches": matches, "unmatched": unmatched, "extra": extra}


def match_period(planned_rows: list[dict], activities: list[dict],
                 profile: dict | None = None) -> dict:
    """跨多天逐日匹配（按日期分组）。返回与 match_day 同结构（合并所有日期）。"""
    plan_by_day: dict[str, list[dict]] = defaultdict(list)
    for w in planned_rows or []:
        plan_by_day[str(w.get("date"))[:10]].append(w)
    acts_by_day: dict[str, list[dict]] = defaultdict(list)
    for a in activities or []:
        day = _activity_day(a)
        if day:
            acts_by_day[day].append(a)
    out = {"matches": {}, "unmatched": [], "extra": []}
    for day in sorted(set(plan_by_day) | set(acts_by_day)):
        res = match_day(plan_by_day.get(day, []), acts_by_day.get(day, []), profile)
        out["matches"].update(res["matches"])
        out["unmatched"].extend(res["unmatched"])
        out["extra"].extend(res["extra"])
    return out
