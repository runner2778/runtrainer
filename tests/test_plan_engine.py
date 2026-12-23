"""M3：课表生成器不变量测试（无相邻强度日、周增幅≤10%、down week、taper、容量上限）。"""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from runtrainer.domain.plan_engine import (
    MIN_WEEKS, PEAK_CAP, PlanSpec, allocate_phases, generate_plan,
)

HARD_KINDS = {"T", "I", "R", "M", "TUNEUP", "RACE"}


def _is_hard(w) -> bool:
    return w.kind in HARD_KINDS or (w.kind == "LR" and w.pace_zone == "M")


def _spec(**kw) -> PlanSpec:
    defaults = dict(goal_distance_m=21097, race_date=date(2026, 12, 20), vdot=45,
                    base_weekly_km=40, start_date=date(2026, 9, 28), run_days=5,
                    long_run_weekday=6, target_seconds=1 * 3600 + 45 * 60)
    defaults.update(kw)
    return PlanSpec(**defaults)


def _weeks_of(res):
    out = {}
    for w in res.workouts:
        out.setdefault(w.week_index, []).append(w)
    return out


# ---------- 阶段分配 ----------

@pytest.mark.parametrize("weeks", [8, 10, 12, 16, 18, 24])
def test_allocate_phases(weeks):
    alloc = allocate_phases(weeks)
    assert sum(alloc.values()) == weeks
    assert list(alloc) == ["base", "early", "transition", "final", "taper"]
    assert all(v >= 1 for v in alloc.values())
    # 比例大致符合 35/20/18/15/12（误差 ≤1 周）
    for p, ratio in {"base": 0.35, "early": 0.20, "transition": 0.18,
                     "final": 0.15, "taper": 0.12}.items():
        assert abs(alloc[p] - weeks * ratio) <= 1.5


# ---------- 时期截断（从所选时期向后制定） ----------

def test_allocate_phases_truncated():
    alloc = allocate_phases(12, "transition")
    assert sum(alloc.values()) == 12
    assert alloc["base"] == 0 and alloc["early"] == 0
    assert all(alloc[p] >= 1 for p in ("transition", "final", "taper"))


def test_allocate_phases_taper_only():
    alloc = allocate_phases(3, "taper")
    assert alloc == {"base": 0, "early": 0, "transition": 0, "final": 0, "taper": 3}


def test_allocate_phases_invalid_raises():
    with pytest.raises(ValueError):
        allocate_phases(12, "bogus")


def test_generate_plan_from_transition_skips_earlier_phases():
    res = generate_plan(_spec(start_phase="transition", start_date=None, weeks=12))
    phases = {w.phase for w in res.workouts}
    assert "base" not in phases and "early" not in phases
    assert res.workouts[0].phase == "transition"
    assert res.phase_weeks["base"] == 0 and res.phase_weeks["early"] == 0
    assert res.start_phase == "transition"
    # 截断后的课表仍满足核心不变量：无相邻强度日
    by_date = {w.date: w for w in res.workouts}
    for w in res.workouts:
        if not _is_hard(w):
            continue
        for delta in (1, 2):
            nxt = by_date.get(w.date + timedelta(days=delta))
            assert nxt is None or not _is_hard(nxt), \
                f"{w.date} {w.kind} 后 {delta} 天仍有强度课 {nxt and nxt.kind}"


def test_generate_plan_from_taper_all_taper():
    res = generate_plan(_spec(start_phase="taper", start_date=None, weeks=4))
    assert {w.phase for w in res.workouts} == {"taper"}
    assert res.phase_weeks["taper"] == 4


def test_generate_plan_full_cycle_unchanged():
    res = generate_plan(_spec(start_date=None, weeks=12))
    assert res.start_phase is None
    assert res.phase_weeks["base"] >= 1


# ---------- 核心不变量 ----------

def test_no_adjacent_hard_days():
    res = generate_plan(_spec())
    by_date = {w.date: w for w in res.workouts}
    for w in res.workouts:
        if not _is_hard(w):
            continue
        for delta in (1, 2):
            nxt = by_date.get(w.date + timedelta(days=delta))
            assert nxt is None or not _is_hard(nxt), \
                f"{w.date} {w.kind} 后 {delta} 天仍有强度课 {nxt and nxt.kind}"


def test_hard_days_gap_at_least_3():
    res = generate_plan(_spec())
    hard_dates = sorted(w.date for w in res.workouts if _is_hard(w))
    for a, b in zip(hard_dates, hard_dates[1:]):
        assert (b - a).days >= 3, f"强度课 {a} 与 {b} 间隔不足 2 天"


