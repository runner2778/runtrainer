"""AI 教练升级（批 32）单元测试：训练刺激-恢复 / 今日决策引擎 / 运动员画像 /
提示词新块 / 教练接线（decision_snapshot、单调性个人校准）。"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

import pytest

from runtrainer.ai import prompt_builder
from runtrainer.ai.contracts import ChatOutput
from runtrainer.domain import athlete_model, stimulus
from runtrainer.domain import today_decision as td
from runtrainer.services import coach_service, plan_service
from runtrainer.utils import dates

TODAY = date(2026, 10, 3)


def _w(day_offset: int, kind: str, km: float, dur_min: float | None = None,
       **kw) -> dict:
    d = (TODAY + timedelta(days=day_offset)).isoformat()
    return {"id": abs(day_offset), "date": d, "kind": kind,
            "distance_km": km,
            "duration_min": dur_min if dur_min is not None else km * 6, **kw}


def _ts(day_offset: int) -> float:
    return datetime.combine(TODAY + timedelta(days=day_offset),
                            time(8, 0)).timestamp()


def _act(day_offset: int, pace_s: float = 300, hr: float = 141, **kw) -> dict:
    return {"id": abs(day_offset), "start_ts": _ts(day_offset),
            "avg_pace_s_km": pace_s, "avg_hr": hr, "max_hr": hr + 15,
            "duration_s": 40 * 60, "distance_m": 8000, "sport": "running",
            "has_samples": False, "structure_json": None, **kw}


def _h(day_offset: int, rhr: float | None = 50, hrv: float | None = 60,
        sleep_h: float | None = 7) -> dict:
    return {"date": (TODAY + timedelta(days=day_offset)).isoformat(),
            "resting_hr": rhr, "hrv_avg_ms": hrv,
            "sleep_duration_s": int(sleep_h * 3600) if sleep_h else None}


BASE_ROWS = [_h(-i) for i in range(14, 0, -1)]
QW = {"kind": "T", "distance_km": 10, "duration_min": 40,
      "date": TODAY.isoformat()}


# ---------------------------------------------------------------------------
# 训练刺激-恢复模型
# ---------------------------------------------------------------------------

class TestStimulus:
    def test_kind_costs(self):
        assert stimulus.stimulus_of(_w(0, "E", 10))["cost_au"] == 10.0
        assert stimulus.stimulus_of(_w(0, "T", 10))["cost_au"] == 25.0
        assert stimulus.stimulus_of(_w(0, "I", 5))["cost_au"] == 15.0
        assert stimulus.stimulus_of(_w(0, "R", 5))["cost_au"] == 17.5
        assert stimulus.stimulus_of(_w(0, "RACE", 10))["cost_au"] == 40.0
        # 力量课按次计费
        assert stimulus.stimulus_of(_w(0, "STRENGTH", 0, 40))["cost_au"] == 8.0
        # 未知课型按轻松跑处理（不臆造刺激）
        assert stimulus.stimulus_of(_w(0, "WTF", 5))["cost_au"] == 5.0

    def test_quality_and_stamina(self):
        assert stimulus.stimulus_of(_w(0, "I", 10))["quality"]
        assert not stimulus.stimulus_of(_w(0, "E", 10))["quality"]
        assert not stimulus.stimulus_of(_w(0, "RECOVERY", 6))["quality"]
        # 长距离耐力刺激：≥15km 或 ≥90 分钟
        assert stimulus.stimulus_of(_w(0, "E", 16, 96))["stamina_min"] > 0
        assert stimulus.stimulus_of(_w(0, "E", 10, 95))["stamina_min"] > 0
        assert stimulus.stimulus_of(_w(0, "E", 10, 60))["stamina_min"] == 0

    def test_acute_fatigue_decay(self):
        # 20km 阈值 = 50 AU，3 天前 → 半衰期 3 天 → 残留 25
        fat = stimulus.acute_fatigue([_w(-3, "T", 20)], TODAY)
        assert fat["residual_au"] == pytest.approx(25.0, abs=0.2)
        assert fat["n"] == 1
        # 未来的课不计入「已发生」的疲劳
        fat2 = stimulus.acute_fatigue([_w(0, "T", 20), _w(1, "T", 20)], TODAY)
        assert fat2["n"] == 1

    def test_fatigue_forecast(self):
        fc = stimulus.fatigue_forecast([_w(0, "T", 10)], TODAY, days=3)
        assert fc[0]["date"] == (TODAY + timedelta(days=1)).isoformat()
        assert fc[0]["residual_au"] == pytest.approx(25 * 0.5 ** (1 / 3), abs=0.2)
        assert fc[2]["residual_au"] < fc[0]["residual_au"]  # 随时间衰减

    def test_quality_baseline_needs_samples(self):
        # 质量课 <3 节 → None（调用方回退群体上限）
        assert stimulus.quality_baseline([_w(-1, "E", 8), _w(-2, "T", 8)],
                                         TODAY) is None
        q = [_w(-5, "T", 10), _w(-10, "I", 8), _w(-15, "T", 12)]
        base = stimulus.quality_baseline(q + [_w(-1, "E", 10)], TODAY)
        assert base and base["n"] == 3
        assert base["median_au"] >= 0

    def test_quality_flags_personal_calibration(self):
        # 个人基线中位 20 → 上限 max(25, 27) = 27；
        # 昨天 30km 阈值（75 AU）在 +2 天残留 37.5 > 27 → 提示偏紧
        ws = [_w(-1, "T", 30), _w(2, "T", 10)]
        flags = stimulus.quality_day_flags(ws, TODAY, baseline={"n": 10, "median_au": 20.0})
        by_date = {f["date"]: f for f in flags}
        assert by_date[(TODAY + timedelta(days=2)).isoformat()]["flag"] == "fatigued"
        # 个人基线上限抬到 99 时同一残留不算偏紧（真实库校准后的形态）
        flags2 = stimulus.quality_day_flags(ws, TODAY, baseline={"n": 10, "median_au": 74.0})
        assert all(f["flag"] == "ok" for f in flags2)

    def test_quality_flags_taper(self):
        # 赛前 14 天内：质量课按课表执行，不提示课前疲劳
        ws = [_w(-1, "T", 30), _w(2, "T", 10)]
        flags = stimulus.quality_day_flags(ws, TODAY,
                                           race_date=TODAY + timedelta(days=10))
        assert all(f["flag"] == "taper" for f in flags)

    def test_week_balance(self):
        ws = [_w(-2, "T", 8), _w(-1, "E", 10)]
        wb = stimulus.week_balance(ws, goal_label="半马",
                                   week_start=TODAY - timedelta(days=2), today=TODAY)
        assert not wb["ok"]
        assert any("长距离耐力" in m for m in wb["missing"])
        ws2 = [_w(-2, "T", 8), _w(-1, "E", 16, 96)]
        wb2 = stimulus.week_balance(ws2, goal_label="半马",
                                    week_start=TODAY - timedelta(days=2), today=TODAY)
        assert wb2["ok"]

    def test_describe_stimulus(self):
        txt = stimulus.describe_stimulus(_w(0, "T", 10, 40))
        assert "阈值刺激" in txt and "AU" in txt


# ---------------------------------------------------------------------------
# 今日决策引擎
# ---------------------------------------------------------------------------

class TestTodayDecision:
    def test_execute_when_clean(self):
        d = td.decide(QW, None, BASE_ROWS, {}, None, TODAY)
        assert d["verdict"] == "execute" and d["score"] == 0

    def test_hrv_low_caution(self):
        d = td.decide(QW, _h(0, 50, 40, 7), BASE_ROWS, {}, None, TODAY)
        assert d["verdict"] == "execute_caution" and d["score"] == 1
        assert any("HRV" in s["name"] for s in d["signals"])

    def test_rhr_high_reduce(self):
        d = td.decide(QW, _h(0, 56, 60, 7), BASE_ROWS, {}, None, TODAY)
        assert d["verdict"] == "reduce" and d["score"] == 2

    def test_sleep_short_caution(self):
        d = td.decide(QW, _h(0, 50, 60, 4), BASE_ROWS, {}, None, TODAY)
        assert d["verdict"] == "execute_caution"
        assert any("睡眠" in s["name"] for s in d["signals"])

    def test_stacked_signals_easy_or_rest(self):
        d = td.decide(QW, _h(0, 56, 60, 4), BASE_ROWS, {}, None, TODAY)
        assert d["verdict"] == "easy_or_rest" and d["score"] >= 3

    def test_rhr_trend_hard_rest(self):
        rows = [_h(-4, 48, 60), _h(-3, 52, 60), _h(-2, 55, 60), _h(-1, 58, 60)]
        d = td.decide(QW, None, rows, {}, None, TODAY)
        assert d["verdict"] == "rest"
        assert d["score"] >= td.INJURY_PENALTY
        assert any("伤病指征" in s["name"] for s in d["signals"])

    def test_hrv_trend_yellow_not_rest(self):
        # HRV 3 天连降 ≥15ms：黄色信号（+2），不是硬性休息（手表噪声大）
        rows = [_h(-4, 50, 80), _h(-3, 50, 75), _h(-2, 50, 70), _h(-1, 50, 60)]
        d = td.decide(QW, None, rows, {}, None, TODAY)
        assert d["verdict"] == "reduce"
        assert any("HRV 连续下降" in s["name"] for s in d["signals"])

    def test_hrv_trend_small_drop_ignored(self):
        rows = [_h(-4, 50, 80), _h(-3, 50, 78), _h(-2, 50, 76), _h(-1, 50, 75)]
        d = td.decide(QW, None, rows, {}, None, TODAY)
        assert d["verdict"] == "execute"

    def test_monotony_population_threshold(self):
        d = td.decide(QW, None, BASE_ROWS, {"monotony": 2.5}, None, TODAY)
        assert d["verdict"] == "execute_caution"

    def test_monotony_personal_calibration(self):
        # 群体阈值对高密度课表常年超限：个人 P90 4.8 时，3.0 是本人正常水平
        d = td.decide(QW, None, BASE_ROWS,
                      {"monotony": 3.0, "monotony_p90": 4.8}, None, TODAY)
        assert d["verdict"] == "execute"
        assert not any("单调性" in s["name"] for s in d["signals"])
        d2 = td.decide(QW, None, BASE_ROWS,
                       {"monotony": 5.2, "monotony_p90": 4.8}, None, TODAY)
        assert any("单调性" in s["name"] for s in d2["signals"])

    def test_taper_suppresses_load_signals(self):
        recent = {"acwr": {"ratio": 2.0}, "monotony": 3.0,
                  "consecutive_days": 20}
        d = td.decide(QW, None, BASE_ROWS, recent, 10, TODAY)
        assert d["verdict"] == "execute"
        assert any("减量期" in s["name"] for s in d["signals"])

    def test_yesterday_hard_and_consecutive(self):
        d = td.decide(QW, None, BASE_ROWS, {"yesterday_hard": True}, None, TODAY)
        assert d["verdict"] == "reduce"
        d2 = td.decide(QW, None, BASE_ROWS, {"consecutive_days": 12}, None, TODAY)
        assert d2["verdict"] == "execute_caution"
        # 轻松课日不计连续天数罚分（轻松跑本身就是恢复）
        easy = {"kind": "E", "distance_km": 8, "duration_min": 45,
                "date": TODAY.isoformat()}
        d3 = td.decide(easy, None, BASE_ROWS, {"consecutive_days": 12}, None, TODAY)
        assert d3["verdict"] == "execute"

    def test_acwr_quality_vs_easy_day(self):
        recent = {"acwr": {"ratio": 1.6, "acute_km": 80, "chronic_km": 50}}
        d = td.decide(QW, None, BASE_ROWS, recent, None, TODAY)
        assert d["verdict"] == "reduce"
        easy = {"kind": "E", "distance_km": 8, "duration_min": 45,
                "date": TODAY.isoformat()}
        d2 = td.decide(easy, None, BASE_ROWS, recent, None, TODAY)
        assert d2["verdict"] == "execute"
        assert any("轻松课" in s["name"] for s in d2["signals"])

    def test_rest_day_no_mechanical_makeup(self):
        d = td.decide(None, None, BASE_ROWS, {}, None, TODAY)
        assert d["verdict"] == "rest_day"
        assert "机械" in d["note"]


# ---------------------------------------------------------------------------
# 运动员画像
# ---------------------------------------------------------------------------

class TestAthleteModel:
    def test_pace_bin(self):
        assert athlete_model._pace_bin(299) == 280
        assert athlete_model._pace_bin(300) == 300
        assert athlete_model._pace_bin(321) == 320

    def test_expected_hr(self):
        model = {"pace_hr": {"bins": {"300": {"mean": 141.0, "n": 60,
                                               "std": 9.0}}}}
        exp = athlete_model.expected_hr(model, 305)
        assert exp == {"hr": 141.0, "n": 60, "std": 9.0}
        assert athlete_model.expected_hr(model, None) is None
        assert athlete_model.expected_hr(model, 200) is None

    def test_build_and_describe_minimal(self):
        acts = [_act(-i) for i in range(1, 4)]  # 3 次同配速 → 1 个档位
        model = athlete_model.build(acts, [], [], lambda aid: [], {}, TODAY)
        lines = athlete_model.describe(model)
        assert any("5:00/km" in l and "n=3" in l for l in lines)
        # 空模型 → 数据不足，不装精确
        assert "数据不足" in athlete_model.describe({})[0]

    def test_split_negative_split(self):
        def samples(aid):
            rows = []
            for i in range(90):
                speed = 3.0 if i < 30 else (3.2 if i >= 60 else 3.1)
                rows.append({"t_offset_s": i * 10, "speed_mps": speed,
                             "hr": 140 + i % 3})
            return rows
        act = _act(-1, has_samples=True, duration_s=30 * 60 + 10)
        sp = athlete_model._split([act], samples, TODAY)
        assert sp["n"] == 1
        assert sp["median_ratio"] < 0.95
        assert "后程快" in sp["style"]

    def test_drift_positive(self):
        def samples(aid):
            return [{"t_offset_s": i * 10,
                     "hr": 140.0 if i < 60 else 150.0} for i in range(120)]
        acts = [_act(-i, has_samples=True, duration_s=40 * 60)
                for i in range(1, 4)]
        dr = athlete_model._drift(acts, samples, TODAY)
        assert dr["n"] == 3
        assert dr["median_bpm"] == pytest.approx(10.0, abs=0.5)
        assert dr["by_duration"]["40-60"]["median"] == pytest.approx(10.0, abs=0.5)

    def test_describe_handles_open_ended_duration_bucket(self):
        # 真实故障：90 分钟以上的桶标签是「90+」，describe 里 int("90+") 直接崩，
        # 教练页/快照/自动分析全线报错
        model = {"drift": {"n": 2, "median_bpm": 8.0, "by_duration": {
            "90+": {"median": 8.0, "n": 2},
            "40-60": {"median": 6.0, "n": 2},
        }}}
        lines = athlete_model.describe(model)
        seg = next(l for l in lines if "心率漂移" in l)
        assert seg.index("40-60") < seg.index("90+")


# ---------------------------------------------------------------------------
# 提示词新块
# ---------------------------------------------------------------------------

class TestPromptBlocks:
    def _ctx(self) -> dict:
        return {
            "today": TODAY.isoformat(),
            "athlete": {"schedule_note": "周三晚有课，不安排强度课"},
            "athlete_model_lines": ["配速 5:00/km 心率基线 141±9 bpm（n=60）"],
            "today_decision": {
                "verdict": "reduce", "verdict_label": "降低强度或减量",
                "score": 2, "note": "疲劳信号明显",
                "signals": [{"name": "静息心率偏高", "penalty": 2,
                             "evidence": "今日 RHR 45 ≥ 基线 39+5"}]},
            "today_workout": _w(0, "T", 10, 40),
            "stimulus": {"fatigue": {"n": 1, "residual_au": 30.0,
                                     "top": [{"date": TODAY.isoformat(),
                                              "kind": "T", "residual": 30.0}]},
                         "quality_flags": [], "week_balance": {"ok": True,
                                                              "week_au": 30.0}},
            "miss_events": [{"date": "2026-10-01", "kind": "E",
                             "event": "missed", "planned_km": 8.0}],
        }

    def test_new_blocks_present(self):
        text = "\n".join(prompt_builder._context_blocks(self._ctx()))
        assert "【运动员长期画像" in text
        assert "生活约束备注" in text and "周三晚有课" in text
        assert "【今日决策支持（本地计算）】" in text
        assert "降低强度或减量" in text and "罚分 2" in text
        assert "【训练刺激与恢复剖面】" in text and "阈值刺激" in text
        assert "【漏训与偏差事件（近 7 天，本地判定）】" in text
        assert "不机械补课" in text

    def test_missing_data_blocks_graceful(self):
        text = "\n".join(prompt_builder._context_blocks({"today": TODAY.isoformat()}))
        assert "（画像数据不足）" in text
        assert "（今日决策数据不足）" in text
        assert "（近 7 天无漏训/少跑/多跑事件）" in text

    def test_sync_analysis_personal_expectation(self):
        ctx = {"today": TODAY.isoformat(),
               "athlete_model": {"pace_hr": {"bins": {"300": {
                   "mean": 141.0, "n": 60, "std": 9.0}}}}}
        acts = [{"start_ts": _ts(-1), "name": "轻松跑", "avg_pace_s_km": 305,
                 "avg_hr": 130.0}]
        p = prompt_builder.build_sync_analysis(ctx, acts)
        assert "个人基线 141±9 bpm" in p["user"]
        assert "偏低（同配速进步信号）" in p["user"]


# ---------------------------------------------------------------------------
# 教练接线
# ---------------------------------------------------------------------------

@pytest.fixture()
def plan_fixture(monkeypatch):
    # 该组用例基于固定的 TODAY=2026-10-03 构造；不钉住日期时，随着真实日期推移
    # 比赛日会进入 2 周内，课表生成器校验失败（此前 3 个用例因此随时间报错）
    monkeypatch.setattr("runtrainer.utils.dates.today", lambda: TODAY)
    race = TODAY + timedelta(days=84)
    payload = plan_service.create_goal_and_plan({
        "goal": {"distance_m": 21097, "race_date": race.isoformat(),
                 "target_seconds": None, "vdot": 45.0, "name": "半马"},
        "plan": {"base_weekly_km": 40.0},
    })
    from runtrainer.db.repos import plan_repo
    return plan_repo.get_plan(payload["plan_id"])


def _quality_day(plan_fixture, monkeypatch):
    from runtrainer.db.repos import plan_repo
    ws = plan_repo.get_workouts(plan_fixture["id"])
    for w in ws:
        if w["kind"] in ("T", "I") and 2 <= int(w["week_index"]) <= 8:
            d = date.fromisoformat(w["date"])
            monkeypatch.setattr("runtrainer.utils.dates.today", lambda: d)
            return d, w
    raise RuntimeError("计划中未找到强度课")


class TestCoachWiring:
    def test_monotony_p90(self):
        sessions = []
        for i in range(30):
            sessions.append({"date": (TODAY - timedelta(days=i)).isoformat(),
                             "distance_km": 8 + (i % 5) * 2,
                             "duration_min": 60, "sport": "running"})
        p90 = coach_service._monotony_p90(sessions, TODAY)
        assert p90 is not None and p90 >= 0
        # 样本不足 → None（回退群体阈值）
        assert coach_service._monotony_p90(sessions[:5], TODAY) is None

    def test_decision_snapshot_on_quality_day(self, plan_fixture, monkeypatch):
        d, _ = _quality_day(plan_fixture, monkeypatch)
        ds = coach_service.decision_snapshot(d)
        assert ds is not None
        dec = ds["decision"]
        assert dec["date"] == d.isoformat()
        assert dec["quality_today"] is True
        # 无任何健康/负荷信号 → 按课表执行
        assert dec["verdict"] == "execute"
        # 画像模型在空库上也能建（全特征带 n，不炸）
        assert ds["model"]["pace_hr"]["bins"] == {}

    def test_get_snapshot_payload(self, plan_fixture, monkeypatch):
        d, _ = _quality_day(plan_fixture, monkeypatch)
        snap = coach_service.get_snapshot()
        assert snap["has_active_plan"] is True
        assert snap["today"] == d.isoformat()
        assert snap["today_decision"]["verdict"] == "execute"
        assert isinstance(snap["athlete_model_lines"], list)
        assert snap["schedule_note"] == ""

    def test_get_plan_progress_carries_decision(self, plan_fixture, monkeypatch):
        d, _ = _quality_day(plan_fixture, monkeypatch)
        from runtrainer.api.bridge import Api
        r = Api().get_plan_progress()
        assert r["ok"] is True
        dec = r["data"]["today_decision"]
        assert dec["date"] == d.isoformat()
        assert dec["verdict"] in td.VERDICT_LABELS


# ---------------------------------------------------------------------------
# 聊天质量门控（2026-10 教练拟人化增强）
# ---------------------------------------------------------------------------

class TestChatGuard:
    """真实对话暴露的三类硬伤：数字方向说反、无视质疑、无调整却挂批准话术。"""

    def test_contradiction_catches_real_bug(self):
        # 真实病句：64.6 明明大于 36.1，却写「远低于」
        bad = "本周实际跑量 64.6km 远低于计划 36.1km，需要补量。"
        assert coach_service._reply_contradiction(bad) == "64.6km 远低于计划 36.1km"

    def test_contradiction_accepts_correct_direction(self):
        ok = ("本周实际跑量 30.5km 低于计划 40km；上周实际 45km 高于计划 42km；"
              "昨晚睡眠 5.7 小时，低于目标 8 小时。")
        assert coach_service._reply_contradiction(ok) is None

    def test_contradiction_ignores_pace_and_mixed_units(self):
        # 配速是「数字越小越快」，不属于本规则的比较对象；单位不同不比较
        txt = "配速 4:27/km 比计划 4:48/km 快；实际 12km 低于计划 60 分钟。"
        assert coach_service._reply_contradiction(txt) is None

    def test_strip_approval_line_only_when_no_adjustments(self):
        r = "今天力量课强度不大，注意动作标准。\n\n请确认后点批准生效"
        assert coach_service._strip_approval_line(r) == "今天力量课强度不大，注意动作标准。"
        assert coach_service._strip_approval_line("就这样跑，加油！") == "就这样跑，加油！"

    def test_ask_standard(self):
        assert coach_service._ask_standard("半马二级是什么水平")
        assert coach_service._ask_standard("大众选手等级标准怎么算")
        assert coach_service._ask_standard("国家纪录是多少")
        assert not coach_service._ask_standard("今天适合跑间歇吗")
        assert not coach_service._ask_standard("我现在的 VDOT 是多少")

    def test_time_to_seconds(self):
        t = coach_service._time_to_seconds
        assert t("1:17:30") == 4650
        assert t("1小时17分") == 4620
        assert t("1：17：30") == 4650
        assert t("77分") is None or t("77分") == 4620
        # 裸「分:秒」按成绩口径读成时:分（4:30 即 4 小时 30 分）——这条只服务标准值比对
        assert t("4:30") == 16200
        assert t("abc") is None

    def test_standard_claim_detection(self):
        refs = prompt_builder.level_standard_times()
        assert "1:17:30" in refs
        # 实测复现的两次编造：括号式与系词式
        assert coach_service._standard_claim("距离半马二级（1小时20分）还差一些", refs)
        assert coach_service._standard_claim("半马二级是 1:30，你已达标", refs)
        # 训练者本人提供的标准表里的数值，引用不算编造（含四舍五入到分钟）
        assert coach_service._standard_claim("半马二级是 1:17:30", refs) is None
        assert coach_service._standard_claim("半马二级（1小时17分）", refs) is None
        # 转述训练者给的值、以及有据可查的自身纪录，都不算编造
        assert coach_service._standard_claim("按你说的二级 1:17，你其实已经达到了", refs) is None
        assert coach_service._standard_claim("你的 10K 纪录是 35:38", refs) is None
        assert coach_service._standard_claim("今天跑 12km，配速 4:30", refs) is None

    def test_standard_claim_catches_wrong_level_pairing(self):
        refs = prompt_builder.level_standard_times()
        # 实测复现：数值取自表里的一级，却挂在二级头上
        assert coach_service._standard_claim("半马二级（一级运动员）是 1:11:30", refs)
        # 实测复现的原句式（被质疑后重新核对时又写了一遍）
        assert coach_service._standard_claim("我核对了一下：半马二级的标准是 1:30。", refs)
        # 原样复述自己上一条（句首有「我刚才说」）→ 引述，不算新断言
        assert coach_service._standard_claim(
            "我刚才说冲击半马二级（1:30以内）理论上可行，但难度很大。", refs) is None
        # 正确的等级/数值配对全部放行
        assert coach_service._standard_claim("半马一级运动员是 1:11:30，二级是 1:17:30", refs) is None
        assert coach_service._standard_claim("半马二级运动员是 1小时17分30秒", refs) is None
        assert coach_service._standard_claim("国际级运动健将是 1:02:50", refs) is None

    def test_nudge_standard_claim_gate(self):
        out = ChatOutput(reply="你现在的半马成绩约 1:25，距离半马二级（1小时20分）还差 5 分钟。")
        n = coach_service._chat_answer_nudge("半马二级是什么水平", out)
        assert n and "标准成绩" in n
        # 引用训练者提供的标准表 → 不拦
        ok = ChatOutput(reply="半马二级是 1:17:30，你现在的 1:25 还差 7 分半。")
        assert coach_service._chat_answer_nudge("半马二级是什么水平", ok) is None
        # 有联网检索结果时不拦（可以引用检索到的数值）
        assert coach_service._chat_answer_nudge("半马二级是什么水平", out, web=True) is None
        # 问的不是标准问题时，同一句话不触发本门控
        n2 = coach_service._chat_answer_nudge("我今天跑得怎么样", out)
        assert not (n2 and "标准成绩" in n2)

    def test_nudge_challenge_gate(self):
        out = ChatOutput(reply="今天建议跑 10×400m 间歇，配速 3:07。")
        n = coach_service._chat_answer_nudge("你在乱说啥", out)
        assert n and "质疑" in n
        # 已在复述+核对+表态 → 放行
        out2 = ChatOutput(reply="我刚才说半马二级是 1:30，是我记错了，正确的是你给的那个值。")
        assert coach_service._chat_answer_nudge("你在乱说啥", out2) is None

    def test_standard_claim_fires_on_challenge(self):
        # 实测复现：被质疑后重新核对，又把同一个错值当结论重复一遍
        out = ChatOutput(reply="我刚才说：距离二级还有约 14 分钟的差距。我核对了一下："
                               "半马二级的标准是 1:30。1:16 比 1:30 快，是你已经超过了。")
        n = coach_service._chat_answer_nudge("你在乱说啥", out)
        assert n and "标准成绩" in n
        # 复述旧错并当场更正 → 不算断言，放行
        quoted = ChatOutput(reply="我刚才说半马二级（1:30以内），是我记错了，正确的是 1:17:30。")
        assert coach_service._chat_answer_nudge("你在乱说啥", quoted) is None

    def test_is_greeting(self):
        assert coach_service._is_greeting("你好")
        assert coach_service._is_greeting("您好！")
        assert coach_service._is_greeting("Hi")
        assert not coach_service._is_greeting("你好，帮我看看今天该跑什么")
        assert not coach_service._is_greeting("今天跑吗")

    def test_nudge_greeting_gate(self):
        dump = ChatOutput(reply="你好！" + "今天跑了两次，明天力量训练。周三长距离 16km。" * 8)
        n = coach_service._chat_answer_nudge("你好", dump)
        assert n and "打了个招呼" in n
        short = ChatOutput(reply="你好，今天状态不错，明天是力量课，记得去练。")
        assert coach_service._chat_answer_nudge("你好", short) is None

    def test_standard_table_injected_when_history_mentions_it(self):
        # 被质疑时要摆出标准表，否则重新核对又一次凭记忆编
        hist = [{"role": "coach", "content": "半马二级（1:30以内）理论上可行", "kind": "chat"}]
        p = prompt_builder.build_chat(
            {"today": "2026-10-14", "user_note": "你在乱说啥", "ask_standard": False}, hist)
        assert "【等级标准参考" in p["user"] and "1:17:30" in p["user"]
        # 聊天记录里没提标准就不注入
        p2 = prompt_builder.build_chat(
            {"today": "2026-10-14", "user_note": "你好", "ask_standard": False},
            [{"role": "coach", "content": "明天休息，早点睡。", "kind": "chat"}])
        assert "【等级标准参考" not in p2["user"]

    def test_nudge_contradiction_gate(self):
        out = ChatOutput(reply="本周实际跑量 64.6km 远低于计划 36.1km。")
        n = coach_service._chat_answer_nudge("我这周跑得怎么样", out)
        assert n and "方向相反" in n

    def test_nudge_merges_multiple_gates(self):
        out = ChatOutput(reply="你的半马水平大概能跑到 1:16 吧。", user_requested=False,
                         adjustments=[])
        n = coach_service._chat_answer_nudge("你确定吗？我想把明天的课改成轻松跑", out)
        assert n and "质疑" in n and "调整课表" in n

    def test_prompt_has_no_boss_metaphor(self):
        p = prompt_builder.CHAT_SYSTEM_PROMPT
        assert "训练者是老板" not in p
        assert "不用老板、兄弟" in p
        assert "事实纪律" in p and "核对方向" in p and "零基础" in p

    def test_standard_table_injected_when_asked(self):
        ctx = {"today": "2026-10-14", "user_note": "半马二级是什么水平",
               "ask_standard": True}
        p = prompt_builder.build_chat(ctx, [])
        assert "【等级标准参考" in p["user"]
        assert "1:17:30" in p["user"]
        assert "记不准" in p["user"]
        # 有联网结果时走引用路线，不再塞本地标准表
        p2 = prompt_builder.build_chat(ctx, [],
                                       web=[{"title": "x", "link": "y", "content": "z"}])
        assert "【等级标准参考" not in p2["user"]
        # 没问标准的问题不注入这张表（省 token）
        p3 = prompt_builder.build_chat(
            {"today": "2026-10-14", "user_note": "今天该跑什么", "ask_standard": False},
            [])
        assert "【等级标准参考" not in p3["user"]
