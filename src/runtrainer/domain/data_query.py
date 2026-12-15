"""按需数据检索（教练的「读运动数据」工具）：从用户消息解析时间范围。

教练默认上下文只带近 30 天活动 / 近 8 周周量 / 近 14 天健康。用户问到更早的
月份、某一天或「总跑量」时，由本模块识别出时间范围，服务层再去本地 SQLite
查活动与健康数据，作为【按需检索的训练数据】块注入提示词——相当于给 AI 教练
一个确定性的「查库」工具，数字全部来自数据库，不靠模型回忆。

纯函数，无 IO，方便单测。
"""
from __future__ import annotations

import re
from datetime import date, timedelta

# 出现这些词之一（且带时间范围）才认为是数据查询类问题
_DATA_WORDS = (
    "跑量", "公里", "km", "距离", "配速", "心率", "步频", "步幅", "成绩", "记录",
    "数据", "统计", "训练量", "周报", "月报", "跑了多少", "跑了几", "最快", "最佳",
    "最长", "睡眠", "hrv", "静息", "压力", "恢复", "表现", "状态", "复盘",
    "训练情况", "多少", "几公里", "几次", "跑了", "训练", "跑",
)
_ALL_TIME_WORDS = ("总共", "一共", "全部", "历史", "累计", "总跑量", "生涯", "所有记录")

_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
           "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12, "十五": 15, "二十": 20,
           "三十": 30, "六十": 60, "九十": 90}


def _num_text(text: str) -> int | None:
    text = text.strip()
    if text.isdigit():
        return int(text)
    if text in _CN_NUM:
        return _CN_NUM[text]
    return None


def _month_range(year: int, month: int, today: date) -> tuple[date, date] | None:
    if not 1 <= month <= 12:
        return None
    start = date(year, month, 1)
    nxt = date(year + (month == 12), (month % 12) + 1, 1)
    end = nxt - timedelta(days=1)
    if start > today:
        return None
    return start, min(end, today)