def test_weekly_ramp_and_down_week():
    res = generate_plan(_spec())
    ts = res.weekly_km
    taper_start = res.total_weeks - res.phase_weeks["taper"]
    for w in range(taper_start):
        if w % 4 == 3:
            assert abs(ts[w] - 0.8 * ts[w - 1]) <= 0.15, f"第 {w} 周 down week 应为 -20%"
        elif w > 0 and (w - 1) % 4 != 3:
            assert abs(ts[w] - ts[w - 1]) <= 0.05, f"第 {w} 周块内应持平"
    # 块间增幅 ≤10%
    for w in range(0, taper_start - 4, 4):
        assert ts[w + 4] <= 1.105 * ts[w] + 0.1, f"第 {w + 4} 周增幅超 10%"
    # taper 递减且末周 = 40% 峰值
    for w in range(taper_start, res.total_weeks - 1):
        assert ts[w + 1] < ts[w]
    assert abs(ts[-1] - 0.4 * res.peak_weekly_km) <= 0.15


def test_taper_all_easy_last_week():
    res = generate_plan(_spec())
    last_week = [w for w in res.workouts if w.week_index == res.total_weeks - 1]
    race = [w for w in last_week if w.kind == "RACE"]
    assert len(race) == 1 and race[0].date == res.race_date
    others = [w for w in last_week if w.kind != "RACE"]
    assert others and all(w.kind in ("E", "RECOVERY") for w in others)
    assert all(not _is_hard(w) for w in others)


def test_last_3_days_before_race_no_hard():
    res = generate_plan(_spec())
    for w in res.workouts:
        if res.race_date - timedelta(days=3) <= w.date < res.race_date:
            assert w.kind in ("E", "RECOVERY"), f"赛前 {w.date} 仍有 {w.kind}"


def test_capacity_caps():
    res = generate_plan(_spec())
    weeks = _weeks_of(res)
    for wi, ws in weeks.items():
        target = res.weekly_km[wi]
        for w in ws:
            if w.kind == "I":
                assert w.hard_km <= min(0.08 * target, 10.0) + 0.01
            elif w.kind == "R":
                assert w.hard_km <= min(0.05 * target, 8.0) + 0.01
            elif w.kind == "LR":
                assert w.distance_km <= 0.30 * target + 0.5, f"LR 超周量 30%: {w}"
            if w.pace_zone == "M":
                m_km = next((s["distance_km"] for s in w.segments if s.get("zone") == "M"), 0)
                assert m_km <= 32
            if w.kind == "T":
                tempo_min = sum(s.get("duration_min", 0) * s.get("reps", 1)
                                for s in w.segments if s["type"] == "tempo")
                assert tempo_min <= 50


def test_quality_days_on_wed_sat():
    res = generate_plan(_spec())
    weeks = _weeks_of(res)
    for wi, ws in weeks.items():
        if wi >= res.total_weeks - 1:      # 比赛周无质量课
            continue
        hard = [w for w in ws if _is_hard(w)]
        if not hard:
            continue
        for w in hard:
            assert w.date.weekday() in (2, 5, 6), f"强度课落在 {w.date.weekday()}"


def test_one_lr_per_week_and_rest_days():
    res = generate_plan(_spec())
    weeks = _weeks_of(res)
    for wi, ws in weeks.items():
        if wi == res.total_weeks - 1:      # 比赛周无 LR
            assert not any(w.kind == "LR" for w in ws)
            continue
        lrs = [w for w in ws if w.kind == "LR"]
        assert len(lrs) == 1 and lrs[0].date.weekday() == 6
    # 每周训练天数 = run_days（完整非比赛周）
    full = [ws for wi, ws in weeks.items() if wi < res.total_weeks - 1]
    assert all(len(ws) == 5 for ws in full)


def test_weekly_distance_close_to_target():
    res = generate_plan(_spec())
    weeks = _weeks_of(res)
    for wi, ws in weeks.items():
        if wi >= res.total_weeks - res.phase_weeks["taper"]:
            continue
        total = sum(w.distance_km or 0 for w in ws)
        target = res.weekly_km[wi]
        assert 0.85 * target <= total <= 1.15 * target, \
            f"第 {wi} 周实际 {total:.1f}km 偏离目标 {target}km"


def test_deterministic():
    a = generate_plan(_spec())
    b = generate_plan(_spec())
    assert [(w.date, w.kind, w.title, w.distance_km) for w in a.workouts] == \
           [(w.date, w.kind, w.title, w.distance_km) for w in b.workouts]
    assert a.weekly_km == b.weekly_km


def test_peak_cap_respected():
    res = generate_plan(_spec(base_weekly_km=100))
    assert res.peak_weekly_km == PEAK_CAP[21097]
    assert max(res.weekly_km) <= res.peak_weekly_km + 0.01
    assert any("上限" in x for x in res.warnings)


def test_short_prep_warns():
    res = generate_plan(_spec(start_date=date(2026, 11, 20)))   # 4 周
    assert res.total_weeks < MIN_WEEKS[21097]
    assert any("建议" in x for x in res.warnings)


def test_insufficient_gap_raises():
    with pytest.raises(ValueError):
        generate_plan(_spec(start_date=date(2026, 12, 15)))


# ---------- 距离差异 ----------

def test_5k_plan_has_interval_and_reps():
    res = generate_plan(_spec(goal_distance_m=5000, race_date=date(2026, 11, 15),
                              base_weekly_km=30, target_seconds=22 * 60))
    kinds = {w.kind for w in res.workouts}
    assert "I" in kinds and "R" in kinds


