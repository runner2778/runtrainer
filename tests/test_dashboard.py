"""仪表盘聚合服务（dashboard_service.get_dashboard + bridge.get_dashboard）。"""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from runtrainer.api.bridge import Api
from runtrainer.db.repos import (activity_repo, chat_repo, health_repo, kv_repo,
                                 plan_repo, sync_repo)
from runtrainer.services import dashboard_service, plan_service
from runtrainer.utils import dates

REAL_TODAY = dates.today()


@pytest.fixture()
def plan():
    """生成一个 12 周半马计划（从明天起），返回 (plan, workouts)。"""
    race = REAL_TODAY + timedelta(days=84)
    payload = plan_service.create_goal_and_plan({
        "goal": {"distance_m": 21097, "race_date": race.isoformat(),
                 "target_seconds": None, "vdot": 45.0, "name": "半马"},
        "plan": {"base_weekly_km": 40.0},
    })
    p = plan_repo.get_plan(payload["plan_id"])
    return p, plan_repo.get_workouts(p["id"])


def _patch_today(monkeypatch, d):
    monkeypatch.setattr("runtrainer.utils.dates.today", lambda: d)


def _insert_activity(day, km: float, external_id: str) -> None:
    activity_repo.upsert_activity({
        "source": "garmin", "external_id": external_id, "file_path": None,
        "name": "晨跑", "sport": "跑步",
        "start_ts": dates.date_to_ts(day) + 18 * 3600, "tz_offset_min": 0,
        "duration_s": int(km * 330), "distance_m": km * 1000,
        "avg_pace_s_km": 330.0, "avg_hr": 150.0, "laps_json": None,
        "has_samples": 0,
    })


def _insert_health(day, **fields) -> None:
    health_repo.upsert_daily_health(day.isoformat(), fields)


def test_empty_db_no_plan(monkeypatch):
    d = dashboard_service.get_dashboard()
    assert d["has_plan"] is False
    assert d["readiness"]["status"] == "unknown"
    assert d["readiness"]["note"]  # 引导同步 Garmin
    assert len(d["weekly_series"]) == 8
    assert all(w["done_km"] == 0 and w["planned_km"] == 0 for w in d["weekly_series"])
    assert d["week_load"] is None and d["race"] is None and d["kpis"] is None
    assert d["today_workouts"] == []
    assert d["coach"]["advice"] is None and d["coach"]["last_chat"] is None
    assert d["sync"]["last_sync_ts"] is None


