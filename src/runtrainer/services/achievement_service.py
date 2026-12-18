"""成就与 PB 收藏卡：100+ 成就（分组多等级）、每破一次 PB 生成不可覆盖的收藏卡。

数据来源：activities（真实训练记录）、daily_weather（天气缓存）、routes/diary/gear/events。
首次评估会回溯历史生成 PB 卡；之后每次评估只追加新卡，旧卡永不覆盖。
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

from ..db.repos import activity_repo, more_repo
from . import weather_service

log = logging.getLogger(__name__)

CATEGORIES = ["登峰之路", "里程", "速度", "坚持", "节日", "天气", "收藏与路线", "日记与装备", "身份与工具"]

# PB 家族：distance_key -> (family, label, distance_m, icon, levels[(threshold_s, name, tier)])
# levels 按时间阈值升序（越快越靠前）；达到某阈值即解锁该级。
_PB_FAMILIES = [
    ("400m", "登峰之路 · 400m", "400m", 400.0, "bolt", [
        (62, "闪电 1:02", "diamond"), (68, "疾风 1:08", "platinum"),
        (75, "速度觉醒 1:15", "gold"), (85, "少年飞毛腿 1:25", "silver"),
        (100, "初试锋芒 1:40", "bronze"),
    ]),
    ("1000m", "登峰之路 · 1000m", "1000m", 1000.0, "bolt", [
        (190, "1km 3:10", "diamond"), (200, "1km 3:20", "platinum"),
        (215, "1km 3:35", "gold"), (228, "1km 3:48", "silver"),
        (240, "1km 4:00", "bronze"), (270, "1km 4:30", "bronze"),
    ]),
    ("5000m", "登峰之路 · 5000m", "5000m", 5000.0, "mountain", [
        (840, "14:00 巅峰", "diamond"),
        (880, "中国国家一级 14:40", "diamond"),
        (950, "中国国家二级 15:50", "platinum"),
        (1020, "17:00 破风", "gold"),
        (1060, "中国国家三级 17:40", "gold"),
        (1200, "首次破 20 分", "silver"),
        (1320, "22:00 稳步向前", "bronze"),
        (1500, "25:00 初上跑道", "bronze"),
    ]),
    ("10000m", "登峰之路 · 10000m", "10000m", 10000.0, "mountain", [
        (2040, "10K 34:00", "diamond"), (2165, "10K 36:05", "platinum"),
        (2280, "10K 38:00", "gold"), (2400, "10K 40:00", "gold"),
        (2520, "10K 42:00", "silver"), (2700, "10K 45:00", "silver"),
        (3000, "10K 50:00", "bronze"), (3300, "10K 55:00", "bronze"),
    ]),
    ("half", "登峰之路 · 半程马拉松 21.1km", "半程马拉松 21.1km", 21097.5, "mountain", [
        (4320, "半马 1:12:00 精英", "diamond"),
        (4620, "半马 1:17:00 破风", "diamond"),
        (4800, "半马 1:20:00", "platinum"),
        (5100, "半马 1:25:00", "platinum"),
        (5400, "半马 1:30:00", "gold"),
        (6000, "半马 1:40:00", "gold"),
        (6600, "半马 1:50:00", "silver"),
        (7200, "半马首破 2 小时", "silver"),
        (7800, "半马 2:10:00", "bronze"),
        (9000, "初登半马 2:30:00", "bronze"),
    ]),
    ("full", "登峰之路 · 全程马拉松 42.195km", "全程马拉松 42.195km", 42195.0, "mountain", [
        (9300, "全马 2:35:00", "diamond"), (9816, "全马 2:43:00", "diamond"),
        (10200, "全马 2:50:00", "platinum"), (10800, "全马破 3 小时", "platinum"),
        (11700, "全马 3:15:00", "gold"), (12600, "全马 3:30:00", "gold"),
        (13200, "全马 3:40:00", "silver"), (14400, "全马破 4 小时", "silver"),
        (16200, "全马 4:30:00", "bronze"), (18000, "初马完赛 5:00:00", "bronze"),
    ]),
    ("3000m", "登峰之路 · 3000m", "3000m", 3000.0, "bolt", [
        (540, "3000m 9:00 精英", "diamond"), (600, "3000m 10:00", "platinum"),
        (660, "3000m 11:00", "gold"), (720, "3000m 12:00", "silver"),
        (780, "3000m 13:00", "bronze"), (840, "3000m 14:00", "bronze"),
    ]),
    ("1500m", "登峰之路 · 1500m", "1500m", 1500.0, "bolt", [
        (240, "1500m 4:00", "diamond"), (270, "1500m 4:30", "platinum"),
        (300, "1500m 5:00", "gold"), (330, "1500m 5:30", "silver"), (360, "1500m 6:00", "bronze"),
    ]),
    ("800m", "登峰之路 · 800m", "800m", 800.0, "bolt", [
        (120, "800m 2:00", "diamond"), (135, "800m 2:15", "platinum"),
        (150, "800m 2:30", "gold"), (180, "800m 3:00", "bronze"),
    ]),
    ("200m", "登峰之路 · 200m", "200m", 200.0, "bolt", [
        (25, "200m 25 秒", "diamond"), (28, "200m 28 秒", "platinum"),
        (32, "200m 32 秒", "gold"), (38, "200m 38 秒", "bronze"),
    ]),
]


def _fmt_s(sec: float) -> str:
    t = int(round(sec)); h, r = divmod(t, 3600); m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _fmt_pace(sec: float) -> str:
    t = int(round(sec)); return f"{t // 60}:{t % 60:02d}"


def _defs() -> list[dict]:
    out: list[dict] = []

    def add(aid, name, family, cat, tier, desc, icon, kind, threshold=None, extra=None):
        out.append({"id": aid, "name": name, "family": family, "category": cat,
                    "tier": tier, "desc": desc, "icon": icon, "kind": kind,
                    "threshold": threshold, "extra": extra or {}})

    # 1) 登峰之路：各距离多等级（47 项）
    for dkey, family, label, dist_m, icon, levels in _PB_FAMILIES:
        for i, (thr, lname, tier) in enumerate(levels):
            add(f"pb_{dkey}_{i:02d}", lname, family, "登峰之路", tier,
                f"{label} 跑进 {_fmt_s(thr)}", icon, "pb",
                float(thr), {"distance_key": dkey, "distance_m": dist_m})

    # 2) 里程（累计 / 单次 / 月 / 年 / 时长） 35 项
    for i, km in enumerate([1, 10, 50, 100, 300, 500, 1000, 2000, 3000, 5000, 8000]):
        tier = "diamond" if km >= 5000 else "platinum" if km >= 2000 else "gold" if km >= 1000 else "silver" if km >= 300 else "bronze"
        add(f"total_{km}", f"累计 {km} km", "里程 · 足迹", "里程", tier,
            f"全部跑步累计里程达到 {km} 公里", "road", "total_km", float(km))
    for i, km in enumerate([3, 5, 10, 15, 21.0975, 30, 42.195, 50]):
        tier = "diamond" if km >= 42 else "platinum" if km >= 30 else "gold" if km >= 21 else "silver" if km >= 10 else "bronze"
        label = "半马" if abs(km - 21.0975) < 0.01 else "全马" if abs(km - 42.195) < 0.01 else f"{km:g}"
        add(f"single_{i}", f"单次 {label} km", "里程 · 长距离", "里程", tier,
            f"单次跑步距离达到 {label} 公里", "road", "single_km", float(km))
    for i, km in enumerate([50, 100, 150, 200, 250, 300]):
        tier = "diamond" if km >= 300 else "platinum" if km >= 200 else "gold" if km >= 150 else "silver" if km >= 100 else "bronze"
        add(f"month_{km}", f"月跑量 {km} km", "里程 · 月与年", "里程", tier,
            f"单月累计跑量达到 {km} 公里", "calendar", "month_km", float(km))
    for i, km in enumerate([500, 1000, 2000, 3000, 4000]):
        tier = "diamond" if km >= 3000 else "platinum" if km >= 2000 else "gold" if km >= 1000 else "silver" if km >= 500 else "bronze"
        add(f"year_{km}", f"年跑量 {km} km", "里程 · 月与年", "里程", tier,
            f"单年累计跑量达到 {km} 公里", "calendar", "year_km", float(km))
    for i, mins in enumerate([30, 60, 90, 120, 180]):
        tier = "diamond" if mins >= 180 else "platinum" if mins >= 120 else "gold" if mins >= 90 else "silver" if mins >= 60 else "bronze"
        add(f"dur_{mins}", f"单次 {mins} 分钟", "里程 · 时长", "里程", tier,
            f"单次跑步持续 {mins} 分钟", "clock", "single_duration_s", float(mins * 60))

    # 3) 速度（单次平均配速）8 项
    for i, (sec, label) in enumerate([(360, "6:00"), (330, "5:30"), (300, "5:00"), (270, "4:30"),
                                      (240, "4:00"), (225, "3:45"), (210, "3:30"), (195, "3:15")]):
        tier = "diamond" if sec <= 210 else "platinum" if sec <= 240 else "gold" if sec <= 270 else "silver" if sec <= 300 else "bronze"
        add(f"pace_{i}", f"配速跑进 {label}/km", "速度 · 快脚", "速度", tier,
            f"单次跑步（≥1km）平均配速快于 {label}/km", "bolt", "activity_pace_le", float(sec))

    # 4) 坚持（连续天数 / 周频次 / 时段）16 项
    for i, days in enumerate([3, 7, 14, 30, 60, 100]):
        tier = "diamond" if days >= 100 else "platinum" if days >= 60 else "gold" if days >= 30 else "silver" if days >= 14 else "bronze"
        add(f"streak_{days}", f"连续打卡 {days} 天", "坚持 · 连续", "坚持", tier,
            f"连续 {days} 天有跑步记录", "flame", "streak_days", float(days))
    for i, n in enumerate([3, 4, 5, 6]):
        tier = "diamond" if n >= 6 else "platinum" if n >= 5 else "gold" if n >= 4 else "bronze"
        add(f"weekfreq_{n}", f"一周跑 {n} 次", "坚持 · 频率", "坚持", tier,
            f"单周跑步次数达到 {n} 次", "calendar", "week_freq", float(n))
    for key, name, lo, hi, icon in [
        ("early_bird", "早起鸟 · 5–7 点", 5, 7, "sunrise"),
        ("morning", "晨光跑 · 7–9 点", 7, 9, "sunrise"),
        ("noon", "午间跑 · 11–13 点", 11, 13, "sun"),
        ("dusk", "黄昏跑 · 17–19 点", 17, 19, "sunset"),
        ("night", "夜跑 · 20–23 点", 20, 23, "moon"),
        ("midnight", "午夜跑 · 0–4 点", 0, 4, "moon"),
    ]:
        add(f"hour_{key}", name, "坚持 · 时段", "坚持", "silver" if key in ("early_bird", "night") else "bronze",
            f"在 {lo}:00–{hi}:00 出门跑步", icon, "hour_range", None, {"lo": lo, "hi": hi})

    # 5) 节日跑步 21 项
    fixed = [
        ("newyear", "元旦第一跑", 1, 1), ("valentine", "情人节双人跑", 2, 14),
        ("womens", "女生节/妇女节跑", 3, 8), ("fool", "愚人节不骗自己", 4, 1),
        ("labor", "劳动节劳动跑", 5, 1), ("youth", "五四青年跑", 5, 4),
        ("love520", "520 为爱奔跑", 5, 20), ("children", "六一童心跑", 6, 1),
        ("party", "七一建党纪念跑", 7, 1), ("army", "八一建军纪念跑", 8, 1),
        ("teacher", "教师节感恩跑", 9, 10), ("national", "国庆为祖国奔跑", 10, 1),
        ("halloween", "万圣夜奇妙跑", 10, 31), ("double11", "双十一不为折扣跑", 11, 11),
        ("christmas", "圣诞晨跑", 12, 25), ("newyeareve", "跨年最后一天", 12, 31),
    ]
    for key, name, mo, dd in fixed:
        add(f"fest_{key}", name, "节日 · 节庆跑", "节日", "silver" if key in ("newyear", "national", "christmas") else "bronze",
            f"在 {mo} 月 {dd} 日完成一次跑步", "gift", "festival_md", None, {"md": [mo, dd]})
    lunar = [
        ("chunjie", "春节跑 · 新年第一跑", ["2025-01-29", "2026-02-17", "2027-02-06"]),
        ("yuanxiao", "元宵灯下跑", ["2025-02-12", "2026-03-03", "2027-02-22"]),
        ("duanwu", "端午安康跑", ["2025-05-31", "2026-06-19", "2027-06-09"]),
        ("qixi", "七夕浪漫跑", ["2025-08-29", "2026-08-19", "2027-08-08"]),
        ("zhongqiu", "中秋团圆跑", ["2025-10-06", "2026-09-25", "2027-09-15"]),
    ]
    for key, name, dates in lunar:
        add(f"fest_{key}", name, "节日 · 农历", "节日", "gold" if key == "chunjie" else "silver",
            "在传统节日当天完成一次跑步", "gift", "festival_dates", None, {"dates": dates})

    # 6) 天气跑步 8 项
    for key, name, desc, icon, tier in [
        ("rain", "雨战跑者", "在雨天完成一次跑步", "rain", "silver"),
        ("snow", "雪地足迹", "在下雪天完成一次跑步", "snow", "platinum"),
        ("hot", "烈日烤验", "在最高气温 ≥30℃ 的天气跑步", "sun", "silver"),
        ("cold", "凛冬跑者", "在最低气温 ≤0℃ 的天气跑步", "snow", "gold"),
        ("wind", "逆风奔跑", "在大风（≥30km/h）天气跑步", "wind", "gold"),
        ("clear", "晴空万里", "在晴天完成一次跑步", "sun", "bronze"),
        ("sunrise", "追光者 · 日出跑", "在日出前后 1 小时内跑步", "sunrise", "gold"),
        ("sunset", "落日跑者", "在日落前后 1 小时内跑步", "sunset", "gold"),
    ]:
        add(f"weather_{key}", name, "天气 · 风雨无阻", "天气", tier, desc, icon,
            "weather_tag", None, {"tag": key})

    # 7) 收藏与路线（PB 卡 5 + 一赛多破 2 + 路线 5 = 12 项）
    for i, n in enumerate([1, 5, 10, 25, 50]):
        tier = "diamond" if n >= 50 else "platinum" if n >= 25 else "gold" if n >= 10 else "silver" if n >= 5 else "bronze"
        add(f"pbcard_{n}", f"PB 收藏卡 ×{n}", "收藏 · PB 卡册", "收藏与路线", tier,
            f"收藏 {n} 张 PB 卡片（每破一次 PB 生成一张，永不覆盖）", "cards", "pb_card_count", float(n))
    add("pb_multi_1", "一赛多破", "收藏 · 一赛多破", "收藏与路线", "gold",
        "同一次跑步连续刷新 2 个及以上距离的 PB", "spark", "multi_pb_count", 2)
    add("pb_multi_2", "全线开花", "收藏 · 一赛多破", "收藏与路线", "platinum",
        "同一次跑步连续刷新 4 个及以上距离的 PB", "spark", "multi_pb_count", 4)
    for i, (n, tier) in enumerate([(1, "bronze"), (2, "silver"), (3, "silver"), (5, "gold"), (10, "platinum"), (20, "diamond")]):
        add(f"route_{n}", f"我的路线 ×{n}", "路线 · 我的路线", "收藏与路线", tier,
            f"添加 {n} 条自己的跑步路线（GPX 导入或文字路书）", "map", "route_count", float(n))
    add("route_custom", "路线设计师", "路线 · 我的路线", "收藏与路线", "silver",
        "添加一条自己的路线（GPX 或文字路书）", "map", "custom_route_count", 1)

    # 8) 日记与装备（5 + 7 = 12 项）
    for i, n in enumerate([1, 5, 10, 30]):
        tier = "gold" if n >= 30 else "silver" if n >= 10 else "bronze"
        add(f"diary_{n}", f"跑者日记 ×{n}", "日记 · 手记", "日记与装备", tier,
            f"写下 {n} 篇跑者日记", "book", "diary_count", float(n))
    add("diary_bg", "图文并茂", "日记 · 手记", "日记与装备", "silver",
        "给日记添加一张背景图片或路线", "book", "diary_with_bg", 1)
    add("diary_share", "分享你的跑道", "日记 · 手记", "日记与装备", "silver",
        "生成并保存一次日记分享卡片", "share", "event", 1, {"event": "share_diary"})
    for i, (n, tier) in enumerate([(1, "bronze"), (2, "silver"), (5, "gold")]):
        add(f"gear_{n}", f"跑鞋收藏 ×{n}", "装备 · 鞋柜", "日记与装备", tier,
            f"在装备系统里添加 {n} 双跑鞋", "shoe", "gear_count", float(n))
    for i, km in enumerate([100, 300, 500]):
        tier = "diamond" if km >= 500 else "platinum" if km >= 300 else "gold"
        add(f"gear_km_{km}", f"单鞋 {km} km", "装备 · 鞋柜", "日记与装备", tier,
            f"任意一双跑鞋累计里程达到 {km} 公里", "shoe", "gear_single_km", float(km))
    add("gear_feel", "脚感记录员", "装备 · 鞋柜", "日记与装备", "bronze",
        "给一双跑鞋写下使用感受", "shoe", "gear_feel_count", 1)

    # 9) 身份与工具（5 项）
    add("tool_pace", "配速换算师", "身份 · 小工具", "身份与工具", "bronze",
        "使用一次配速换算工具（400/1000/5000 与跑步机时速）", "calc", "event", 1, {"event": "pace_converter"})
    add("id_card", "跑者名片", "身份 · 小工具", "身份与工具", "silver",
        "生成一次跑者身份名片", "id", "event", 1, {"event": "runner_card"})
    add("id_avatar", "自定义头像", "身份 · 小工具", "身份与工具", "silver",
        "上传并裁剪一张自定义头像", "id", "event", 1, {"event": "custom_avatar"})
    add("id_pixel", "像素跑者", "身份 · 小工具", "身份与工具", "bronze",
        "生成一个像素风格跑者全身像并保存配置", "id", "event", 1, {"event": "pixel_runner"})
    add("id_kenya", "肯尼亚手环", "身份 · 小工具", "身份与工具", "gold",
        "在像素跑者造型中戴上肯尼亚手环", "medal", "event", 1, {"event": "kenya_bracelet"})

    # ===== 扩展成就包（更多等级/更多坚持/节日/天气/特殊跑法）=====
    # 里程补充
    for i, km in enumerate([25, 75, 150, 400, 800, 1500, 2500, 4000, 6000, 10000]):
        tier = "diamond" if km >= 6000 else "platinum" if km >= 2500 else "gold" if km >= 1000 else "silver" if km >= 300 else "bronze"
        add(f"total_extra_{i}", f"累计 {km} km", "里程 · 足迹", "里程", tier,
            f"全部跑步累计里程达到 {km} 公里", "road", "total_km", float(km))
    for i, km in enumerate([1, 2, 8, 12, 18, 25, 35, 60, 100]):
        tier = "diamond" if km >= 60 else "platinum" if km >= 35 else "gold" if km >= 25 else "silver" if km >= 10 else "bronze"
        add(f"single_extra_{i}", f"单次 {km} km", "里程 · 长距离", "里程", tier,
            f"单次跑步距离达到 {km} 公里", "road", "single_km", float(km))
    for i, km in enumerate([75, 125, 175, 225, 280, 350, 400]):
        tier = "diamond" if km >= 350 else "platinum" if km >= 250 else "gold" if km >= 175 else "silver" if km >= 100 else "bronze"
        add(f"month_extra_{i}", f"月跑量 {km} km", "里程 · 月与年", "里程", tier,
            f"单月累计跑量达到 {km} 公里", "calendar", "month_km", float(km))
    for i, km in enumerate([1500, 2500, 3500, 5000]):
        add(f"year_extra_{i}", f"年跑量 {km} km", "里程 · 月与年", "里程",
            "diamond" if km >= 3500 else "platinum" if km >= 2500 else "gold" if km >= 1500 else "silver",
            f"单年累计跑量达到 {km} 公里", "calendar", "year_km", float(km))
    for i, mins in enumerate([20, 45, 150, 240]):
        add(f"dur_extra_{i}", f"单次 {mins} 分钟", "里程 · 时长", "里程",
            "diamond" if mins >= 240 else "platinum" if mins >= 150 else "gold" if mins >= 90 else "silver",
            f"单次跑步持续 {mins} 分钟", "clock", "single_duration_s", float(mins * 60))
    # 速度补充
    for i, (sec, label) in enumerate([(255, "4:15"), (235, "3:55"), (200, "3:20"), (185, "3:05")]):
        add(f"pace_extra_{i}", f"配速跑进 {label}/km", "速度 · 快脚", "速度",
            "diamond" if sec <= 200 else "platinum" if sec <= 235 else "gold",
            f"单次跑步（≥1km）平均配速快于 {label}/km", "bolt", "activity_pace_le", float(sec))
    # 坚持补充
    for i, days in enumerate([5, 10, 21, 45, 75, 180, 365]):
        add(f"streak_extra_{i}", f"连续打卡 {days} 天", "坚持 · 连续", "坚持",
            "diamond" if days >= 180 else "platinum" if days >= 75 else "gold" if days >= 30 else "silver" if days >= 10 else "bronze",
            f"连续 {days} 天有跑步记录", "flame", "streak_days", float(days))
    for i, n in enumerate([2, 7]):
        add(f"weekfreq_extra_{i}", f"一周跑 {n} 次", "坚持 · 频率", "坚持", "silver" if n >= 7 else "bronze",
            f"单周跑步次数达到 {n} 次", "calendar", "week_freq", float(n))
    for i, n in enumerate([10, 20, 30, 50]):
        add(f"monthruns_{i}", f"单月跑 {n} 次", "坚持 · 频率", "坚持",
            "diamond" if n >= 50 else "platinum" if n >= 30 else "gold" if n >= 20 else "silver",
            f"单月跑步次数达到 {n} 次", "calendar", "month_runs", float(n))
    for i, n in enumerate([1, 3, 5, 10, 20]):
        add(f"doubledays_{i}", f"一天两练 ×{n} 天", "坚持 · 频率", "坚持",
            "diamond" if n >= 20 else "platinum" if n >= 10 else "gold" if n >= 5 else "silver" if n >= 3 else "bronze",
            f"累计 {n} 天完成一天两练（同一天 ≥2 次跑步）", "flame", "double_days", float(n))
    for i, n in enumerate([5, 20, 50, 100]):
        add(f"weekend_{i}", f"周末跑者 ×{n} 天", "坚持 · 时段", "坚持",
            "gold" if n >= 50 else "silver" if n >= 20 else "bronze",
            f"累计 {n} 个周末日（周六/周日）完成跑步", "calendar", "weekend_days", float(n))
    for key, name, lo, hi, icon in [
        ("dawn", "凌晨 4–5 点", 4, 5, "moon"), ("forenoon", "上午跑 · 9–11 点", 9, 11, "sun"),
        ("afternoon", "午后跑 · 13–17 点", 13, 17, "sun"), ("late_night", "深夜跑 · 23–24 点", 23, 24, "moon"),
    ]:
        add(f"hour_extra_{key}", name, "坚持 · 时段", "坚持", "silver" if key in ("dawn", "late_night") else "bronze",
            f"在 {lo}:00–{hi}:00 完成一次跑步", icon, "hour_range", None, {"lo": lo, "hi": hi})
    # 节日补充
    for key, name, mo, dd in [("whiteval", "白色情人节跑", 3, 14), ("earthday", "世界地球日跑", 4, 22),
                               ("olympic", "奥林匹克日跑", 6, 23), ("fitnessday", "全民健身日", 8, 8),
                               ("programmer", "程序员节 1024 跑", 10, 24), ("boysday", "男生节跑", 11, 10),
                               ("double12", "双十二耐力跑", 12, 12), ("xmas_eve", "平安夜跑", 12, 24),
                               ("newyear2", "元旦假期跑", 1, 3)]:
        add(f"fest_extra_{key}", name, "节日 · 节庆跑", "节日", "silver" if key in ("fitnessday", "olympic") else "bronze",
            f"在 {mo} 月 {dd} 日完成一次跑步", "gift", "festival_md", None, {"md": [mo, dd]})
    for key, name, dates in [("chuxi", "除夕辞旧跑", ["2025-01-28", "2026-02-16", "2027-02-05"]),
                              ("double9", "重阳登高跑", ["2025-10-29", "2026-10-18", "2027-10-08"])]:
        add(f"fest_extra_{key}", name, "节日 · 农历", "节日", "gold",
            "在传统节日当天完成一次跑步", "gift", "festival_dates", None, {"dates": dates})
    # 天气补充
    for key, name, desc, icon, tier in [
        ("cloudy", "多云跑者", "在多云天气完成一次跑步", "wind", "bronze"),
        ("fog", "雾中奔跑", "在雾天完成一次跑步", "wind", "silver"),
        ("drizzle", "细雨绵绵", "在毛毛雨天气完成一次跑步", "rain", "silver"),
        ("mild", "舒适好天气", "在 15–24℃ 的温和天气完成一次跑步", "sun", "bronze"),
        ("scorching", "酷暑挑战", "在最高气温 ≥35℃ 的天气完成一次跑步", "sun", "platinum"),
        ("breezy", "迎风而跑", "在风速 ≥15km/h 的天气完成一次跑步", "wind", "bronze"),
    ]:
        add(f"weather_{key}", name, "天气 · 风雨无阻", "天气", tier, desc, icon, "weather_tag", None, {"tag": key})
    # 特殊跑法与名称彩蛋
    for i, (kw, name, desc) in enumerate([
        ("跑步机", "跑步机战士", "完成一次名称包含「跑步机」的跑步"),
        ("操场", "操场常客", "完成一次名称包含「操场」的跑步"),
        ("马拉松", "马拉松跑者", "完成一次名称包含「马拉松」的跑步"),
        ("半马", "半马选手", "完成一次名称包含「半马」的跑步"),
        ("越野", "山野跑者", "完成一次名称包含「越野」的跑步"),
        ("接力", "接力队员", "完成一次名称包含「接力」的跑步"),
        ("夜跑", "夜跑达人", "完成一次名称包含「夜跑」的跑步"),
        ("晨跑", "晨跑爱好者", "完成一次名称包含「晨跑」的跑步"),
        ("间歇", "间歇控", "完成一次名称包含「间歇」的跑步"),
        ("测试", "测试日", "完成一次名称包含「测试」的跑步"),
        ("恢复", "恢复跑信徒", "完成一次名称包含「恢复」的跑步"),
        ("长距离", "周末长距离", "完成一次名称包含「长距离」的跑步"),
    ]):
        add(f"keyword_{i}", name, "彩蛋 · 跑法名称", "坚持", "silver" if i < 4 else "bronze", desc, "spark", "name_keyword", None, {"kw": kw})
    # 收藏 / 路线 / 日记 / 装备 / 身份补充
    add("pbcard_100", "PB 卡收藏家 · 100", "收藏 · PB 卡册", "收藏与路线", "diamond",
        "收藏 100 张 PB 卡片", "cards", "pb_card_count", 100.0)
    for i, (n, tier) in enumerate([(15, "diamond"), (30, "diamond")]):
        add(f"route_extra_{n}", f"我的路线 ×{n}", "路线 · 我的路线", "收藏与路线", tier,
            f"添加 {n} 条自己的路线", "map", "route_count", float(n))
    for i, n in enumerate([50, 100]):
        add(f"diary_extra_{n}", f"跑者日记 ×{n}", "日记 · 手记", "日记与装备", "diamond",
            f"写下 {n} 篇跑者日记", "book", "diary_count", float(n))
    add("gear_10", "跑鞋收藏 ×10", "装备 · 鞋柜", "日记与装备", "diamond",
        "在装备系统里添加 10 双跑鞋", "shoe", "gear_count", 10.0)
    add("gear_km_800", "单鞋 800 km", "装备 · 鞋柜", "日记与装备", "diamond",
        "任意一双跑鞋累计里程达到 800 公里", "shoe", "gear_single_km", 800.0)
    add("id_style", "风格玩家", "身份 · 小工具", "身份与工具", "silver",
        "保存一次自定义装扮风格（style_pack / 节日装扮）", "id", "event", 1, {"event": "style_pack"})
    add("id_shirtless", "赤膊上阵", "身份 · 小工具", "身份与工具", "bronze",
        "生成只穿短裤（赤膊）的男性跑者形象并保存", "id", "event", 1, {"event": "shirtless"})
    return out


ACHIEVEMENTS: list[dict] = _defs()
PB_DISTANCES = {k: (label, dist_m, levels, family) for k, family, label, dist_m, _icon, levels in _PB_FAMILIES}


def _local_date_time(a: dict) -> datetime:
    ts = int(a.get("start_ts") or 0)
    off = int(a.get("tz_offset_min") or 0) * 60
    return datetime.fromtimestamp(ts + off, tz=timezone.utc)


def _best_level(dkey: str, time_s: float) -> dict:
    """给定某距离成绩，取达到的最高等级。"""
    levels = PB_DISTANCES[dkey][2]
    cand = [(thr, name, tier) for thr, name, tier in levels if time_s <= thr + 1e-6]
    if cand:
        thr, name, tier = min(cand, key=lambda x: x[0])
        return {"milestone": name, "tier": tier}
    # 比最慢阈值还慢：仍记一张“初登跑道”铜卡
    slowest = max(levels, key=lambda x: x[0])
    return {"milestone": "初登跑道", "tier": "bronze"}


def _compute_pb_cards(acts: list[dict]) -> tuple[dict, dict]:
    """按时间顺序回溯 PB，追加未记录的收藏卡。返回 (best_times, cards_by_act)。"""
    existing = more_repo.get_pb_card_keys()
    best: dict[str, float] = {}
    prev_before: dict[str, float | None] = {}
    act_pb_count: dict[int, int] = {}
    for a in acts:
        dist = float(a.get("distance_m") or 0)
        dur = float(a.get("duration_s") or 0)
        if dist <= 0 or dur <= 0:
            continue
        aid = a.get("id")
        dt = _local_date_time(a)
        for dkey, (_label, d_m, _levels, _family) in PB_DISTANCES.items():
            if dist < d_m:
                continue
            est = dur * d_m / dist
            cur = best.get(dkey)
            if cur is not None and est >= cur - 0.5:
                continue
            prev = cur
            best[dkey] = est
            prev_before[dkey] = prev
            card_key = f"{dkey}:{aid}"
            lvl = _best_level(dkey, est)
            if card_key not in existing:
                existing.add(card_key)
                more_repo.insert_pb_card({
                    "card_key": card_key, "distance_key": dkey,
                    "distance_label": PB_DISTANCES[dkey][0], "distance_m": d_m,
                    "time_s": round(est, 1), "prev_time_s": round(prev, 1) if prev is not None else None,
                    "activity_id": aid, "activity_name": a.get("name") or "跑步",
                    "achieved_date": dt.date().isoformat(),
                    "tier": lvl["tier"], "milestone": lvl["milestone"],
                    "pace_s_km": round(est / (d_m / 1000.0), 1),
                })
            act_pb_count[aid] = act_pb_count.get(aid, 0) + 1
    return best, act_pb_count


def _stats(acts: list[dict]) -> dict:
    total_km = 0.0
    max_single = 0.0
    max_dur = 0.0
    min_pace = None
    max_month = 0.0
    max_year = 0.0
    month_km: dict[str, float] = {}
    year_km: dict[str, float] = {}
    dates_set: set[date] = set()
    day_count: dict[date, int] = {}
    week_count: dict[tuple[int, int], int] = {}
    hours: set[int] = set()
    month_runs: dict[str, int] = {}
    weekend_days: set[date] = set()
    names: list[str] = []
    pace_all: list[tuple[float, float]] = []
    for a in acts:
        km = float(a.get("distance_m") or 0) / 1000.0
        dur = float(a.get("duration_s") or 0)
        if km <= 0:
            continue
        dt = _local_date_time(a)
        d = dt.date()
        dates_set.add(d)
        day_count[d] = day_count.get(d, 0) + 1
        iso = dt.isocalendar()
        week_count[(iso[0], iso[1])] = week_count.get((iso[0], iso[1]), 0) + 1
        hours.add(dt.hour)
        month_runs[dt.strftime("%Y-%m")] = month_runs.get(dt.strftime("%Y-%m"), 0) + 1
        if dt.weekday() >= 5:
            weekend_days.add(d)
        if a.get("name"):
            names.append(str(a.get("name")))
        total_km += km
        max_single = max(max_single, km)
        max_dur = max(max_dur, dur)
        month_km[dt.strftime("%Y-%m")] = month_km.get(dt.strftime("%Y-%m"), 0.0) + km
        year_km[str(dt.year)] = year_km.get(str(dt.year), 0.0) + km
        if km >= 1.0 and dur > 0:
            p = dur / km
            pace_all.append((p, dur))
            min_pace = p if min_pace is None else min(min_pace, p)
    max_month = max(month_km.values()) if month_km else 0.0
    max_year = max(year_km.values()) if year_km else 0.0
    # 最长连续打卡
    longest = 0
    if dates_set:
        run = 0
        prev = None
        for d in sorted(dates_set):
            if prev is not None and (d - prev).days == 1:
                run += 1
            else:
                run = 1
            longest = max(longest, run)
            prev = d
    return {
        "total_km": total_km, "max_single_km": max_single, "max_duration_s": max_dur,
        "min_pace_s_km": min_pace, "max_month_km": max_month, "max_year_km": max_year,
        "month_km": month_km, "year_km": year_km, "dates": dates_set,
        "day_count": day_count, "max_week_freq": max(week_count.values()) if week_count else 0,
        "hours": hours, "max_day_runs": max(day_count.values()) if day_count else 0,
        "max_month_runs": max(month_runs.values()) if month_runs else 0,
        "double_days": sum(1 for v in day_count.values() if v >= 2),
        "weekend_days": len(weekend_days), "names": names,
    }


def _weather_tagged_activities(acts: list[dict]) -> dict[str, bool]:
    """从天气缓存计算活动天气标签集合（雨天/雪天/…/日出/日落）。"""
    rows = {r["date"]: r for r in more_repo.list_weather()}
    found: dict[str, bool] = {}
    for a in acts:
        km = float(a.get("distance_m") or 0)
        if km <= 0:
            continue
        dt = _local_date_time(a)
        ds = dt.date().isoformat()
        w = rows.get(ds)
        if not w:
            continue
        h = dt.hour + dt.minute / 60.0
        for tag in weather_service.weather_tags(w, dt.hour, dt.minute, h):
            found[tag] = True
    return found


def evaluate() -> dict:
    """计算全部成就解锁状态 + 生成 PB 收藏卡。"""
    acts = activity_repo.list_activities("2000-01-01", limit=5000)
    acts = [a for a in acts if float(a.get("distance_m") or 0) > 0]
    acts.sort(key=lambda a: (int(a.get("start_ts") or 0), int(a.get("id") or 0)))
    best, act_pb_count = _compute_pb_cards(acts)
    stats = _stats(acts)
    stats["_pb_best"] = best
    weather_found = _weather_tagged_activities(acts)
    cards = more_repo.list_pb_cards()
    card_count = len(cards)
    multi_pb = max(act_pb_count.values()) if act_pb_count else 0
    try:
        from . import more_service
        routes_info = more_service.list_routes()
        routes = routes_info["routes"]
    except Exception as e:  # noqa: BLE001
        log.warning("路线评估失败：%s", e)
        routes = []
    route_count = sum(1 for r in routes if not r.get("builtin"))
    custom_route_count = route_count
    diaries = more_repo.list_diaries()
    diary_count = len(diaries)
    diary_bg = sum(1 for d in diaries if d.get("bg_image") or d.get("route_id") or d.get("route_points_json"))
    gear = more_repo.list_gear()
    gear_count = len(gear)
    gear_single_km = 0.0
    for g in gear:
        gear_single_km = max(gear_single_km, float(g.get("initial_km") or 0) + float(g.get("used_km") or 0))
    gear_feel_count = 0
    try:
        from ..db import database
        with database.get_conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS n FROM gear_usage WHERE feel IS NOT NULL OR (note IS NOT NULL AND note <> '')"
            ).fetchone()
            gear_feel_count = int(row["n"] or 0) if row else 0
    except Exception:  # noqa: BLE001
        pass
    events = {k.replace("event:", "") for k in more_repo.list_events("event:")}
    # 已解锁记录
    stored = {a["id"]: a for a in more_repo.list_achievements()}

    result = []
    newly = []
    for a in ACHIEVEMENTS:
        kind = a["kind"]
        ex = a.get("extra") or {}
        thr = a.get("threshold")
        unlocked = False
        cur = 0.0
        target = float(thr) if thr is not None else 1.0
        if kind == "pb":
            dkey = ex["distance_key"]
            t = best.get(dkey)
            cur = t if t is not None else 999999.0
            target = float(thr)
            unlocked = t is not None and t <= float(thr) + 1e-6
            progress = 100.0 if unlocked else (round(max(0.0, min(99.0, 100.0 * target / cur)), 1) if t else 0.0)
        elif kind == "total_km":
            cur = stats["total_km"]; unlocked = cur >= target
        elif kind == "single_km":
            cur = stats["max_single_km"]; unlocked = cur >= target
        elif kind == "month_km":
            cur = stats["max_month_km"]; unlocked = cur >= target
        elif kind == "year_km":
            cur = stats["max_year_km"]; unlocked = cur >= target
        elif kind == "single_duration_s":
            cur = stats["max_duration_s"]; unlocked = cur >= target
        elif kind == "activity_pace_le":
            cur = stats["min_pace_s_km"] or 9999.0
            unlocked = stats["min_pace_s_km"] is not None and cur <= target + 1e-6
            progress = 100.0 if unlocked else (round(max(0.0, min(99.0, 100.0 * target / cur)), 1) if stats["min_pace_s_km"] else 0.0)
        elif kind == "streak_days":
            cur = stats["streak_days"] if "streak_days" in stats else 0.0
            cur = _longest_streak(stats["dates"]); unlocked = cur >= target
        elif kind == "week_freq":
            cur = stats["max_week_freq"]; unlocked = cur >= target
        elif kind == "hour_range":
            lo, hi = ex["lo"], ex["hi"]
            cur = 1.0 if any(lo <= h < hi for h in stats["hours"]) else 0.0
            unlocked = bool(cur); target = 1.0
        elif kind == "festival_md":
            mo, dd = ex["md"]
            unlocked = any(d.month == mo and d.day == dd for d in stats["dates"])
            cur = 1.0 if unlocked else 0.0; target = 1.0
        elif kind == "festival_dates":
            ds = {d.isoformat() for d in stats["dates"]}
            unlocked = any(x in ds for x in ex["dates"])
            cur = 1.0 if unlocked else 0.0; target = 1.0
        elif kind == "weather_tag":
            tag = ex["tag"]
            unlocked = bool(weather_found.get(tag))
            cur = 1.0 if unlocked else 0.0; target = 1.0
        elif kind == "pb_card_count":
            cur = float(card_count); unlocked = cur >= target
        elif kind == "multi_pb_count":
            cur = float(multi_pb); unlocked = cur >= target
        elif kind == "route_count":
            cur = float(route_count); unlocked = cur >= target
        elif kind == "custom_route_count":
            cur = float(custom_route_count); unlocked = cur >= target
        elif kind == "diary_count":
            cur = float(diary_count); unlocked = cur >= target
        elif kind == "diary_with_bg":
            cur = float(diary_bg); unlocked = cur >= 1
            target = 1.0
        elif kind == "gear_count":
            cur = float(gear_count); unlocked = cur >= target
        elif kind == "gear_single_km":
            cur = float(gear_single_km); unlocked = cur >= target
        elif kind == "gear_feel_count":
            cur = float(gear_feel_count); unlocked = cur >= 1
            target = 1.0
        elif kind == "month_runs":
            cur = float(stats["max_month_runs"]); unlocked = cur >= target
        elif kind == "double_days":
            cur = float(stats["double_days"]); unlocked = cur >= target
        elif kind == "weekend_days":
            cur = float(stats["weekend_days"]); unlocked = cur >= target
        elif kind == "name_keyword":
            kw = ex.get("kw") or ""
            n_hit = sum(1 for nm in stats["names"] if kw in nm)
            cur = 1.0 if n_hit else 0.0; target = 1.0
            unlocked = n_hit > 0
        elif kind == "event":
            unlocked = ex.get("event") in events
            cur = 1.0 if unlocked else 0.0; target = 1.0
        if kind not in ("pb", "activity_pace_le"):
            progress = 100.0 if unlocked else (round(max(0.0, min(99.9, 100.0 * cur / target)), 1) if target > 0 else 0.0)
        if unlocked and a["id"] not in stored:
            more_repo.unlock_achievement(a["id"], a["tier"], progress, None)
            stored[a["id"]] = {"id": a["id"], "unlocked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            newly.append(a["id"])
        row = stored.get(a["id"])
        cond, ctext, ttext = _describe(a, kind, ex, thr, cur, target, unlocked, stats)
        result.append({
            **a,
            "unlocked": unlocked,
            "unlocked_at": row.get("unlocked_at") if (unlocked and row) else None,
            "progress": progress,
            "current": (round(cur, 1) if cur < 99999 else None),
            "condition": cond,
            "current_text": ctext,
            "target_text": ttext,
        })
    # PB 卡按时间倒序（新卡在前）
    cards = more_repo.list_pb_cards()
    cards.sort(key=lambda c: (c.get("achieved_date") or "", c["id"]), reverse=True)
    # PB 最佳时间表
    pb_best = {}
    for dkey, (label, d_m, levels, _family) in PB_DISTANCES.items():
        pb_best[dkey] = {"label": label, "distance_m": d_m,
                         "best_s": round(best[dkey], 1) if dkey in best else None,
                         "best_text": _fmt_s(best[dkey]) if dkey in best else None}
    unlocked_count = sum(1 for r in result if r["unlocked"])
    cats = []
    for c in CATEGORIES:
        items = [r for r in result if r["category"] == c]
        cats.append({"name": c, "total": len(items),
                     "unlocked": sum(1 for r in items if r["unlocked"])})
    return {
        "achievements": result,
        "total": len(result),
        "unlocked_count": unlocked_count,
        "categories": cats,
        "pb_cards": cards,
        "pb_best": pb_best,
        "newly_unlocked": newly,
        "weather_days": len(more_repo.list_weather()),
        "cards_total": card_count,
    }


def _longest_streak(dates_set: set[date]) -> float:
    longest = 0; run = 0; prev = None
    for d in sorted(dates_set):
        run = run + 1 if prev is not None and (d - prev).days == 1 else 1
        longest = max(longest, run); prev = d
    return float(longest)


def _describe(a: dict, kind: str, ex: dict, thr, cur: float, target: float, unlocked: bool, stats: dict) -> tuple[str, str, str]:
    """给成就详情弹窗生成：达成条件 / 当前达成状况 / 目标文字。"""
    if kind == "pb":
        dkey = ex.get("distance_key")
        best = stats.get("_pb_best", {}).get(dkey)
        label = (PB_DISTANCES.get(dkey) or ("", 0, [], ""))[0]
        cond = f"{label} 跑进 {_fmt_s(thr)}"
        ctext = f"当前最好成绩 {_fmt_s(best)}" if best is not None else "暂无该距离记录"
        return cond, ctext, f"≤ {_fmt_s(thr)}"
    if kind == "activity_pace_le":
        best = stats.get("min_pace_s_km")
        return (f"单次跑步（≥1km）平均配速快于 {_fmt_pace(thr)}/km",
                f"当前最快单次配速 {_fmt_pace(best)}/km" if best else "暂无记录",
                f"≤ {_fmt_pace(thr)}/km")
    if kind == "total_km":
        return f"累计跑量达到 {target:g} km", f"当前累计 {stats['total_km']:.1f} km", f"{target:g} km"
    if kind == "single_km":
        return f"单次跑步距离达到 {target:g} km", f"当前最远单次 {stats['max_single_km']:.1f} km", f"{target:g} km"
    if kind == "month_km":
        return f"单月累计跑量达到 {target:g} km", f"当前最高月跑量 {stats['max_month_km']:.1f} km", f"{target:g} km"
    if kind == "year_km":
        return f"单年累计跑量达到 {target:g} km", f"当前最高年跑量 {stats['max_year_km']:.1f} km", f"{target:g} km"
    if kind == "single_duration_s":
        return f"单次跑步持续 {int(target // 60)} 分钟", f"当前最长单次 {int(stats['max_duration_s'] // 60)} 分钟", f"{int(target // 60)} 分钟"
    if kind == "streak_days":
        return f"连续 {int(target)} 天有跑步记录", f"当前最长连续 {int(cur)} 天", f"{int(target)} 天"
    if kind == "week_freq":
        return f"单周跑步次数达到 {int(target)} 次", f"当前最高单周 {int(cur)} 次", f"{int(target)} 次"
    if kind == "month_runs":
        return f"单月跑步次数达到 {int(target)} 次", f"当前最高单月 {int(cur)} 次", f"{int(target)} 次"
    if kind == "double_days":
        return f"累计 {int(target)} 天一天两练", f"当前已记录 {int(cur)} 天", f"{int(target)} 天"
    if kind == "weekend_days":
        return f"累计 {int(target)} 个周末日跑步", f"当前已记录 {int(cur)} 天", f"{int(target)} 天"
    if kind == "hour_range":
        return f"在 {ex.get('lo')}:00–{ex.get('hi')}:00 完成一次跑步", "已达成" if unlocked else "尚未在该时段跑步", "1 次"
    if kind == "festival_md":
        mo, dd = ex.get("md", [0, 0])
        return f"在 {mo} 月 {dd} 日完成一次跑步", "已达成" if unlocked else "当天暂无跑步记录", "1 次"
    if kind == "festival_dates":
        return "在指定农历节日当天完成一次跑步", "已达成" if unlocked else "尚未在节日当天跑步", "1 次"
    if kind == "weather_tag":
        return a.get("desc") or "在指定天气下完成一次跑步", "已达成" if unlocked else "暂无对应天气记录（先刷新天气）", "1 次"
    if kind == "name_keyword":
        return f"完成一次名称包含「{ex.get('kw')}」的跑步", "已达成" if unlocked else "暂无匹配的跑步名称", "1 次"
    if kind == "pb_card_count":
        return f"收藏 {int(target)} 张 PB 卡片", f"当前已收藏 {int(cur)} 张", f"{int(target)} 张"
    if kind == "multi_pb_count":
        return f"同一次跑步刷新 {int(target)} 个距离 PB", f"当前单次最多 {int(cur)} 个", f"{int(target)} 个"
    if kind == "route_count":
        return f"添加 {int(target)} 条自己的路线", f"当前已有 {int(cur)} 条", f"{int(target)} 条"
    if kind == "custom_route_count":
        return "添加一条自己的路线（GPX 或文字路书）", "已达成" if unlocked else "还没有自己的路线", "1 条"
    if kind == "diary_count":
        return f"写下 {int(target)} 篇跑者日记", f"当前已写 {int(cur)} 篇", f"{int(target)} 篇"
    if kind == "diary_with_bg":
        return "给日记添加背景图片或路线", "已达成" if unlocked else "还没有图文日记", "1 篇"
    if kind == "gear_count":
        return f"添加 {int(target)} 双跑鞋", f"当前已有 {int(cur)} 双", f"{int(target)} 双"
    if kind == "gear_single_km":
        return f"任意一双跑鞋累计 {target:g} km", f"当前最高单鞋 {cur:.1f} km", f"{target:g} km"
    if kind == "gear_feel_count":
        return "给一双跑鞋写下脚感/备注", "已达成" if unlocked else "还没有跑鞋感受记录", "1 条"
    if kind == "event":
        return a.get("desc") or "完成对应操作", "已达成" if unlocked else "尚未完成", "1 次"
    return a.get("desc") or "", "已达成" if unlocked else "未达成", ""


class _null_ctx:
    def __enter__(self): return None
    def __exit__(self, *a): return False