def test_fm_plan_has_lr_with_m_block():
    res = generate_plan(_spec(goal_distance_m=42195, race_date=date(2027, 3, 21),
                              base_weekly_km=50, target_seconds=3 * 3600 + 40 * 60))
    assert any(w.kind == "LR" and w.pace_zone == "M" for w in res.workouts)
    kinds = {w.kind for w in res.workouts}
    assert "T" in kinds


def test_tuneup_present_in_final_phase_when_long_enough():
    res = generate_plan(_spec(weeks=20, start_date=None))   # final 期 3 周才设测试赛
    tuneups = [w for w in res.workouts if w.kind == "TUNEUP"]
    assert tuneups, "16 周计划 final 期应有测试赛"
    assert all(w.phase == "final" for w in tuneups)


def test_vdot_out_of_range_clamped():
    res = generate_plan(_spec(vdot=12))
    assert res.vdot == 30
    assert any("钳制" in x for x in res.warnings)


def test_saturday_race_weekday_aligned_with_warning():
    """非周日比赛：训练日按真实星期对齐（选周日则长距离在周日），比赛周前两天休息。"""
    res = generate_plan(_spec(race_date=date(2026, 12, 19)))
    assert any("不是周日" in x for x in res.warnings)
    race = [w for w in res.workouts if w.kind == "RACE"]
    assert len(race) == 1 and race[0].date == date(2026, 12, 19)
    weeks = _weeks_of(res)
    for wi, ws in weeks.items():
        if wi == res.total_weeks - 1:
            assert not any(w.kind == "LR" for w in ws)
            continue
        lrs = [w for w in ws if w.kind == "LR"]
        assert len(lrs) == 1 and lrs[0].date.weekday() == 6
    # 比赛前两天（周四/周五）休息，比赛周其余课为轻松课
    rw = weeks[res.total_weeks - 1]
    assert not any(w.date in (date(2026, 12, 17), date(2026, 12, 18)) for w in rw)
    assert all(w.kind in ("E", "RECOVERY") for w in rw if w.kind != "RACE")


# ---------- 一天两练 / 力量课 ----------

def _by_date(res):
    out = {}
    for w in res.workouts:
        out.setdefault(w.date, []).append(w)
    return out


def test_double_days_threshold_split():
    """一周两练 1 天 + 双阈值模式：transition/final 期 T 日拆成上+下两练（slot 1/2）。"""
    res = generate_plan(_spec(double_days=1, double_mode="threshold"))
    pairs = [(d, ws) for d, ws in _by_date(res).items() if len(ws) == 2]
    assert pairs, "应有同一天两练的日子"
    for d, ws in pairs:
        assert [w.slot for w in ws] == [1, 2]
    # 至少一对双练日拆分（T 日拆分，T 日只在 transition/final 期）：slot1 必为
    # LT1 巡航阈长段；slot2 下午短段按菜单轮换——T 档（双阈值·下）或 I 档（短间歇）
    assert any(ws[0].kind == "T1" and ws[1].kind in ("T", "I")
               for _d, ws in pairs), "双练日应为上午 LT1 巡航阈（slot1）+ 下午短段（slot2）"
    # 短段拆分形态（AM 巡航分钟制 + PM 距离制短段）主段 ≤35 分钟
    for w in res.workouts:
        if w.kind in ("T1", "T"):
            tempo_min = sum(s["duration_min"] for s in w.segments if s["type"] == "tempo")
            assert tempo_min <= 35


def test_subt_menus_rotate_all_12_combos():
    """双练日形态轮换（批19+批21）：AM 3 形 × PM 4 形互素取模，12 个 idx 的
    (上午长巡航, 下午短段) 组合一轮内不重复；距离类菜单各不相同。"""
    from runtrainer.domain.workout_catalog import double_threshold_pair
    for cls in ("5K", "10K", "HM", "FM"):
        seen = [double_threshold_pair(cls, i) for i in range(12)]
        combos = {(am.key, pm.key) for am, pm in seen}
        assert len(combos) == 12, (cls, len(combos))          # 12 组合全不重复
        assert len({am.key for am, _ in seen}) == 3, cls      # AM 3 形都出场
        assert len({pm.key for pm in [p for _, p in seen]}) == 4, cls  # PM 4 形都出场
        # AM 上午永远长段巡航（分钟制 tempo_sets），不掺距离制短段
        assert all(am.tempo_sets for am, _ in seen)
    # 5K 偏短组（含 400m）、全马偏长巡航：AM 形态集合与优先级不同
    k5_ams = [am.key for i in range(3) for am, _ in [double_threshold_pair("5K", i)]]
    fm_ams = [am.key for i in range(3) for am, _ in [double_threshold_pair("FM", i)]]
    assert k5_ams[0] == "subt_am_5x6" and fm_ams[0] == "subt_am_3x10"
    assert "subt_pm_10x400" in {pm.key for pm in
                                [p for _, p in [double_threshold_pair("5K", i) for i in range(4)]]}