def test_with_plan_and_data(monkeypatch, plan):
    p, ws = plan
    # 取计划内一个真实课日（有跑量的课）作为「今天」
    # 取计划开始之后的一个真实课日（真实星期对齐后计划首日也可能就是训练日，进度需 >0）
    run_day = next(w for w in ws
                   if (w.get("distance_km") or 0) > 0 and w["date"] > p["start_date"])
    today = dates.date.fromisoformat(run_day["date"])
    _patch_today(monkeypatch, today)

    _insert_health(today, sleep_score=85, hrv_avg_ms=62.0, hrv_status="balanced",
                   resting_hr=52, sleep_duration_s=8 * 3600)
    _insert_health(today - timedelta(days=1), sleep_score=70, hrv_avg_ms=55.0,
                   hrv_status="unbalanced", resting_hr=54)
    _insert_activity(today, 8.0, "act-today")
    _insert_activity(today - timedelta(days=3), 6.0, "act-3d")
    _insert_activity(today - timedelta(days=14), 10.0, "act-14d")
    chat_repo.create_message("coach", "今天状态不错，按计划执行！")
    sync_repo.set_sync_state("garmin", meta={"last_stats": {"activities": 1}})

    d = dashboard_service.get_dashboard()
    assert d["has_plan"] is True
    # 比赛倒计时
    assert d["race"]["days_left"] > 0
    assert d["race"]["name"] == "半马"
    assert 0 < d["race"]["progress_pct"] < 100
    # 恢复度：三指标全 good → good；日期为今天
    assert d["readiness"]["status"] == "good"
    assert d["readiness"]["date"] == today.isoformat()
    assert [i["key"] for i in d["readiness"]["items"]] == ["sleep", "hrv", "resting_hr"]
    # 本周负荷：按周一~周日窗口算期望（today-3d 是否同周取决于今天是周几）。
    # 实际侧只认跑步；% 是「计划日覆盖」：计划行逐日按 min(计划量, 当日跑量)
    # 配对封顶，计划外的自由跑不撑执行率 → pct ≤ 100
    ws = today - timedelta(days=today.weekday())
    runs = [(today, 8.0), (today - timedelta(days=3), 6.0)]
    same_week_km = sum(km for day, km in runs if ws <= day <= ws + timedelta(days=6))
    assert d["week_load"]["done_km"] == round(same_week_km, 1)
    week_rows = [w for w in plan_repo.get_workouts(p["id"])
                 if ws.isoformat() <= w["date"] <= (ws + timedelta(days=6)).isoformat()
                 and (w.get("distance_km") or 0) > 0]
    run_by_day = {day.isoformat(): km for day, km in runs}
    cov_exp = sum(min((w.get("distance_km") or 0), run_by_day.get(w["date"], 0.0))
                  for w in week_rows)
    # 与服务端同两步舍入：ratio 先 round 3 位再 *100 round
    pct_exp = round(round(cov_exp / sum(w["distance_km"] for w in week_rows), 3) * 100)
    assert d["week_load"]["planned_km"] > 0
    assert d["week_load"]["pct"] == pct_exp
    assert 0 <= d["week_load"]["pct"] <= 100
    assert d["week_load"]["covered_km"] == round(cov_exp, 1)
    assert d["week_load"]["done_plan"] >= 1  # run_day 8km 自动判定为已执行
    # 今日训练：今天有课且当天跑量已自动匹配完成
    assert d["today_workouts"], "今天应有一节计划课"
    assert d["today_workouts"][0]["kind"] == run_day["kind"]
    assert d["today_workouts"][0]["auto_done"] is True
    # KPI：ACWR 存在（今天+3 天前急性 vs 含 14 天前慢性）；执行覆盖已算且 ≤100%
    assert d["kpis"]["acwr"] is not None
    c7 = d["kpis"]["compliance_7d"]
    assert c7["planned_km"] > 0 and c7["ratio"] is not None
    assert 0 < c7["ratio"] <= 1 and c7["covered_days"] >= 1
    assert c7["planned_days"] >= c7["covered_days"]
    # 周序列：与服务同款的周桶公式算期望，逐桶核对；本周带覆盖比，前期周无计划
    start = ws - timedelta(days=7 * 7)
    expected = {7: 8.0}
    for day, km in [(today - timedelta(days=3), 6.0), (today - timedelta(days=14), 10.0)]:
        b = (day - start).days // 7
        expected[b] = expected.get(b, 0) + km
    assert d["weekly_series"][-1]["current"] is True
    assert d["weekly_series"][-1]["coverage"] is not None
    assert d["weekly_series"][-1]["coverage"] <= 1
    for b, km in expected.items():
        assert d["weekly_series"][b]["done_km"] == round(km, 1)
    # 健康趋势与教练/同步块
    assert len(d["health_trend"]) == 2
    assert d["health_trend"][-1]["hrv"] == 62.0
    assert d["coach"]["last_chat"]["role"] == "coach"
    assert "状态不错" in d["coach"]["last_chat"]["content"]
    assert d["sync"]["last_stats"]["activities"] == 1
    assert d["sync"]["last_sync_ts"] is not None


def test_readiness_worst_item_wins(monkeypatch, plan):
    today = REAL_TODAY + timedelta(days=1)
    _patch_today(monkeypatch, today)
    # 睡眠好但 HRV 偏低 → 合成 low（取最差项）
    _insert_health(REAL_TODAY, sleep_score=90, hrv_avg_ms=30.0, hrv_status="low",
                   resting_hr=55)
    d = dashboard_service.get_dashboard()
    assert d["readiness"]["status"] == "low"
    assert d["readiness"]["label"] == "需要恢复"
    # 无 HRV 只有睡眠 → 按评分定（今天单独一行，不受昨天低 HRV 影响）
    _insert_health(today, sleep_score=50)
    d = dashboard_service.get_dashboard()
    assert d["readiness"]["status"] == "low"
    health_repo.upsert_daily_health(today.isoformat(), {"sleep_score": 95})
    d = dashboard_service.get_dashboard()
    assert d["readiness"]["status"] == "good"


def test_readiness_rhr_against_baseline(monkeypatch):
    _patch_today(monkeypatch, REAL_TODAY + timedelta(days=1))
    for i in range(5):
        _insert_health(REAL_TODAY - timedelta(days=i + 1), resting_hr=50)
    # 今天静息心率 +10（>基线+8）→ low
    _insert_health(REAL_TODAY, resting_hr=60)
    d = dashboard_service.get_dashboard()
    rhr_item = next(i for i in d["readiness"]["items"] if i["key"] == "resting_hr")
    assert rhr_item["status"] == "low"
    assert d["readiness"]["status"] == "low"
    # 回落到基线附近 → good
    health_repo.upsert_daily_health(REAL_TODAY.isoformat(), {"resting_hr": 51})
    d = dashboard_service.get_dashboard()
    assert next(i for i in d["readiness"]["items"] if i["key"] == "resting_hr")["status"] == "good"