def _week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def parse_date_ranges(message: str, today: date) -> list[tuple[date, date, str]]:
    """从消息里解析时间范围，返回 [(start, end, label)]（按出现顺序，已合并重叠）。"""
    text = message or ""
    found: list[tuple[date, date, str]] = []
    work = text

    def take(pattern: str):
        nonlocal work
        m = re.search(pattern, work)
        if not m:
            return None
        work = work[:m.start()] + " " * (m.end() - m.start()) + work[m.end():]
        return m

    # 1) 明确日期：2026-11-15 / 2026/11/15 / 2026年11月15日 / 11月15日 / 11月15号
    for _ in range(4):
        m = take(r"(20\d{2})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})\s*[日号]?")
        if not m:
            break
        try:
            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            continue
        found.append((d, d, d.isoformat()))
    for _ in range(4):
        m = take(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]")
        if not m:
            break
        mo, day = int(m.group(1)), int(m.group(2))
        try:
            d = date(today.year, mo, day)
        except ValueError:
            continue
        if d > today:  # 说「12月1号」而今天更早 / 或指去年
            try:
                d = date(today.year - 1, mo, day)
            except ValueError:
                continue
        found.append((d, d, d.isoformat()))

    # 2) 年月：2026年11月 / 2026-11
    for _ in range(4):
        m = take(r"(20\d{2})\s*[-/年]\s*(\d{1,2})\s*月份?")
        if not m:
            break
        rng = _month_range(int(m.group(1)), int(m.group(2)), today)
        if rng:
            found.append((rng[0], rng[1], f"{m.group(1)}年{int(m.group(2))}月"))
    # 3) 月：11月 / 十一月份（排除已匹配的日期/年月）
    for _ in range(4):
        m = take(r"(?<!\d)(\d{1,2}|十[一二]?|[一二三四五六七八九])\s*月份?")
        if not m:
            break
        mo = _num_text(m.group(1))
        if mo is None:
            continue
        year = today.year
        rng = _month_range(year, mo, today)
        if rng is None:  # 说的是明年/未来的月？按去年算（更可能是回忆过去）
            rng = _month_range(year - 1, mo, today)
        if rng:
            found.append((rng[0], rng[1], f"{rng[0].year}年{mo}月"))
    # 4) 年：2025年 / 去年 / 今年
    m = take(r"(20\d{2})\s*年(?!\s*\d)")
    if m:
        y = int(m.group(1))
        s, e = date(y, 1, 1), date(y, 12, 31)
        if s <= today:
            found.append((s, min(e, today), f"{y}年"))

    # 5) 相对词（先匹配「上周三」这类具体星期，再匹配「上周」整体）
    m = take(r"上(?:个)?周([一二三四五六日天])")
    if m:
        wd = "一二三四五六日".find(m.group(1)) if m.group(1) != "天" else 6
        d = _week_start(today) - timedelta(days=7) + timedelta(days=wd)
        found.append((d, d, f"上周{m.group(1)}"))
    rel = [
        (r"大前天", -3, -3, "大前天"),
        (r"前天", -2, -2, "前天"),
        (r"昨天|昨日", -1, -1, "昨天"),
        (r"今天|今日", 0, 0, "今天"),
        (r"上上周", None, None, "上上周"),
        (r"上周|上个?星期|上星期", None, None, "上周"),
        (r"本周|这周|这个?星期|这星期", None, None, "本周"),
        (r"上上个?月|上个月|上月", None, None, "上个月"),
        (r"本个?月|这个月|本月", None, None, "本月"),
        (r"去年", None, None, "去年"),
        (r"今年|本年", None, None, "今年"),
    ]
    for pattern, lo, hi, label in rel:
        m = take(pattern)
        if not m:
            continue
        if lo is not None:
            found.append((today + timedelta(days=lo), today + timedelta(days=hi), label))
        elif label == "上周":
            ws = _week_start(today) - timedelta(days=7)
            found.append((ws, ws + timedelta(days=6), label))
        elif label == "上上周":
            ws = _week_start(today) - timedelta(days=14)
            found.append((ws, ws + timedelta(days=6), label))
        elif label == "本周":
            found.append((_week_start(today), today, label))
        elif label == "上个月":
            first = today.replace(day=1)
            last_prev = first - timedelta(days=1)
            found.append((last_prev.replace(day=1), last_prev, label))
        elif label == "本月":
            found.append((today.replace(day=1), today, label))
        elif label == "去年":
            found.append((date(today.year - 1, 1, 1), date(today.year - 1, 12, 31), label))
        elif label == "今年":
            found.append((date(today.year, 1, 1), today, label))

    # 6) 最近 N 天 / 周 / 个月
    for _ in range(2):
        m = take(r"(?:最近|近|过去)\s*(\d{1,3}|[一二两三四五六七八九十]+)\s*(天|日|周|个?星期|个?月)")
        if not m:
            break
        n = _num_text(m.group(1))
        unit = m.group(2)
        if not n:
            continue
        if "天" in unit or "日" in unit:
            start, label = today - timedelta(days=n - 1), f"最近{n}天"
        elif "周" in unit or "星期" in unit:
            start, label = today - timedelta(days=n * 7 - 1), f"最近{n}周"
        else:
            start, label = today - timedelta(days=n * 30 - 1), f"最近{n}个月"
        found.append((start, today, label))

    # 合并重叠/相邻区间（按起点排序）
    found.sort(key=lambda r: r[0])
    merged: list[tuple[date, date, str]] = []
    for s, e, label in found:
        if merged and s <= merged[-1][1] + timedelta(days=1):
            ps, pe, pl = merged[-1]
            merged[-1] = (ps, max(pe, e), pl if label in pl else f"{pl}、{label}")
        else:
            merged.append((s, e, label))
    return merged[:4]


def parse_query(message: str, today: date) -> dict | None:
    """判断是否数据查询并返回 {ranges:[{start,end,label}], all_time: bool, label: str}。"""
    text = (message or "").strip()
    if not text:
        return None
    ranges = parse_date_ranges(text, today)
    lower = text.lower()
    has_word = any(w in lower for w in _DATA_WORDS)
    all_time = any(w in text for w in _ALL_TIME_WORDS) and has_word
    if all_time and not ranges:
        return {"ranges": [], "all_time": True, "label": "全部历史记录"}
    if not ranges or not has_word:
        return None
    label = "、".join(r[2] for r in ranges)
    return {"ranges": [{"start": s.isoformat(), "end": e.isoformat(), "label": lb}
                       for s, e, lb in ranges],
            "all_time": all_time, "label": label}