def test_subt_pm_alternates_i_and_t():
    """PM 下午短段 A/B 隔次轮换（批21 用户拍板「长+短组合」）：偶数位
    I 短间歇（kind=I、标题「短间歇」）、奇数位 T 短段（kind=T）——连续
    双练日严格交替；上午形态不受影响。"""
    from runtrainer.domain.workout_catalog import double_threshold_pair
    for cls in ("5K", "10K", "HM", "FM"):
        pms = [double_threshold_pair(cls, i)[1] for i in range(12)]
        kinds = [p.kind for p in pms]
        assert kinds == (["I", "T"] * 6), (cls, kinds[:8])
        i_forms = {p.key for p in pms if p.kind == "I"}
        t_forms = {p.key for p in pms if p.kind == "T"}
        assert all(p.pace_zone == "I" and "短间歇" in p.name for p in pms if p.kind == "I")
        assert all(p.pace_zone == "T" for p in pms if p.kind == "T")
        # 每类 I 2 形 + T 2 形（400/600 短间歇 vs 800/1000 短段家族）
        assert len(i_forms) == 2 and len(t_forms) == 2, (cls, i_forms, t_forms)


def test_subt_pm_reps_clamped_for_low_vdot():
    """PM 距离制短段（T 短段/I 短间歇）按跑力缩量（批19+批21）：主体 ≤35 分钟；
    高跑力不减组不误伤；缩量时名称/描述组数同步改写。"""
    from runtrainer.domain.workout_catalog import (clamp_subt_main, double_threshold_pair,
                                                   subt_main_min)
    for cls in ("5K", "10K", "HM", "FM"):
        for i in range(4):
            _, pm = double_threshold_pair(cls, i)
            for vdot in (30, 35, 45, 60, 85):
                cl = clamp_subt_main(pm, vdot)
                assert subt_main_min(cl, vdot) <= 35 + 1e-6, (cls, pm.key, vdot)
            # 跑力足够时不缩量（6×1000@45 约 29′、短间歇更短），组数原样
            cl45 = clamp_subt_main(pm, 45)
            assert cl45.reps == pm.reps or pm.tempo_sets
            # 低跑力确有缩量触发（6×1000@30 > 35′）→ 改写组数文字
    pm1000 = double_threshold_pair("HM", 3)[1]   # HM PM 菜单第 4 形（奇数位 T 短段）= 6×1000
    assert pm1000.key == "subt_pm_6x1000"
    cl30 = clamp_subt_main(pm1000, 30)
    n30 = cl30.reps[0][0]
    assert n30 < 6 and subt_main_min(cl30, 30) <= 35
    assert f"{n30}×1000m" in cl30.name and f"{n30}×1000m" in cl30.description


def test_q_tables_distance_specialization():
    """距离专项菜单表（批20）：final/taper 按类分化（5K/10K 保速度刺激、
    HM/FM 长 T 巡航 30–40′）；base/early 全类同构；休息科学落表。"""
    from runtrainer.domain.workout_catalog import Q_TABLES
    t = Q_TABLES

    def keys(cls, q, ph):
        return [x.key for x in t[cls][q][ph]]

    def kinds(cls, q, ph):
        return [x.kind for x in t[cls][q][ph]]

    # final Q1：5K 保短 I（+T 课）、10K 混 T+I；HM/FM 清一色 T 且更长
    assert "I" in kinds("5K", "q1", "final") and "T" in kinds("5K", "q1", "final")
    assert set(keys("5K", "q1", "final")) == {"t2x8", "i4x800", "i5x600"}
    assert set(keys("10K", "q1", "final")) == {"t2x10", "i4x1200", "t20"}
    assert all(x.kind == "T" for x in t["HM"]["q1"]["final"])
    assert all(x.kind == "T" for x in t["FM"]["q1"]["final"])
    # 长巡航带只给长距离：t25 HM/FM、t30 仅全马
    assert "t25" in keys("HM", "q1", "final") and "t30" not in keys("HM", "q1", "final")
    assert {"t25", "t30"} <= set(keys("FM", "q1", "final"))
    assert "t30" not in keys("5K", "q1", "final") and "t30" not in keys("10K", "q1", "final")
    # taper：5K/10K 上 200m 组保持速度；HM/FM 保持轻 6×200
    assert "r10x200" in keys("5K", "q1", "taper")
    assert "r10x200" not in keys("FM", "q1", "taper")
    # base/early 全距离类同一批模板（同构起点）
    for cls in ("5K", "10K", "HM", "FM"):
        for q in ("q1", "q2"):
            for ph in ("base", "early"):
                assert keys(cls, q, ph) == keys("HM", q, ph), (cls, q, ph)
    # 休息科学：I 组间恢复≈等时长慢跑（组长→慢跑距离），T 巡航组间≈组长 1/4
    by_key = {x.key: x for x in t["HM"]["q2"]["transition"]}
    assert by_key["i4x1200"].rest_m == 600 and by_key["i3x1600"].rest_m == 700
    assert {x.key: x for x in t["HM"]["q1"]["early"]}["i6x800"].rest_m == 400
    by_fm = {x.key: x for x in t["FM"]["q1"]["final"]}
    assert by_fm["t2x12"].tempo_rest_min == 3          # 12′ 组 ~3′ 休（1/4）