def test_coach_advice_from_today_cache(monkeypatch):
    today = REAL_TODAY + timedelta(days=1)
    _patch_today(monkeypatch, today)
    kv_repo.set_app_state(f"coach:{today.isoformat()}", json.dumps({
        "summary": "状态良好，今日轻松跑 40 分钟。", "readiness": "good",
        "key_signals": ["睡眠充足", "HRV 平衡"], "ids": [],
    }))
    d = dashboard_service.get_dashboard()
    assert d["coach"]["advice"]["summary"] == "状态良好，今日轻松跑 40 分钟。"
    assert d["coach"]["advice"]["key_signals"] == ["睡眠充足", "HRV 平衡"]
    # 未缓存的日子 → None（避免每天空跑 AI）
    _patch_today(monkeypatch, today + timedelta(days=1))
    d = dashboard_service.get_dashboard()
    assert d["coach"]["advice"] is None


def test_ability_30d_from_profile_vo2max(monkeypatch):
    """档案有手表 VO2max + max_hr 但近期无跑步 → 手表读数为唯一依据。"""
    _patch_today(monkeypatch, REAL_TODAY + timedelta(days=1))
    from runtrainer.db.repos import profile_repo
    profile_repo.upsert_profile({"vo2max": 50.0, "max_hr": 185})
    d = dashboard_service.get_dashboard()
    ab = d["ability_30d"]
    assert ab["window_days"] == 180          # 与目标向导/AI 教练同源同口径
    assert ab["plan_vdot"] is None          # 无计划
    assert ab["vdot"] == 50.0
    assert ab["as_of"] == (REAL_TODAY + timedelta(days=1)).isoformat()
    assert ab["max_hr"] == 185
    assert ab["note"] is None
    assert ab["predictions"], "有 vdot 就必须有等效成绩"
    assert ab["predictions"]["5K"] > 0
    assert ab["evidence"][0]["source"] == "garmin_vo2max"
    assert ab["evidence"][0]["vdot"] == 50.0


def test_ability_30d_insufficient_data(monkeypatch):
    """空库（无档案/无活动/无健康）→ vdot None + 提示语。"""
    d = dashboard_service.get_dashboard()
    ab = d["ability_30d"]
    assert ab["vdot"] is None
    assert ab["predictions"] is None
    assert ab["evidence"] == []
    assert ab["note"] and "不足" in ab["note"]


def test_ability_card_switches_to_quick_after_assessment():
    """点过一键评估后，卡片显示那次评估快照（mode=quick，与长期口径同源同窗口 180 天）；
    没点过则仍是 180 天长期口径——两套口径不再出现分裂数字。"""
    from runtrainer.db.repos import profile_repo
    profile_repo.upsert_profile({"vo2max": 50.0, "max_hr": 185})
    long_ab = dashboard_service.get_dashboard()["ability_30d"]
    assert long_ab["mode"] == "long"
    assert long_ab["window_days"] == 180

    plan_service.quick_assessment()
    ab = dashboard_service.get_dashboard()["ability_30d"]
    assert ab["mode"] == "quick"
    assert ab["window_days"] == 180
    assert ab["vdot"] == long_ab["vdot"]
    assert ab["assessed_at"]
    assert ab["vdot"] is not None


def test_bridge_run_quick_assessment(monkeypatch):
    """bridge 一键评估：返回落库结果，且仪表盘随即显示它。"""
    from runtrainer.db.repos import profile_repo
    profile_repo.upsert_profile({"vo2max": 50.0, "max_hr": 185})
    res = Api().run_quick_assessment()
    assert res["ok"] is True and res["data"]["mode"] == "quick"
    assert dashboard_service.get_dashboard()["ability_30d"]["mode"] == "quick"



def test_ability_30d_plan_vdot_ref(monkeypatch, plan):
    """有课表时带出对照用 plan_vdot（课表 VDOT 45），供前端做水平差提示。"""
    p, _ = plan
    _patch_today(monkeypatch, REAL_TODAY + timedelta(days=1))
    from runtrainer.db.repos import profile_repo
    profile_repo.upsert_profile({"vo2max": 48.0})
    d = dashboard_service.get_dashboard()
    ab = d["ability_30d"]
    assert d["has_plan"] is True
    assert ab["plan_vdot"] == 45.0
    assert ab["vdot"] == 48.0


