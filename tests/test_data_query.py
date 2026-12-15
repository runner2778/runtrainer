"""按需数据检索（教练「读运动数据」工具）的日期范围解析。"""
from __future__ import annotations

from datetime import date

from runtrainer.domain.data_query import parse_date_ranges, parse_query

TODAY = date(2026, 12, 15)  # 周二


def _one(msg):
    q = parse_query(msg, TODAY)
    assert q is not None, msg
    return q


def test_named_month():
    q = _one("我11月跑了多少公里")
    r = q["ranges"][0]
    assert r["start"] == "2026-11-01" and r["end"] == "2026-11-30"
    assert "11月" in q["label"]


def test_year_month_explicit():
    q = _one("看看2025年3月的训练数据")
    r = q["ranges"][0]
    assert r["start"] == "2025-03-01" and r["end"] == "2025-03-31"


def test_explicit_dates():
    q = _one("2026-10-11 那场比赛的成绩怎么样")
    assert q["ranges"][0] == {"start": "2026-10-11", "end": "2026-10-11", "label": "2026-10-11"}
    q2 = _one("10月11号那次跑的数据")
    assert q2["ranges"][0]["start"] == "2026-10-11"
    assert q2["ranges"][0]["end"] == "2026-10-11"


def test_last_week_and_weekday():
    q = _one("上周跑量多少")
    r = q["ranges"][0]
    assert r["start"] == "2026-12-07" and r["end"] == "2026-12-13"
    q2 = _one("上周三那次跑")
    r2 = q2["ranges"][0]
    assert r2["start"] == "2026-12-09" and r2["end"] == "2026-12-09"


def test_this_month_last_month_and_relative():
    assert _one("这个月跑了多少公里")["ranges"][0]["start"] == "2026-12-01"
    assert _one("这个月跑了多少公里")["ranges"][0]["end"] == "2026-12-15"
    lm = _one("上个月训练情况")["ranges"][0]
    assert lm["start"] == "2026-11-01" and lm["end"] == "2026-11-30"
    d = _one("最近30天的睡眠和HRV数据")["ranges"][0]
    assert d["start"] == "2026-11-16" and d["end"] == "2026-12-15"
    assert _one("昨天那次跑配速")["ranges"][0]["start"] == "2026-12-14"


def test_all_time_query():
    q = _one("我总共跑了多少公里")
    assert q["all_time"] is True and q["ranges"] == []


def test_non_query_messages_return_none():
    assert parse_query("你好", TODAY) is None
    assert parse_query("今天感觉有点累，想休息", TODAY) is None
    assert parse_query("", TODAY) is None
    assert parse_date_ranges("没有日期的普通句子", TODAY) == []


def test_future_month_falls_back_to_last_year():
    q = _one("3月的跑量")
    r = q["ranges"][0]
    assert r["start"] == "2026-03-01"  # 今年 3 月已过去
    q2 = _one("12月20号那次跑")
    # 12-20 还没到 → 视为去年
    assert q2["ranges"][0]["start"] == "2025-12-20"