def test_lr_m_blocks_final_fm_weekly_hm_every_other():
    """M 段长距离（批20）：全马 final 每周嵌 M 段（LR-M 为全马核心刺激），
    半马隔周（防过载）；5K/10K final 无 M 段。"""
    fm = generate_plan(_spec(goal_distance_m=42195, weeks=16, base_weekly_km=60))
    hm = generate_plan(_spec(goal_distance_m=21097, weeks=14))
    k5 = generate_plan(_spec(goal_distance_m=5000, weeks=12))
    fm_z = [w.pace_zone for w in fm.workouts if w.phase == "final" and w.kind == "LR"]
    hm_z = [w.pace_zone for w in hm.workouts if w.phase == "final" and w.kind == "LR"]
    k5_z = [w.pace_zone for w in k5.workouts if w.phase == "final" and w.kind == "LR"]
    assert len(fm_z) >= 2 and fm_z.count("M") >= 2      # 几乎每周都是 M 段
    assert fm_z.count("E") <= 1                          # 至多测试周退化 1 次
    assert "M" in hm_z and "E" in hm_z                   # 隔周交替
    assert k5_z and set(k5_z) == {"E"}                   # 短距离 final 纯有氧长跑


def test_lr_m_segments_rotate_placement_fm_final():
    """M 段位置轮换（批20）：全马 final 的 LR-M 逐周按 后段→中段→前段 循环，
    同一 final 期至少出现两种位置顺序；M 段每节恰一段、段表有 M 区。"""
    res = generate_plan(_spec(goal_distance_m=42195, weeks=16, base_weekly_km=60))
    rows = [w for w in res.workouts if w.kind == "LR"
            and w.phase == "final" and w.pace_zone == "M" and w.segments]
    assert len(rows) >= 2
    orders = []
    for w in rows:
        # 热身/冷身行只有 duration 没有 distance_km——按内容行判 M 段位置
        content = [s for s in w.segments if s.get("distance_km") is not None]
        m_idx = [i for i, s in enumerate(content) if s.get("zone") == "M"]
        assert len(m_idx) == 1                 # 每节恰一个 M 段
        i = m_idx[0]
        orders.append("front" if i == 0
                      else "mid" if len(content) == 3 and i == 1 else "end")
    assert len(set(orders)) >= 2               # final 期不每周同构


def test_double_days_easy_evening():
    """easy 模式：强度日保持主课，傍晚加 30 分钟放松晚跑（RECOVERY）。"""
    res = generate_plan(_spec(double_days=1, double_mode="easy"))
    pairs = [(d, ws) for d, ws in _by_date(res).items() if len(ws) == 2]
    assert pairs
    assert all(w2.kind == "RECOVERY" and w1.kind in HARD_KINDS
               for _d, ws in pairs for w1, w2 in [ws])


def test_double_days_two_per_week():
    """一周两练 2 天：两个质量日都配二练；taper/比赛周不排二练。"""
    res = generate_plan(_spec(double_days=2))
    by_date = _by_date(res)
    weeks = _weeks_of(res)
    double_weeks = [wi for wi, ws in weeks.items()
                    if any(len(by_date[w.date]) == 2 for w in ws)]
    assert double_weeks
    race_wi = res.total_weeks - 1
    assert race_wi not in double_weeks
    # 每对 slot 合法
    for ws in by_date.values():
        if len(ws) == 2:
            assert [w.slot for w in ws] == [1, 2]


def test_double_days_disabled_no_second_sessions():
    res = generate_plan(_spec(double_days=0))
    assert all(len(ws) == 1 for ws in _by_date(res).values())


def test_strength_sessions_inserted_on_filler_days():
    """力量课穿插在轻松填充日：不占跑量、非强度日、减量/比赛周不排。"""
    res = generate_plan(_spec(strength_days=2))
    strengths = [w for w in res.workouts if w.kind == "STRENGTH"]
    assert strengths
    weeks = _weeks_of(res)
    for w in strengths:
        assert w.distance_km is None and w.duration_min == 40
        assert w.phase != "taper"
        assert not _is_hard(w)
        assert not any(w.date == o.date and o is not w for o in res.workouts)
        day_ws = [o for o in res.workouts if o.date == w.date]
        assert len(day_ws) == 1  # 力量日不再叠跑课（slot 1 独立占用）
    # 比赛周无力量课
    assert not any(w.kind == "STRENGTH" for w in weeks[res.total_weeks - 1])


def test_strength_and_double_days_coexist():
    res = generate_plan(_spec(double_days=1, strength_days=1))
    kinds = {w.kind for w in res.workouts}
    assert "STRENGTH" in kinds
    assert any(len(ws) == 2 for ws in _by_date(res).values())