def test_bridge_get_dashboard(monkeypatch, plan):
    _patch_today(monkeypatch, REAL_TODAY + timedelta(days=1))
    res = Api().get_dashboard()
    assert res["ok"] is True
    assert res["data"]["has_plan"] is True
    assert res["data"]["race"]["name"] == "半马"


def _insert_race(day, minutes: float, external_id: str,
                 name: str = "10K 测试赛") -> None:
    """插入一场 9.8km 的近似 10K 比赛（心率 185/195 ≥88%，名称带比赛标记）。"""
    dist = 9800.0
    dur = int(minutes * 60)
    activity_repo.upsert_activity({
        "source": "garmin", "external_id": external_id, "file_path": None,
        "name": name, "sport": "跑步",
        "start_ts": dates.date_to_ts(day) + 18 * 3600, "tz_offset_min": 0,
        "duration_s": dur, "distance_m": dist,
        "avg_pace_s_km": round(dur * 1000 / dist, 1), "avg_hr": 185.0,
        "max_hr": 195.0, "laps_json": None, "has_samples": 0,
    })


def test_new_race_input_reflects_on_next_dashboard_call(monkeypatch, plan):
    """数据输入 → 下一次 get_dashboard 立即重算体现（UI 刷新广播的数据侧保证）：
    只有轻松跑无比赛证据 → 插入比赛成绩 → 水平预估出现 recent_race 证据与等效
    成绩 → 再插入更快成绩 → 水平随之再升；全程取即算、无缓存滞留。"""
    today = REAL_TODAY + timedelta(days=1)
    _patch_today(monkeypatch, today)
    _insert_activity(today - timedelta(days=7), 5.0, "easy-7d")

    d0 = dashboard_service.get_dashboard()
    ab0 = d0["ability_30d"]
    assert ab0["plan_vdot"] == 45.0          # 有课表对照
    assert not any(e["source"] == "recent_race" for e in ab0["evidence"])
    assert ab0["vdot"] is None               # 无比赛/强度证据 → 水平未定

    # 插入 9.8km ~42:00 比赛 → 下一次读取即带出证据与等效成绩
    _insert_race(today - timedelta(days=5), 42.0, "race-1")
    d1 = dashboard_service.get_dashboard()
    ab1 = d1["ability_30d"]
    assert any(e["source"] == "recent_race" for e in ab1["evidence"])
    assert ab1["vdot"] and ab1["vdot"] > 0
    assert ab1["predictions"] and ab1["predictions"]["5K"] > 0

    # 跑得更快（~40:30）→ 下一次读取即用新成绩，水平再升。
    # 第二场能被回放进个人历史（回放需要此前已有可预测证据）→ 走批33 证据
    # 管线，比赛证据来源叫「比赛通道」（个人校准也同步生效）；recent_race
    # 是第一场、个人历史为空时的旧路径来源名。
    _insert_race(today - timedelta(days=2), 40.5, "race-2")
    d2 = dashboard_service.get_dashboard()
    ab2 = d2["ability_30d"]
    assert ab2["vdot"] > ab1["vdot"]
    race_ev = next(e for e in ab2["evidence"] if e["source"] == "比赛通道")
    assert race_ev["detail"]                 # 标注带出新成绩说明


def test_recovery_pace_selfheals_to_easy_band_on_read(monkeypatch, plan):
    """恢复课配速带自愈：旧引擎给恢复跑单列「恢复带」（比 E 慢）→
    日历/仪表盘每次读取即按计划 VDOT 归回 E 档（幂等，不重建课表）。"""
    from runtrainer.domain import vdot as vd
    p, ws = plan
    t = vd.pace_table(float(p["vdot"]))
    rec_rows = [w for w in ws if w["kind"] == "RECOVERY"]
    assert rec_rows, "计划应含恢复课"
    # 新引擎生成的计划本身已落 E 带
    for w in rec_rows:
        assert w["pace_zone"] == "E"
        assert w["pace_slow_s_km"] == t["E"]["slow_s_km"]
    # 模拟旧引擎产物：恢复课单列成一档更慢的「恢复带」
    legacy = dict(rec_rows[0])
    legacy.update({"pace_zone": "RECOVERY",
                   "pace_slow_s_km": vd.pace_s_km(float(p["vdot"]), 0.50),
                   "pace_fast_s_km": vd.pace_s_km(float(p["vdot"]), 0.59)})
    plan_repo.update_workout(legacy["id"], legacy)
    # 读取自愈：bridge.get_plan_workouts 入口即修复
    Api().get_plan_workouts(p["id"])
    rows = {w["id"]: w for w in plan_repo.get_workouts(p["id"])}
    for wid, w in rows.items():
        if w["kind"] == "RECOVERY":
            assert w["pace_zone"] == "E"
            assert w["pace_slow_s_km"] == t["E"]["slow_s_km"]
            assert w["pace_fast_s_km"] == t["E"]["fast_s_km"]
    # 幂等：全部对齐后再次调用为空操作（E 课与其它字段不受影响）
    n = plan_service.ensure_recovery_pace(plan_repo.get_plan(p["id"]))
    assert n == 0
    es = [w for w in plan_repo.get_workouts(p["id"]) if w["kind"] == "E"]
    assert es and all(w["pace_zone"] == "E" for w in es)