def test_double_days_weekly_volume_still_near_target():
    """二练的跑量计入周量平衡：周总量仍贴近目标（填充跑让出份额）。"""
    res = generate_plan(_spec(double_days=2, double_mode="threshold"))
    weeks = _weeks_of(res)
    for wi, ws in weeks.items():
        if wi >= res.total_weeks - 2:
            continue
        km = sum(w.distance_km or 0 for w in ws)
        assert km <= res.weekly_km[wi] * 1.05 + 2
        assert km >= res.weekly_km[wi] * 0.8


# ---------- 职业双练模式（pro_mode：休息日轻松跑单练，其余皆双练） ----------

def test_pro_mode_rest_days_become_single_easy_run():
    """职业模式：非减量/比赛周无完全休息日——原休息日改 30 分钟轻松跑单练。"""
    res = generate_plan(_spec(pro_mode=True))
    by_date = _by_date(res)
    weeks = _weeks_of(res)
    taper_wi = res.total_weeks - res.phase_weeks["taper"]
    for wi, ws in weeks.items():
        if wi >= taper_wi:          # 减量周起恢复常规（不检查单练形态）
            continue
        singles = [w for w in ws if len(by_date[w.date]) == 1]
        assert singles, f"week {wi} 应有休息日改成的轻松跑单练"
        for w in singles:
            assert w.kind == "E" and w.slot == 1
            assert "原休息日" in w.title
            assert 25 <= w.duration_min <= 35
            assert w.date.weekday() in (0, 4)   # run_days=5 → 原休息日为周一/周五
        # 其余日子全部两练，slot 合法
        for w in ws:
            if len(by_date[w.date]) == 2:
                assert [o.slot for o in by_date[w.date]] == [1, 2]


def test_pro_mode_all_other_days_double_sessions():
    """职业模式：非休息日（含长距离日）皆两练；T 日挪威双阈值拆分，其余傍晚放松跑。"""
    res = generate_plan(_spec(pro_mode=True))
    by_date = _by_date(res)
    tt = []
    for d, ws in by_date.items():
        if len(ws) != 2:
            continue
        if ws[0].kind == "T1" and ws[1].kind in ("T", "I"):
            tt.append(ws)
            # 双阈值拆分（挪威法）：上午 LT1 巡航阈 ~84%VDOT 始终长段；下午按双练日交替
            # ——T 短段 800/1000m（LT2 ~88%）或 I 短间歇 400/600m（VO2max ~98% 带）
            assert ws[0].pace_zone == "T1" and ws[1].pace_zone in ("T", "I")
            assert (ws[0].pace_slow_s_km or 0) > (ws[1].pace_slow_s_km or 1e9), \
                "LT1 上段应比下段慢"
            for w in ws:      # 单练时段主体 ≤35 分钟：LT1 巡航 4×8'=32' / LT2 5×5'=25'
                tempo_min = sum(s["duration_min"] for s in w.segments if s["type"] == "tempo")
                assert tempo_min <= 35
        else:
            assert ws[1].kind == "RECOVERY"
    assert tt, "应有 T 日双阈值拆分（transition/final 期）"
    # 长距离日也配傍晚放松跑（效仿职业运动员）
    lrs = [w for w in res.workouts if w.kind == "LR" and w.phase != "taper"]
    assert all(len(by_date[w.date]) == 2 and by_date[w.date][1].kind == "RECOVERY"
               for w in lrs)


def test_pro_mode_taper_and_race_weeks_rest_restored():
    """职业模式：减量/比赛周恢复常规——无两练，休息日恢复。"""
    res = generate_plan(_spec(pro_mode=True))
    by_date = _by_date(res)
    weeks = _weeks_of(res)
    taper_wi = res.total_weeks - res.phase_weeks["taper"]
    for wi in (taper_wi, res.total_weeks - 1):
        ws = weeks[wi]
        assert all(len(by_date[w.date]) == 1 for w in ws), f"week {wi} 不应有两练"
    # 比赛周前两天（周五/周六）休息
    rw = weeks[res.total_weeks - 1]
    rest_dates = {res.race_date - timedelta(days=2), res.race_date - timedelta(days=1)}
    assert all(w.date not in rest_dates for w in rw)


def test_pro_mode_weekly_volume_band_around_reported():
    """职业模式：周量展示上浮约 7×30 分钟；实际总量落在展示值的 0.85–1.15 区间。"""
    res = generate_plan(_spec(pro_mode=True))
    plain = generate_plan(_spec(pro_mode=False))
    weeks = _weeks_of(res)
    # 展示上浮：非减量周 target 高于普通模式
    assert res.weekly_km[0] > plain.weekly_km[0]
    for wi, ws in weeks.items():
        if wi >= res.total_weeks - 2:
            continue
        km = sum(w.distance_km or 0 for w in ws)
        assert res.weekly_km[wi] * 0.85 <= km <= res.weekly_km[wi] * 1.15, \
            f"week {wi}: {km:.1f} vs reported {res.weekly_km[wi]}"


def test_pro_mode_down_week_keeps_doubles_but_no_threshold_split():
    """职业模式 down 恢复周：保留二练频率但 T 日不做双阈值拆分（降级为晚跑）。"""
    res = generate_plan(_spec(pro_mode=True))
    by_date = _by_date(res)
    down_wis = [wi for wi in range(res.total_weeks) if wi % 4 == 3
                and wi < res.total_weeks - 1 - res.phase_weeks["taper"]]
    assert down_wis
    for wi in down_wis:
        ws = [w for w in res.workouts if w.week_index == wi]
        pairs = [by_date[d] for d in sorted({w.date for w in ws}) if len(by_date[d]) == 2]
        assert pairs, f"down 周 {wi} 应保留二练"
        assert not any(p[0].kind == p[1].kind == "T" for p in pairs), \
            f"down 周 {wi} 不应做双阈值拆分"


def test_pro_mode_strength_day_double_with_evening_run():
    """职业模式力量课：力量课 + 傍晚放松跑（当日两练，不再独占）。"""
    res = generate_plan(_spec(pro_mode=True, strength_days=2))
    by_date = _by_date(res)
    strengths = [w for w in res.workouts if w.kind == "STRENGTH"]
    assert strengths
    for w in strengths:
        ws = by_date[w.date]
        assert len(ws) == 2 and ws[0].slot == 1 and ws[1].slot == 2
        assert ws[1].kind == "RECOVERY"


# ---------- 恢复/轻松课目标配速带（五区接入） ----------

def test_recovery_workouts_share_easy_band():
    """恢复跑（kind=RECOVERY）与轻松跑同用 E 档整条带（原书不给恢复跑单列一档），
    只是恢复课更短、更慢端完成；不再出现第二套配速数字。"""
    from runtrainer.domain import vdot as vd
    v = 50.0
    t = vd.pace_table(v)
    res = generate_plan(_spec(vdot=v, double_days=1))
    recs = [w for w in res.workouts if w.kind == "RECOVERY"]
    es = [w for w in res.workouts if w.kind == "E"]
    assert recs and es, "双练计划应含恢复跑与轻松跑"
    for w in recs:
        assert w.pace_zone == "E"
        assert w.pace_slow_s_km == t["E"]["slow_s_km"]
        assert w.pace_fast_s_km == t["E"]["fast_s_km"]
        # 主体段标注 E 段（与轻松跑同一带）
        assert any(s["zone"] == "E" for s in w.segments), w.title
    for w in es:
        assert w.pace_zone == "E"
        assert w.pace_slow_s_km == t["E"]["slow_s_km"]
        assert w.pace_fast_s_km == t["E"]["fast_s_km"]
    # 质量课不受影响：T 仍单锚点
    ts = [w for w in res.workouts if w.kind == "T"]
    assert ts and all(w.pace_zone == "T" and w.pace_slow_s_km == t["T"] for w in ts)


def test_high_volume_pro_mode_easy_run_is_capped():
    """回归：高周量 + 职业双练 + 力量日时，剩余跑量曾被全塞进唯一填充日，
    出现 3–4 小时「轻松跑」（如 46.2km/222min）。动态轻松跑必须有 90 分钟硬上限。"""
    spec = _spec(pro_mode=True, strength_days=2, base_weekly_km=131.3, vdot=59.8,
                 target_seconds=4620, start_date=date(2026, 11, 12),
                 race_date=date(2027, 3, 10), long_run_weekday=5, run_days=6,
                 start_phase="final")
    res = generate_plan(spec)
    easy_durations = [w.duration_min or 0 for w in res.workouts if w.kind in ("E", "RECOVERY")]
    assert easy_durations
    assert max(easy_durations) <= 90.01, f"轻松/恢复跑不应超过 90 分钟，最大 {max(easy_durations)}"
    # 所有周都应有可执行的实际跑量（不能因为上限把周课表清空/塌掉）
    for wi, ws in _weeks_of(res).items():
        if wi >= res.total_weeks - 2:
            continue
        km = sum(w.distance_km or 0 for w in ws)
        assert km >= res.weekly_km[wi] * 0.75, f"week {wi}: {km:.1f} vs {res.weekly_km[wi]}"
        assert km <= res.weekly_km[wi] * 1.25, f"week {wi}: {km:.1f} vs {res.weekly_km[wi]}"


def test_quality_double_sessions_are_counted_for_pro_mode_balance():
    """职业模式：质量日第二练（双阈值下午段 T/I）是主训练量，必须计入周量平衡；
    不能把它漏出 used 后把省下的跑量再堆给填充日。"""
    spec = _spec(pro_mode=True, strength_days=2, base_weekly_km=131.3, vdot=59.8,
                 target_seconds=4620, start_date=date(2026, 11, 12),
                 race_date=date(2027, 3, 10), long_run_weekday=5, run_days=6,
                 start_phase="final")
    res = generate_plan(spec)
    by_date = _by_date(res)
    # 双阈值拆分日存在，且下午段按计划保留（T / I）
    assert any(len(ws) == 2 and ws[0].kind == "T1" and ws[1].kind in ("T", "I")
               for ws in by_date.values())
    # 没有任何 3 小时以上的轻松/恢复跑
    assert not [w for w in res.workouts if w.kind in ("E", "RECOVERY") and (w.duration_min or 0) > 90.01]