def test_dashboard_before_plan_start_reports_empty_execution(monkeypatch, plan):
    """课表未开始（真实库场景：9/7 开课、今天 9/6）：执行指标应跟随课表
    生命周期为空而不是把自由跑量算成执行（曾出现 2325%）。

    挑一个早于开课 ≥9 天的周日当「今天」，保证它所在的周一~周日周窗与
    KPI 7 天窗内完全没有计划课；自由跑 12km 只进 done_km 不撑执行率。
    """
    p, _ = plan
    today = REAL_TODAY - timedelta(days=REAL_TODAY.weekday() + 8)  # 周日
    _patch_today(monkeypatch, today)
    _insert_activity(today, 12.0, "free-run")

    d = dashboard_service.get_dashboard()
    assert d["has_plan"] is True
    assert d["race"]["progress_pct"] == 0
    # 本周负荷：无计划课（planned_n=0）→ 无执行率；自由跑只报实际跑量
    wl = d["week_load"]
    assert wl["planned_km"] == 0 and wl["planned_n"] == 0
    assert wl["done_km"] == 12.0 and wl["done_n"] == 1
    assert wl["done_plan"] == 0 and wl["pct"] is None and wl["covered_km"] == 0
    assert d["today_workouts"] == []
    # KPI：7 天窗内无计划课 → ratio None（不做分母比较）。done_km 是配对
    # 语义（只统计计划日当天的实际跑量），窗口无计划日 → 0；自由跑量
    # 在 week_load.done_km / weekly_series 展示，不在此混入
    c7 = d["kpis"]["compliance_7d"]
    assert c7["planned_km"] == 0 and c7["ratio"] is None
    assert c7["done_km"] == 0 and c7["covered_km"] == 0
    # 周序列：本周无计划量/无覆盖，只有自由跑
    cur = d["weekly_series"][-1]
    assert cur["current"] is True and cur["coverage"] is None
    assert cur["planned_km"] == 0 and cur["done_km"] == 12.0
    # 进度：已过日期 0 节 → 进度不把课表没开始的跑算进去
    pr = Api().get_plan_progress()["data"]
    assert pr["workouts_past"] == 0 and pr["workouts_done"] == 0
    assert pr["planned_km_4w"] == 0 and pr["done_km_4w"] == 0
    assert pr["compliance_4w"] is None


def test_progress_and_grid_auto_match_runs_and_respect_lifecycle(monkeypatch, plan):
    """当天跑了课表量的一半以上 → 进度/日历网格自动视为已执行（读取侧，
    不写库）；计划生命周期内的未来课不误标。"""
    p, ws = plan
    # 取计划中一节 ≤12km 的最大课当天当「今天」：同日其它课都更小，
    # 8km 跑量必然先摊给它且 ≥ 其半程计划量 → auto_done 确定性成立
    cands = [w for w in ws if 0 < (w.get("distance_km") or 0) <= 12.0]
    run_day = max(cands, key=lambda w: w["distance_km"])
    today = dates.date.fromisoformat(run_day["date"])
    _patch_today(monkeypatch, today)
    _insert_activity(today, 8.0, "act-run-day")

    pr = Api().get_plan_progress()["data"]
    assert pr["workouts_past"] >= 1
    assert pr["workouts_done"] >= 1
    assert pr["planned_km_4w"] > 0
    assert pr["compliance_4w"] is not None and 0 < pr["compliance_4w"] <= 1
    assert pr["covered_days_4w"] >= 1

    grid = Api().get_plan_workouts(p["id"], p["start_date"], p["race_date"])["data"]
    by_id = {w["id"]: w for w in grid}
    assert by_id[run_day["id"]]["auto_done"] is True
    future = next(w for w in grid if w["date"] > today.isoformat())
    assert future["auto_done"] is False