@pytest.mark.parametrize("base_km", [60, 85, 131.3])
@pytest.mark.parametrize("pro", [False, True])
def test_filler_easy_cap_across_configs(base_km, pro):
    spec = _spec(pro_mode=pro, strength_days=2, base_weekly_km=base_km, vdot=59.8,
                 target_seconds=4620, start_date=date(2026, 11, 12),
                 race_date=date(2027, 3, 10), long_run_weekday=5, run_days=6,
                 start_phase="final")
    res = generate_plan(spec)
    assert max((w.duration_min or 0) for w in res.workouts
               if w.kind in ("E", "RECOVERY")) <= 90.01


# ---------- 计划灵活度（参考 Garmin / COROS / 华为） ----------

def test_long_run_weekday_real_calendar_when_race_not_sunday():
    """比赛日不是周日时，长距离仍按用户所选真实星期落地（不再随周框架漂移）。"""
    res = generate_plan(_spec(race_date=date(2027, 3, 10), long_run_weekday=5,
                              start_date=date(2026, 11, 12), vdot=59.8,
                              base_weekly_km=60, target_seconds=4620,
                              start_phase="final", run_days=6))
    lrs = [w for w in res.workouts if w.kind == "LR"]
    assert lrs and all(w.date.weekday() == 5 for w in lrs)


@pytest.mark.parametrize("wd", [0, 2, 4, 5, 6])
def test_long_run_weekday_all_options(wd):
    res = generate_plan(_spec(long_run_weekday=wd))
    lrs = [w for w in res.workouts if w.kind == "LR"]
    assert lrs and all(w.date.weekday() == wd for w in lrs)


def test_custom_training_days_respected():
    """自定义训练日（周一/三/五/日）：所有非比赛周课程只落在所选星期上。"""
    days = (0, 2, 4, 6)   # 周一、周三、周五、周日
    res = generate_plan(_spec(training_days=days, strength_days=2))
    weeks = _weeks_of(res)
    for wi, ws in weeks.items():
        if wi == res.total_weeks - 1:
            continue
        assert all(w.date.weekday() in days for w in ws), f"week {wi} 出现训练日外的课程"
        lrs = [w for w in ws if w.kind == "LR"]
        assert len(lrs) == 1 and lrs[0].date.weekday() == 6
    res2 = generate_plan(_spec(training_days=(0, 2, 4)))
    assert any("少于 4 天" in x for x in res2.warnings)


def test_run_days_7_no_rest_day():
    res = generate_plan(_spec(run_days=7))
    weeks = _weeks_of(res)
    full = [ws for wi, ws in weeks.items() if wi < res.total_weeks - 1]
    for ws in full:
        assert len({w.date.weekday() for w in ws}) == 7


def test_ramp_pct_and_recovery_cadence():
    """周量递增与恢复周节奏可调：2+1 + 5% 与默认 3+1 + 10% 曲线不同。"""
    from runtrainer.domain.plan_engine import weekly_km_targets
    default = weekly_km_targets(8, 40, 60, 0)
    custom = weekly_km_targets(8, 40, 60, 0, ramp_pct=0.05, recovery_every=3)
    assert default == [40, 40, 40, 32.0, 44.0, 44.0, 44.0, 35.2]
    assert custom[:3] == [40, 40, 32.0]
    assert abs(custom[3] - 42.0) < 0.01
    assert abs(custom[5] - 42.0 * 0.8) < 0.01
    res = generate_plan(_spec(ramp_pct=0.5, recovery_every=12))
    assert res.ramp_pct == 0.15 and res.recovery_every == 5
    assert any("递增" in x and "钳制" in x for x in res.warnings)
    assert any("恢复周节奏" in x for x in res.warnings)


def test_flexible_options_keep_pro_mode_and_double_sessions():
    """新增灵活度不破坏职业双练：自定义节奏 + 真实星期下仍保留双阈值与二练。"""
    res = generate_plan(_spec(
        pro_mode=True, strength_days=2, base_weekly_km=80, vdot=55,
        target_seconds=4620, start_date=date(2026, 11, 12),
        race_date=date(2027, 3, 10), long_run_weekday=5, run_days=6,
        start_phase="final", ramp_pct=0.08, recovery_every=3))
    by_date = _by_date(res)
    assert any(len(ws) == 2 for ws in by_date.values())
    assert any(len(ws) == 2 and ws[0].kind == "T1" and ws[1].kind in ("T", "I")
               for ws in by_date.values())
    assert max((w.duration_min or 0) for w in res.workouts
               if w.kind in ("E", "RECOVERY")) <= 90.01
    lrs = [w for w in res.workouts if w.kind == "LR"]
    assert lrs and all(w.date.weekday() == 5 for w in lrs)
