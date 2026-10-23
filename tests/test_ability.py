"""能力预估：综合手表 VO2max / 配速-心率趋势 / 间歇能力 / 比赛成绩。"""
from __future__ import annotations

from datetime import timedelta

from runtrainer.domain import ability as ab
from runtrainer.domain import vdot as vd
from runtrainer.utils import dates


def _act(days_ago, pace_s_km, avg_hr, max_hr, dist_m, dur_s, name="轻松跑", structure=None):
    d = dates.today() - timedelta(days=days_ago)
    return {
        "name": name, "start_ts": dates.date_to_ts(d), "distance_m": dist_m,
        "duration_s": dur_s, "avg_pace_s_km": pace_s_km, "avg_hr": avg_hr,
        "max_hr": max_hr, "structure": structure or [],
    }


def test_empty_returns_no_vdot():
    est = ab.compute_ability([], None)
    assert est["vdot"] is None
    assert est["predictions"] is None
    assert est["evidence"] == []


def test_vo2max_only_uses_watch_reading():
    est = ab.compute_ability([], 55.0)
    assert est["vdot"] == 55.0
    assert est["predictions"]["5K"] < est["predictions"]["10K"] < est["predictions"]["半马"]
    assert any(ev["source"] == "garmin_vo2max" for ev in est["evidence"])


def test_race_is_hard_evidence_and_clamps_watch_overread():
    """比赛成绩是硬证据；手表读数虚高（63 vs 比赛等效约 53）时钳制到比赛 + 2。"""
    # 9.8km / 42:00，心率 180/190 = 94.7% ≥ 88% → 判定为 10K 比赛成绩
    acts = [_act(10, 259, 180, 190, 9800, 42 * 60)]
    race_vdot = round(vd.estimate_vdot(9800, 42 * 60), 1)
    est = ab.compute_ability(acts, 63.0)
    assert est["vdot"] is not None
    race_ev = next(ev for ev in est["evidence"] if ev["source"] == "recent_race")
    assert race_ev["vdot"] == race_vdot
    # 上限钳制：加权（手表 63 拉高）后不超过 race+2
    assert est["vdot"] <= race_ev["vdot"] + 2.1
    assert est["vdot"] >= race_ev["vdot"]  # 不会低于比赛成绩本身
    assert all(est["predictions"][k] > 0 for k in ("5K", "10K", "半马", "全马"))


def test_threshold_trend_from_pace_hr_regression():
    """配速-心率线性回归 → 88% HRmax 阈值配速 → VDOT 分量。"""
    # hr = -0.5 * pace + 300：pace 300 → 150；pace 260 → 170。HRmax=193 → 88%=170
    # 活动 max_hr 设 210：避免 hr/max_hr ≥ 0.88 把 10km 慢跑误判成比赛
    acts = []
    for i, (pace, hr) in enumerate([(310, 145), (300, 150), (295, 152.5), (290, 155),
                                    (280, 160), (270, 165), (265, 167.5), (260, 170)]):
        acts.append(_act(80 - i * 5, pace, hr, 210, 10000, 3000, name=f"跑 {i}"))
    est = ab.compute_ability(acts, None, profile_max_hr=193)
    thr = next(ev for ev in est["evidence"] if ev["source"] == "threshold_trend")
    # 88% × 193 = 169.84 → pace = (169.84 - 300) / -0.5 = 260.3 s/km
    assert abs(thr["pace_s_km"] - 260.3) < 2
    assert est["vdot"] is not None
    assert 45 < est["vdot"] < 62


def test_threshold_trend_robust_to_gps_and_hr_outliers():
    """GPS 漂移（假快配速）与心率异常低样本不应拉偏回归斜率。"""
    acts = []
    for i, (pace, hr) in enumerate([(310, 145), (300, 150), (295, 152.5), (290, 155),
                                    (280, 160), (270, 165), (265, 167.5), (260, 170)]):
        acts.append(_act(80 - i * 5, pace, hr, 210, 10000, 3000, name=f"跑 {i}"))
    # 两条失真样本：3:40/km @ 心率 110/119（传感器异常）——低于 HR 下限被剔除
    acts.append(_act(30, 220, 110, 210, 6000, 1400, name="漂移"))
    acts.append(_act(25, 242, 119, 210, 6000, 1600, name="漂移2"))
    est = ab.compute_ability(acts, None, profile_max_hr=193)
    thr = next(ev for ev in est["evidence"] if ev["source"] == "threshold_trend")
    assert abs(thr["pace_s_km"] - 260.3) < 3
    # 同样两条假样本若混入回归，阈值配速会被拉到明显更快（~3:40/km 外推）
    assert thr["pace_s_km"] > 255


def test_interval_ability_component():
    """含 work 段的活动 → 间歇能力分量（按 I 强度反算）。"""
    acts = [
        _act(5, 320, 140, 185, 8000, 43 * 60, structure=[
            {"type": "work", "distance_m": 800, "pace_s_km": 250, "avg_hr": 178},
            {"type": "rest", "distance_m": 400, "pace_s_km": 430, "avg_hr": 150},
            {"type": "work", "distance_m": 800, "pace_s_km": 252, "avg_hr": 179},
            {"type": "rest", "distance_m": 400, "pace_s_km": 432, "avg_hr": 151},
        ]),
    ]
    est = ab.compute_ability(acts, None, profile_max_hr=185)
    ev = next(ev for ev in est["evidence"] if ev["source"] == "interval_ability")
    assert ev["vdot"] > 0
    # 无比赛无手表读数：阈值趋势（1 条样本不足）无分量，间歇是唯一依据
    assert est["vdot"] == ev["vdot"]


def test_interval_rest_ratio_adjusts_vdot():
    """休息/快跑比 + 类型识别：休息越短 → 刺激类型越靠阈值侧、水平越高。"""
    # 两课快段配速相同但休息比不同：短休(0.2≤0.55)→乳酸阈值型按 T(88%)反算
    # （同配速在更低的强度 % 上成立 → 代表更高水平）；长休(0.67)→经典 I 组。
    base_t = ab._vdot_for_pace(250, vd.T_PCT)
    base_i = ab._vdot_for_pace(250, vd.I_PCT)
    short_rest = [
        _act(6, 320, 140, 185, 8000, 43 * 60, structure=[
            {"type": "work", "distance_m": 800, "elapsed_s": 200, "pace_s_km": 250, "avg_hr": 178},
            {"type": "rest", "distance_m": 200, "elapsed_s": 60, "pace_s_km": 400, "avg_hr": 150},
            {"type": "work", "distance_m": 800, "elapsed_s": 200, "pace_s_km": 252, "avg_hr": 179},
            {"type": "rest", "distance_m": 200, "elapsed_s": 60, "pace_s_km": 402, "avg_hr": 151},
            {"type": "work", "distance_m": 800, "elapsed_s": 200, "pace_s_km": 248, "avg_hr": 180},
        ]),
    ]
    long_rest = [
        _act(4, 320, 140, 185, 8000, 50 * 60, structure=[
            {"type": "work", "distance_m": 800, "elapsed_s": 200, "pace_s_km": 250, "avg_hr": 178},
            {"type": "rest", "distance_m": 400, "elapsed_s": 200, "pace_s_km": 450, "avg_hr": 148},
            {"type": "work", "distance_m": 800, "elapsed_s": 200, "pace_s_km": 252, "avg_hr": 179},
            {"type": "rest", "distance_m": 400, "elapsed_s": 200, "pace_s_km": 452, "avg_hr": 149},
            {"type": "work", "distance_m": 800, "elapsed_s": 200, "pace_s_km": 248, "avg_hr": 180},
        ]),
    ]
    # 短休息比 120/600=0.2 → 阈值型 ×(1+0.2×0.4)=1.08；
    # 长休息比 400/600=0.67 → 摄氧型 ×(1+0.2×(0.6−2/3))=×0.9867
    ev_short = ab.interval_ability(short_rest)
    ev_long = ab.interval_ability(long_rest)
    assert abs(ev_short["vdot"] - round(base_t * 1.08, 1)) < 0.21
    assert abs(ev_long["vdot"] - round(base_i * (1 + 0.2 * (0.6 - 400 / 600)), 1)) < 0.21
    assert ev_short["vdot"] > ev_long["vdot"]
    assert ev_short["rest_ratio"] == 0.2
    # 类型分项：短休 → threshold 型；长休（无心率依据）→ vo2max 型
    assert ev_short["types"]["threshold"]["n_workouts"] == 1
    assert "vo2max" not in ev_short["types"]
    assert "threshold" not in ev_long["types"]
    assert ev_long["types"]["vo2max"]["n_workouts"] == 1
    # 混合两课：加权中位按距今半衰期——长休课（4 天前）比短休课（6 天前）
    # 更近，近期训练优先，由长休课主导（旧中位聚合取上中位是短休课拉高）
    mixed = ab.interval_ability(short_rest + long_rest)
    assert mixed["n_workouts"] == 2
    assert abs(mixed["vdot"] - round(base_i * (1 + 0.2 * (0.6 - 400 / 600)), 1)) < 0.21


def test_interval_hr_gate_labels_high_hr_as_vo2max():
    """段落平均心率 ≥92% HRmax → 短休也判最大摄氧量型（心率铁证优先）。"""
    acts = [
        _act(5, 320, 140, 190, 8000, 43 * 60, structure=[
            {"type": "work", "distance_m": 1000, "elapsed_s": 250, "pace_s_km": 250, "avg_hr": 182},
            {"type": "rest", "distance_m": 200, "elapsed_s": 60, "pace_s_km": 400, "avg_hr": 150},
            {"type": "work", "distance_m": 1000, "elapsed_s": 250, "pace_s_km": 250, "avg_hr": 183},
            {"type": "rest", "distance_m": 200, "elapsed_s": 60, "pace_s_km": 400, "avg_hr": 150},
            {"type": "work", "distance_m": 1000, "elapsed_s": 250, "pace_s_km": 252, "avg_hr": 182},
        ]),
    ]
    ev = ab.interval_ability(acts, max_hr=190)  # 182/190 = 0.958 ≥ 0.92
    assert "threshold" not in ev["types"]
    assert ev["types"]["vo2max"]["n_workouts"] == 1


def test_hrr_pace_component():
    """储备心率对应配速：70% HRR 回归配速 → VDOT 分量。"""
    # HRR = (hr-50)/150；配速 = -222.2×HRR + 441.1（精确线性，70% HRR → 285.6）
    pairs = [(330, 125), (318.9, 132.5), (307.8, 140), (296.7, 147.5), (285.6, 155)]
    acts = [_act(40 - i * 5, pace, hr, 200, 10000, 3000, name=f"有氧 {i}")
            for i, (pace, hr) in enumerate(pairs)]
    est = ab.compute_ability(acts, None, profile_max_hr=200, rest_hr=50)
    ev = next(ev for ev in est["evidence"] if ev["source"] == "hrr_pace")
    # 70% HRR → 285.6s/km
    assert abs(ev["pace_s_km"] - 285.6) < 2
    assert ev["vdot"] > 0
    # 无比赛无手表：HRR 是唯一依据
    assert est["vdot"] == ev["vdot"]


def test_hrr_pace_skips_without_rest_hr():
    """缺静息心率 → 无 HRR 分量（不报错）。"""
    acts = [_act(40 - i, 300, 140, 200, 10000, 3000) for i in range(6)]
    est = ab.compute_ability(acts, None, profile_max_hr=200)
    assert not any(ev["source"] == "hrr_pace" for ev in est["evidence"])


def test_max_hr_estimate_falls_back_to_activities():
    """档案无 HRmax → 活动 max_hr 的 95 分位。"""
    acts = [_act(30 - i, 300, 150, 180 + i, 5000, 25 * 60) for i in range(10)]
    est = ab.compute_ability(acts, None)
    assert est["max_hr"] == 189  # 95 分位


def test_hr_trend_decline_adjusts_vdot_up():
    """同配速心率下降 → 有氧能力进步，VDOT 保守上调（封顶 +1.5）。"""
    acts = [
        # 早期（~3 个月前）：5:00/km 心率 155/153（同档同档期，180 天窗口 5 期时
        # 105/100 天前都在第 2 期——75/70 天前会踩 36 天期界被拆散）
        _act(105, 300, 155, 210, 10000, 3000, name="有氧 1"),
        _act(100, 301, 153, 210, 10000, 3000, name="有氧 2"),
        # 近期：同配速心率 149/147（降 6 bpm）
        _act(10, 300, 149, 210, 10000, 3000, name="有氧 3"),
        _act(5, 302, 147, 210, 10000, 3000, name="有氧 4"),
    ]
    est = ab.compute_ability(acts, 50.0)
    ev = next(ev for ev in est["evidence"] if ev["source"] == "hr_trend")
    assert ev["detail"].startswith("同配速（5:00/km）")
    assert abs(est["vdot"] - 51.5) < 0.01  # 50 + min(6×0.35, 1.5)


def test_hr_trend_rise_penalty_clamped():
    """同配速心率上升 → 退步/疲劳，惩罚保守（下限 -0.5，天气也会抬心率）。"""
    acts = [
        _act(105, 300, 149, 210, 10000, 3000, name="有氧 1"),
        _act(100, 301, 147, 210, 10000, 3000, name="有氧 2"),
        _act(10, 300, 155, 210, 10000, 3000, name="有氧 3"),
        _act(5, 302, 153, 210, 10000, 3000, name="有氧 4"),
    ]
    est = ab.compute_ability(acts, 50.0)
    next(ev for ev in est["evidence"] if ev["source"] == "hr_trend")
    assert abs(est["vdot"] - 49.5) < 0.01  # 50 - 0.5


def test_hr_trend_skips_without_comparable_periods():
    """只有单时期样本 → 无趋势调整，不虚增/虚减。"""
    acts = [_act(10 - i, 300, 150, 210, 10000, 3000) for i in range(4)]
    est = ab.compute_ability(acts, 50.0)
    assert not any(ev["source"] == "hr_trend" for ev in est["evidence"])
    assert est["vdot"] == 50.0

# ---- 近一年最佳成绩 / 训练保持度（第十四批）----
def _samples_km(km, pace_s_km, hr=160):
    """匀速跑：每 1 秒一个样本（距离≈km*1000 m）。"""
    spd = 1000.0 / pace_s_km
    # 每样本 1 秒、覆盖 spd 米 → 共需 km*1000/spd = km*pace_s_km 个样本
    return [{"t_offset_s": float(i), "hr": hr, "speed_mps": spd}
            for i in range(int(km * pace_s_km))]


def _yr_act(days_ago, dist_m, dur_s, avg_hr=None, max_hr=None,
            name="训练", aid=1, has_samples=False):
    d = dates.today() - timedelta(days=days_ago)
    return {"id": aid, "name": name, "start_ts": dates.date_to_ts(d),
            "date": d.isoformat(), "distance_m": dist_m, "duration_s": dur_s,
            "avg_pace_s_km": dur_s / dist_m * 1000 if dist_m else None,
            "avg_hr": avg_hr, "max_hr": max_hr, "has_samples": has_samples}


def test_year_bests_race_whole_run():
    """整场近似比赛（名称含 10k + 心率 0.89）→ 直接折算。"""
    acts = [_yr_act(20, 10000, 40 * 60, avg_hr=170, max_hr=190,
                    name="10K 比赛", aid=1)]
    out = ab.distance_bests(acts, None, max_hr=190)
    assert len(out) == 1 and out[0]["distance"] == "10K"
    assert out[0]["source"] == "race"
    assert abs(out[0]["best_seconds"] - 2400) < 5
    assert abs(out[0]["vdot"] - round(vd.estimate_vdot(10000, 2400), 1)) < 0.01


def test_year_bests_segment_from_long_run():
    """长跑滑窗切最快分段：10K@4:00 → 5K 最快 = 20:00、10K = 40:00。"""
    acts = [_yr_act(10, 10000, 40 * 60, name="长距离", aid=1, has_samples=True)]
    out = ab.distance_bests(acts, lambda aid: _samples_km(10, 240), max_hr=190)
    assert [b["distance"] for b in out] == ["5K", "10K"]
    assert out[0]["source"] == "effort"
    assert abs(out[0]["best_seconds"] - 1200) < 15  # 20:00 折算 5K
    assert abs(out[1]["best_seconds"] - 2400) < 15
    # 折算成绩与 VDOT 一致性：5K 20:00 等效 VDOT
    assert abs(out[0]["vdot"] - round(vd.estimate_vdot(5000, 1200), 1)) < 0.01


def test_year_bests_hr_gate_excludes_easy_segments():
    """低强度分段的平均心率 <82% 最大心率 → 不当最佳成绩。"""
    acts = [_yr_act(10, 10000, 40 * 60, avg_hr=130, max_hr=190,
                    name="放松跑", aid=1, has_samples=True)]
    samples = _samples_km(10, 240, hr=130)
    assert ab.distance_bests(acts, lambda aid: samples, max_hr=190) == []
    # 无最大心率参考时不设心率门（纯配速信息给最低限参考）
    assert len(ab.distance_bests(acts, lambda aid: samples, max_hr=None)) == 2


def test_year_bests_tt_admitted_via_own_peak():
    """真·全力测试跑（名称无比赛字样、对照档案 max 不足 90%）靠「当场峰值
    ≥88%」通道进入近一年最佳；阈值巡航过同门但等效 VDOT 更低被更快真成绩压住；
    放松跑两门都不满足被排除。（#4 真实库回归：18:31 5K/38:52 10K 计时曾因只
    对照档案 201 被全拒，卡片退回分段投影 21:11/42:39）"""
    acts = [
        _yr_act(140, 5000, 18 * 60 + 31, avg_hr=173, max_hr=182,   # 5K 计时 own .95
                name="操场跑步", aid=1),
        _yr_act(120, 9620, 38 * 60 + 52, avg_hr=159, max_hr=180,   # 10K 计时 own .88
                name="操场跑步", aid=2),
        _yr_act(100, 10400, 44 * 60 + 9, avg_hr=171, max_hr=184,   # 阈值巡航 own .93
                name="基础训练", aid=3),
        _yr_act(90, 10000, 60 * 60, avg_hr=130, max_hr=190,        # 放松跑 own .68
                name="放松跑", aid=4),
    ]
    out = ab.distance_bests(acts, None, max_hr=201)
    by = {b["distance"]: b for b in out}
    assert set(by) == {"5K", "10K"}
    assert by["5K"]["source"] == "race"
    assert abs(by["5K"]["best_seconds"] - 1111) < 5
    assert abs(by["5K"]["vdot"] - round(vd.estimate_vdot(5000, 1111), 1)) < 0.1
    # 阈值巡航（10.4km 44:09）与 10K 计时同距离竞争：计时 2332s 更快胜出
    assert abs(by["10K"]["best_seconds"] - 2332) < 5
    # 放松跑不出现在任何距离
    assert not any(b["distance"] == "半马" for b in out)


def test_year_bests_interval_session_not_whole_run():
    """间歇结构（≥2 组 work + rest）的总耗时含休息，不算整场成绩；
    无分段样本时不产出任何距离。"""
    acts = [_yr_act(10, 10000, 50 * 60, avg_hr=175, max_hr=195,
                    name="间歇训练", aid=1)]
    acts[0]["structure"] = [
        {"type": "work", "distance_m": 1000, "elapsed_s": 240},
        {"type": "rest", "elapsed_s": 120}] * 5
    assert ab.distance_bests(acts, None, max_hr=201) == []
    # 同形态但连续跑（无分段）则按当场峰值通道正常录取
    acts[0]["structure"] = []
    out = ab.distance_bests(acts, None, max_hr=201)
    assert len(out) == 1 and out[0]["distance"] == "10K"
    assert out[0]["best_seconds"] == 50 * 60


def test_year_bests_effort_beats_race_when_faster():
    """同日段证据取等效 VDOT 更高者：快分段覆盖慢比赛。"""
    races = [_yr_act(5, 10000, 43 * 60, avg_hr=175, max_hr=190,
                     name="10K 比赛", aid=1)]
    fast = _yr_act(3, 12000, 50 * 60, name="节奏跑", aid=2, has_samples=True)
    loader = {1: None, 2: _samples_km(12, 235, hr=165)}
    out = ab.distance_bests(races + [fast],
                            lambda aid: loader[aid], max_hr=190)
    ten = next(b for b in out if b["distance"] == "10K")
    assert ten["source"] == "effort"
    assert ten["best_seconds"] < 43 * 60


def test_consistency_weeks_and_recent_vs_year():
    """保持度：近 7 天天天跑（10km）+ 40/90 天前各一次 → 周活跃率 & 跑量对比。"""
    acts = []
    for days_ago in range(7):
        acts.append(_yr_act(days_ago, 10000, 3000, aid=100 + days_ago))
    acts.append(_yr_act(40, 8000, 2400, aid=200))
    acts.append(_yr_act(90, 5000, 1500, aid=201))
    c = ab.training_consistency(acts)
    span = 90 // 7 + 1  # 首次跑步到今天的周数
    assert c["total_weeks"] == span
    assert c["run_weeks"] == 3  # 最近 1 周 + 40 天周 + 90 天周
    assert c["run_week_pct"] == round(3 / span * 100)
    year_avg = (7 * 10 + 8 + 5) / span
    assert abs(c["recent_4w_avg_km"] - 7 * 10 / 4) < 0.01
    assert c["recent_vs_year_pct"] == round(7 * 10 / 4 / year_avg * 100)


# ---- 第十五批：PB 参与预估 / 间歇类型 / 各区配速表 ----
def _yr_pb(days_ago, label, best_s, vdot_val=None):
    d = dates.today() - timedelta(days=days_ago)
    return {"distance": label, "best_seconds": best_s, "date": d.isoformat(),
            "source": "race", "vdot": vdot_val or round(vd.estimate_vdot(
                5000 if label == "5K" else 10000, best_s), 1)}


def test_year_best_boost_lifts_estimate():
    """近一年 PB 高于当前估计 → 按差距×0.35 加分（受封顶约束），并出证据。"""
    pb = _yr_pb(90, "5K", 18 * 60 + 20)  # 5K 18:20 → VDOT 明显高于 50
    est = ab.compute_ability([], 50.0, year_bests=[pb])
    ev = next(e for e in est["evidence"] if e["source"] == "year_best")
    gap = pb["vdot"] - 50.0
    expect = 50.0 + min(gap * ab.PB_WEIGHT, ab.PB_BOOST_CAP)
    assert abs(est["vdot"] - round(expect, 1)) < 0.11
    assert "近一年最佳 5K" in ev["detail"]
    # 差距小于门槛 → 不加分
    est2 = ab.compute_ability([], 50.0, year_bests=[_yr_pb(90, "5K", 18 * 60 + 20,
                                                           vdot_val=50.1)])
    assert not any(e["source"] == "year_best" for e in est2["evidence"])
    assert est2["vdot"] == 50.0


def test_year_best_boost_decays_with_age_and_no_double_count():
    """PB 越久越软（一年前衰减到 0.35）；与近期比赛同一条记录不重复计。"""
    # 300 天前的 PB：recency ≈ 1 − 0.65×(300−180)/184 ≈ 0.58
    old = _yr_pb(300, "10K", 36 * 60)  # 10K 36:00 → VDOT 明显高于 50
    est = ab.compute_ability([], 50.0, year_bests=[old])
    ev = next(e for e in est["evidence"] if e["source"] == "year_best")
    gap = old["vdot"] - 50.0
    recency = 1.0 - 0.65 * (300 - 180) / (ab.PB_DECAY_DAYS - ab.PB_FULL_RECENT_DAYS)
    assert abs(est["vdot"] - round(50.0 + min(gap * ab.PB_WEIGHT * recency,
                                              ab.PB_BOOST_CAP), 1)) < 0.11
    # 近期比赛已在分量内：等效 VDOT 相同的 PB 不重复加分
    race_act = [_yr_act(10, 10000, 36 * 60, avg_hr=170, max_hr=190, name="10K 比赛")]
    same = _yr_pb(10, "10K", 36 * 60)
    est2 = ab.compute_ability(race_act, 63.0, year_bests=[same])
    assert not any(e["source"] == "year_best" for e in est2["evidence"])


def test_cruise_ability_substitutes_threshold_slot():
    """回归缺样本时：连续节奏跑（15–60min、84–94% HRmax）递补阈值分量。"""
    acts = []
    for days_ago, pace, hr in [(20, 260, 172), (15, 258, 174), (10, 262, 170)]:
        # 8.6km 匀速 38min ≈ 4:20/km（不在标准比赛距离带内）；avg_hr 170/193≈0.88–0.90
        acts.append(_act(days_ago, pace, hr, 193, 8600, 38 * 60, name="节奏跑"))
    est = ab.compute_ability(acts, None, profile_max_hr=193)
    ev = next(e for e in est["evidence"] if e["source"] == "cruise_ability")
    assert 2 < ev["vdot"] < 60
    assert "节奏/巡航跑" in ev["detail"]
    # 强度不足（心率 <84%）不认作巡航课
    easy = [_act(10, 300, 140, 193, 8600, 38 * 60, name="轻松跑")]
    est2 = ab.compute_ability(easy, None, profile_max_hr=193)
    assert not any(e["source"] == "cruise_ability" for e in est2["evidence"])


def test_zones_table_in_result_and_anchors():
    """水平预估返回 5 区间配速表（原书 E/M/T/I/R，不单列恢复跑）。"""
    est = ab.compute_ability([], 50.0)
    zones = est["zones"]
    assert zones is not None and len(zones) == 5
    keys = [z["key"] for z in zones]
    assert keys == ["easy", "aerobic", "threshold", "vo2max", "anaerobic"]
    by_key = {z["key"]: z for z in zones}
    assert by_key["threshold"]["pct_lo"] <= vd.T_PCT <= by_key["threshold"]["pct_hi"]
    assert by_key["vo2max"]["pct_lo"] <= vd.I_PCT <= by_key["vo2max"]["pct_hi"]
    # 区间上下界＝原书强度带（不再等于锚点）：锚点落在自己那条带里即可
    assert by_key["aerobic"]["pct_lo"] <= vd.M_PCT <= by_key["aerobic"]["pct_hi"]
    assert by_key["anaerobic"]["pct_lo"] <= vd.R_PCT <= by_key["anaerobic"]["pct_hi"]
    # 配速随强度单调变快（低 % 慢、高 % 快）
    paces = [z["pace_fast_s_km"] for z in zones]
    assert paces == sorted(paces, reverse=True)
    # 与 E 区表一致：轻松区上限 = E 上限配速
    tbl = vd.pace_table(50.0)
    assert by_key["easy"]["pace_fast_s_km"] == tbl["E"]["fast_s_km"]
    # 无依据时不返回配速表
    assert ab.compute_ability([], None)["zones"] is None


# ---- 第十六批：最近训练数据（课程内容/配速/心率/完成情况）主导预估 ----

def _plan_w(days_ago, kind="T", status="completed"):
    """构造计划课行（date 为距今天数，kind/status 关键字段）。"""
    d = dates.today() - timedelta(days=days_ago)
    return {"kind": kind, "date": d.isoformat(), "status": status}


def test_quality_execution_counts_quality_kinds_in_window():
    """只统计近 8 周已到训练日的质量课（T/I/R/TUNEUP）；轻松跑/未来/
    超窗不算，completed 计入完成。"""
    ws = [_plan_w(7, "T"), _plan_w(10, "I"), _plan_w(3, "R", "skipped"),
          _plan_w(4, "E"),            # 轻松跑不是质量课
          _plan_w(2, "TUNEUP", "skipped"),
          _plan_w(80, "T"),           # 超出 8 周窗口
          _plan_w(-2, "I")]           # 未来课（还没到训练日）
    r = ab.quality_execution(ws)
    # 窗口内质量课：T(✓)/I(✓)/R(✗)/TUNEUP(✗) → 2/4 = 0.5
    assert r == {"done": 2, "total": 4, "ratio": 0.5}
    # 样本不足 → None（不参与调整）
    assert ab.quality_execution([]) is None
    assert ab.quality_execution([_plan_w(3, "I")]) is None


def test_plan_execution_poor_compliance_lowers_estimate():
    """完成情况参与预估：质量课完成率 1/4 → 估计下调 0.7 VDOT + 证据入列。"""
    est = ab.compute_ability([], 50.0,
                             plan_exec={"done": 1, "total": 4, "ratio": 0.25})
    # (0.25 − 0.7) × 1.6 = −0.72 → round(−0.72, 1) 后 49.3
    assert est["vdot"] == round(50.0 + (0.25 - 0.7) * ab.QUALITY_K, 1)
    ev = next(e for e in est["evidence"] if e["source"] == "plan_execution")
    assert "1/4" in ev["detail"] and "25%" in ev["detail"]
    assert ev["vdot"] == est["vdot"]


def test_plan_execution_full_compliance_boosts_slightly():
    """质量课全部完成 → 小幅上调（0.7×1.6=1.12 超出封顶，按封顶 +0.6）。"""
    est = ab.compute_ability([], 50.0,
                             plan_exec={"done": 5, "total": 5, "ratio": 1.0})
    # 1.0 → 未超上限前 (1−0.7)×1.6=0.48 ≤0.6 不触发钳制
    assert est["vdot"] == round(50.0 + (1.0 - 0.7) * ab.QUALITY_K, 1)
    assert any(e["source"] == "plan_execution" for e in est["evidence"])


def test_training_components_dominate_without_race():
    """无比赛时训练分量主导：明显偏弱的阈值训练（回归 vdot≈41）会把虚高的
    手表读数（55）大幅拉低——而不是旧逻辑的读数占大头只微调。"""
    # hr = −0.4×pace + 302：88%×193=169.84 → 阈值配速 ≈ 330 s/km（5:30，VDOT≈41）
    acts = []
    for i, (pace, hr) in enumerate([(410, 138), (400, 142), (390, 146), (380, 150),
                                    (370, 154), (360, 158), (350, 162), (340, 166)]):
        acts.append(_act(80 - i * 5, pace, hr, 210, 9000, 3600, name=f"跑 {i}"))
    est = ab.compute_ability(acts, 55.0, profile_max_hr=193)
    thr = next(ev for ev in est["evidence"] if ev["source"] == "threshold_trend")
    assert thr["vdot"] < 45  # 训练端确实弱（对照物：手表虚高 55）
    # 结果贴住训练端而非读数端：新权重（阈值 0.32/专项课 0.22 无专项课时
    # 归一化 ≈0.73 vs 读数 0.12→0.27）下加权 ≈41.4，距训练端 ~5 分、距
    # 读数 ~13 分；旧权重（读数 0.40 vs 阈值 0.28）结果 ≈49 距读数仅 6 分
    assert est["vdot"] is not None
    assert est["vdot"] < 45.0
    assert abs(est["vdot"] - thr["vdot"]) < abs(55.0 - est["vdot"])


# ---- 第十七批：专项区间强度课分量 + 上限条件放松 + 读取侧自动完成 ----

def _q(pace, days_ago, hr=165, dur_s=2400, name="强度课", dist_m=9000):
    """阈值带内匀速强度课（非比赛距离带、非间歇）：9km 40min @ hr/max≈0.855。"""
    return _act(days_ago, pace, hr, 210, dist_m, dur_s, name=name)


def test_quality_workouts_component_without_race():
    """近一月连续阈值带强度课（无比赛）→ quality 分量独立进预估，中位配速为准。"""
    acts = [_q(250, d) for d in (1, 3, 6)]
    est = ab.compute_ability(acts, None, profile_max_hr=193)
    q_ev = next(ev for ev in est["evidence"] if ev["source"] == "quality_workouts")
    expect = ab._vdot_for_pace(250, vd.T_PCT)
    assert abs(q_ev["vdot"] - expect) < 0.2
    assert "3 堂" in q_ev["detail"] and "82–95% HRmax" in q_ev["detail"]
    assert est["vdot"] == q_ev["vdot"]      # 唯一取值分量即最终水平


def test_quality_hr_floor_accepts_82_84_percent():
    """真实用户阈值课整场均心率常落 82–84%（真实库 166–171/201≈0.83）——
    心率带下沿必须接住这类课，84% 会整批漏掉让分量休眠。"""
    acts = [_q(258, d, hr=h) for d, h in ((1, 159), (3, 161), (6, 160))]  # /193≈0.82–0.83
    est = ab.compute_ability(acts, None, profile_max_hr=193)
    q_ev = next(ev for ev in est["evidence"] if ev["source"] == "quality_workouts")
    assert "3 堂" in q_ev["detail"] and est["vdot"] == q_ev["vdot"]
    # 再往下沿 80%（M 带顶之下）的轻松跑不算强度证据
    easy = [_q(330, d, hr=h) for d, h in ((1, 155), (3, 154), (6, 153))]  # /193≈0.79–0.80
    est2 = ab.compute_ability(easy, None, profile_max_hr=193)
    assert not any(ev["source"] == "quality_workouts" for ev in est2["evidence"])


def test_quality_evidence_requires_recent_samples():
    """样本须在近一月内：两个月前的旧强度课不参与（「当下水平」只看近况）。"""
    acts = [_q(250, d) for d in (3, 5, 45)]
    est = ab.compute_ability(acts, None, profile_max_hr=193, as_of=dates.today())
    assert not any(e["source"] == "quality_workouts" for e in est["evidence"])


def test_quality_can_lift_stale_race_cap():
    """条件放松上限：旧比赛等效+2 是默认上限；近一月强度课中位明显更高
    （≥3 堂稳定样本）→ 按训练证据抬线，封顶=min(未封顶加权, 训练中位+1)。"""
    acts = [_q(250, d) for d in (1, 3, 6)]
    # 20 天前的 10K 测试赛（等效 VDOT 明显低于当前强度课）
    acts.append(_act(20, 300, 180, 210, 10000, 3000, name="10K 测试赛"))
    est = ab.compute_ability(acts, None, profile_max_hr=193)
    race_ev = next(ev for ev in est["evidence"] if ev["source"] == "recent_race")
    q_ev = next(ev for ev in est["evidence"] if ev["source"] == "quality_workouts")
    cap = race_ev["vdot"] + 2.0
    assert est["vdot"] > cap + 0.05                 # 抬线成功
    assert est["vdot"] <= q_ev["vdot"] + 1.0 + 0.05  # 不逐课追高
    cap_ev = next(ev for ev in est["evidence"] if ev["source"] == "cap_check")
    assert "抬线" in cap_ev["detail"] or "放松" in cap_ev["detail"]


def test_quality_weak_keeps_race_hard_cap():
    """训练证据未越线时维持硬上限：专项课配速（5:00+）低于比赛水平 →
    不被抬线（防虚高读数越过跑过的成绩），且不做多余上限提示。"""
    acts = [_q(380, d) for d in (1, 3, 6)]          # 明显偏慢的“强度课”
    acts.append(_act(20, 300, 180, 210, 10000, 3000, name="10K 测试赛"))
    est = ab.compute_ability(acts, None, profile_max_hr=193)
    race_ev = next(ev for ev in est["evidence"] if ev["source"] == "recent_race")
    cap = race_ev["vdot"] + 2.0
    assert est["vdot"] <= cap + 0.05
    assert not any(e["source"] == "cap_check" for e in est["evidence"])


def test_quality_execution_counts_auto_matched():
    """读取侧自动完成并入完成统计：completed 直计，auto_done 集内且非
    skipped/力量课计完成；skipped 不因当天有跑而复活。"""
    d = dates.today() - timedelta(days=10)
    rows = [
        {"id": 1, "kind": "T", "status": "completed", "date": d.isoformat()},
        {"id": 2, "kind": "T", "status": "planned", "date": d.isoformat()},
        {"id": 3, "kind": "I", "status": "skipped", "date": d.isoformat()},
        {"id": 4, "kind": "TUNEUP", "status": "planned", "date": d.isoformat()},
        {"id": 5, "kind": "E", "status": "planned", "date": d.isoformat()},
    ]
    r0 = ab.quality_execution(rows)                       # 无自动判定：仅手动
    assert r0 == {"done": 1, "total": 4, "ratio": 0.25}
    r1 = ab.quality_execution(rows, auto_done={2, 4})
    assert r1 == {"done": 3, "total": 4, "ratio": 0.75}
    r2 = ab.quality_execution(rows, auto_done={3})        # skipped 不算
    assert r2["done"] == 1 and r2["total"] == 4


# ---- 第十八批：时间衰减权重 / 比赛时效 / 近月最快分段 ----

def test_recency_and_weighted_median_helpers():
    """半衰期权重与加权中位：今天 1.0、一个半衰期 0.5；权重过半者胜。"""
    assert ab._recency(0, 28) == 1.0
    assert abs(ab._recency(28, 28) - 0.5) < 1e-12
    assert abs(ab._recency(56, 28) - 0.25) < 1e-12
    assert ab._weighted_median([10, 20], [1, 1]) == 10       # 等权 → 靠前中位
    assert ab._weighted_median([10, 20], [0.9, 0.1]) == 10   # 权重过半者胜
    assert ab._weighted_median([5, 15, 25], [1, 1, 1]) == 15


def test_trend_recency_weights_recent_block():
    """阈值回归按半衰期加权：旧慢段（斜率 −0.4）+ 新快段（斜率 −0.5）混合时
    近期块权重过半，结果 ≈ 仅近期块回归的 281.3 s/km；近期样本不足时
    保持保守（≈ 旧段单独回归 350.4）。"""
    acts = [_act(80 - i * 5, p, h, 210, 10000, 3000, name=f"旧跑 {i}")
            for i, (p, h) in enumerate(
                [(460, 126), (450, 130), (440, 134), (430, 138),
                 (420, 142), (410, 146)])]
    acts += [_act(14 - i * 2, p, h, 210, 10000, 3000, name=f"新跑 {i}")
             for i, (p, h) in enumerate(
                 [(331, 145), (321, 150), (311, 155), (301, 160),
                  (291, 165), (283, 169)])]
    est = ab.compute_ability(acts, None, profile_max_hr=193)
    thr = next(ev for ev in est["evidence"] if ev["source"] == "threshold_trend")
    # 88%×193=169.84 → 近期线 (169.84−310.5)/(−0.5)=281.3；旧线 350.4
    assert abs(thr["pace_s_km"] - 281.3) < 2
    assert thr["pace_s_km"] < 350.4 - 40
    # 3 条近期快样本同时落在专项课心率带（82–95%）→ quality 分量参与
    # （无比赛权重表：阈值 0.30 / 专项课 0.20），结果仍明显快于旧段水平
    q_ev = next(ev for ev in est["evidence"] if ev["source"] == "quality_workouts")
    assert abs(est["vdot"] - round((thr["vdot"] * 0.30 + q_ev["vdot"] * 0.20) / 0.50, 1)) < 0.11
    assert est["vdot"] < 45
    # 反向：只有 2 条近期快样本 → 权重不足过半，仍由旧段主导（防单次漂移）
    acts2 = [_act(80 - i * 5, p, h, 210, 10000, 3000, name=f"旧跑 {i}")
             for i, (p, h) in enumerate(
                 [(460, 126), (450, 130), (440, 134), (430, 138),
                  (420, 142), (410, 146), (400, 150), (390, 154)])]
    acts2 += [_act(5, 291, 165, 210, 10000, 3000, name="新跑 a"),
              _act(3, 283, 169, 210, 10000, 3000, name="新跑 b")]
    est2 = ab.compute_ability(acts2, None, profile_max_hr=193)
    thr2 = next(ev for ev in est2["evidence"] if ev["source"] == "threshold_trend")
    assert abs(thr2["pace_s_km"] - 350.4) < 2


def test_trend_weighting_keeps_outlier_robustness():
    """加权回归仍抗离群：心率异常低的假样本即使最近（权重最高），坏对
    总权重仍低于一半——回归不被拉偏。"""
    acts = []
    for i, (pace, hr) in enumerate([(310, 145), (300, 150), (295, 152.5), (290, 155),
                                    (280, 160), (270, 165), (265, 167.5), (260, 170)]):
        acts.append(_act(80 - i * 5, pace, hr, 210, 10000, 3000, name=f"跑 {i}"))
    # 5/3 天前（半衰期权重最高）的心率异常样本：配速在窗口内、心率远低于真值
    acts.append(_act(5, 300, 110, 210, 6000, 1400, name="心率漂移"))
    acts.append(_act(3, 306, 115, 210, 6000, 1600, name="心率漂移2"))
    est = ab.compute_ability(acts, None, profile_max_hr=193)
    thr = next(ev for ev in est["evidence"] if ev["source"] == "threshold_trend")
    # 88%×193=169.84 → 真线 (169.84−300)/(−0.5)=260.3
    assert abs(thr["pace_s_km"] - 260.3) < 3
    assert thr["pace_s_km"] > 255


def test_interval_recent_workout_dominates():
    """间歇分量近期课主导：3 堂 60–90 天前的旧慢课 + 1 堂 4 天前的新快课
    → 加权中位（半衰期 30 天）落到新快课水平（旧课权重 0.55 < 一半）。"""
    slow = [{"type": "work", "distance_m": 800, "elapsed_s": 232, "pace_s_km": 290},
            {"type": "work", "distance_m": 800, "elapsed_s": 233, "pace_s_km": 291},
            {"type": "work", "distance_m": 800, "elapsed_s": 231, "pace_s_km": 289}]
    fast = [{"type": "work", "distance_m": 800, "elapsed_s": 200, "pace_s_km": 250},
            {"type": "work", "distance_m": 800, "elapsed_s": 201, "pace_s_km": 251},
            {"type": "work", "distance_m": 800, "elapsed_s": 199, "pace_s_km": 249}]
    acts = [_act(90, 320, 140, 185, 8000, 43 * 60, structure=slow),
            _act(75, 320, 140, 185, 8000, 43 * 60, structure=slow),
            _act(60, 320, 140, 185, 8000, 43 * 60, structure=slow),
            _act(4, 320, 140, 185, 8000, 43 * 60, structure=fast)]
    ev = ab.interval_ability(acts)
    recent_v = round(ab._vdot_for_pace(250, vd.I_PCT), 1)
    assert abs(ev["vdot"] - recent_v) < 0.2
    assert ev["n_workouts"] == 4


def test_race_weight_decays_with_age():
    """比赛权重随龄衰减：同一条 10K（42:00，等效 47.9）在 10 天前 vs
    150 天前，对照另一个在场分量（近一月最快分段 40.0，比比赛慢）——
    新比赛权重 0.28 拉得狠，旧比赛衰减到 0.16、向心力更弱，结果更靠近
    分段；文案标注时间衰减。手表读数 50.0 不参与加权（新语义：只在没有
    其它分量时兜底）。"""
    d = dates.today() - timedelta(days=10)
    eff = {"distance": "10K", "best_seconds": 2400, "date": d.isoformat(),
           "source": "effort", "vdot": 40.0}

    def est_for(days_ago):
        return ab.compute_ability(
            [_act(days_ago, 259, 182, 200, 9800, 42 * 60)], 50.0,
            year_bests=[eff])
    est_new = est_for(10)
    est_old = est_for(150)
    race_vdot = round(vd.estimate_vdot(9800, 42 * 60), 1)
    # 分段 40.0 是向下拉的锚：新比赛（权重 0.28）拉得狠，结果更贴比赛；
    # 旧比赛（150 天 → 0.16）向心力更弱，结果更贴分段
    assert abs(est_new["vdot"] - race_vdot) < abs(est_old["vdot"] - race_vdot)
    assert abs(est_old["vdot"] - 40.0) < abs(est_new["vdot"] - 40.0)
    assert est_old["vdot"] < est_new["vdot"]
    assert not any(e["source"] == "garmin_vo2max" for e in est_new["evidence"])
    ev_new = next(e for e in est_new["evidence"] if e["source"] == "recent_race")
    assert "衰减" not in ev_new["detail"]
    ev_old = next(e for e in est_old["evidence"] if e["source"] == "recent_race")
    assert "衰减" in ev_old["detail"]


def test_old_race_cap_relaxes_with_age():
    """旧比赛上限按时间放宽：150 天前 10K（55:00，VDOT≈34.9）+ 近期
    5:45/km 强度课（VDOT≈34.4）+ 3:25/km 间歇课（VDOT≈58）→ 加权远超
    旧规则 +2 上限，被钳到放宽后的上限（+3.125）。手表读数 63 已不参与
    加权（新语义：只在没有其它分量时兜底——旧版靠虚高读数把加权顶过
    上限的场景已不存在，由真实训练证据替代）。"""
    acts = [_q(345, d) for d in (1, 3, 6)]
    acts.append(_act(150, 337, 182, 200, 9800, 55 * 60))  # 10K 55:00 ≈ VDOT 34.9
    acts.append(_interval_act(4, pace=205))  # work 段 3:25/km → 间歇分量 ≈58
    est = ab.compute_ability(acts, 63.0, profile_max_hr=193)
    race_ev = next(ev for ev in est["evidence"] if ev["source"] == "recent_race")
    slack = ab.RACE_CAP_BASE + ab.RACE_CAP_GROW * (150 - ab.RACE_FULL_DAYS) / ab.RACE_CAP_GROW_DAYS
    assert abs(slack - 3.125) < 1e-9
    cap = race_ev["vdot"] + slack
    # 在场分量 = 旧比赛 / 巡航阈值 / 间歇 / 专项课——读数 63 被兜底规则剔除
    assert {c["kind"] for c in est["components"]} == \
        {"race", "threshold", "interval", "quality"}
    # 未封顶加权（比赛 0.16 / 阈值 0.22 / 间歇 0.12 / 专项课 0.16）超过放宽上限
    weighted = round(sum(c["vdot"] * c["weight"] for c in est["components"])
                     / sum(c["weight"] for c in est["components"]), 1)
    assert weighted > cap
    assert abs(est["vdot"] - round(cap, 1)) < 0.11
    # 旧规则 race+2 已挡不住——上限本身随比赛变旧而抬升
    assert est["vdot"] > race_ev["vdot"] + ab.RACE_CAP_BASE + 0.05
    assert not any(ev["source"] == "garmin_vo2max" for ev in est["evidence"])
    cap_ev = next(ev for ev in est["evidence"] if ev["source"] == "cap_check")
    assert "放宽" in cap_ev["detail"]


def test_recent_efforts_component_boosts_estimate():
    """近一月长跑最快分段（effort）作为独立分量参与预估并出证据。"""
    d = dates.today() - timedelta(days=10)
    eff = {"distance": "10K", "best_seconds": 2400, "date": d.isoformat(),
           "source": "effort", "vdot": 50.5}
    est = ab.compute_ability([], 50.0, year_bests=[eff])
    ev = next(e for e in est["evidence"] if e["source"] == "recent_efforts")
    assert "最快分段" in ev["detail"] and "10K" in ev["detail"]
    # 新语义：手表读数只在没有其它分量时兜底——分段在场时读数不参与，
    # 估计 = 分段本身（旧版 (50×0.10+50.5×0.15)/0.25 = 50.3 的摊薄已废除）
    assert abs(est["vdot"] - 50.5) < 0.11
    assert est["vdot"] > 50.0
    assert not any(e["source"] == "garmin_vo2max" for e in est["evidence"])


def test_stale_efforts_not_used():
    """最快分段超过 30 天窗口 → 不进预估分量（旧分段不代表当下水平）；
    PB 加成是另一条通路，一年内的记录仍按 PB 规则计。"""
    d = dates.today() - timedelta(days=60)
    eff = {"distance": "10K", "best_seconds": 2400, "date": d.isoformat(),
           "source": "effort", "vdot": 55.0}
    est = ab.compute_ability([], 50.0, year_bests=[eff])
    assert not any(e["source"] == "recent_efforts" for e in est["evidence"])
    # PB 加成仍生效：gap 5.0×0.35=1.75 → 封顶 +1.5 → 51.5
    assert est["vdot"] == 51.5


# ---- 「一键评估」口径：最近三周窗口 + 间歇/速度能力占大头 ----


def _interval_act(days_ago=5, pace=250):
    return _act(days_ago, 320, 140, 185, 8000, 43 * 60, name="间歇训练", structure=[
        {"type": "work", "distance_m": 800, "pace_s_km": pace, "avg_hr": 178},
        {"type": "rest", "distance_m": 400, "pace_s_km": 430, "avg_hr": 150},
        {"type": "work", "distance_m": 800, "pace_s_km": pace + 2, "avg_hr": 179},
        {"type": "rest", "distance_m": 400, "pace_s_km": 432, "avg_hr": 151},
    ])


def test_quick_weights_make_interval_dominant():
    """同一批数据（间歇课 + 慢速分段锚点）：快评口径下间歇权重 0.34
    （vs 默认无比赛重排 0.16）更被间歇主导——测的是「被间歇主导」，
    不是「一定变快」。两种口径的手表读数都已不参与（新语义：只在没有
    其它分量时兜底）。"""
    d = dates.today() - timedelta(days=10)
    eff = {"distance": "10K", "best_seconds": 2400, "date": d.isoformat(),
           "source": "effort", "vdot": 10.0}
    acts = [_interval_act()]
    base = ab.compute_ability(acts, 50.0, profile_max_hr=185, year_bests=[eff])
    quick = ab.compute_ability(acts, 50.0, profile_max_hr=185, year_bests=[eff],
                               weight_profile=ab.QUICK_WEIGHTS)
    iv = next(e for e in quick["evidence"] if e["source"] == "interval_ability")
    assert abs(quick["vdot"] - iv["vdot"]) < abs(base["vdot"] - iv["vdot"])
    assert quick["vdot"] > base["vdot"]
    assert quick["vdot"] != base["vdot"]
    assert not any(e["source"] == "garmin_vo2max" for e in base["evidence"])
    assert not any(e["source"] == "garmin_vo2max" for e in quick["evidence"])


def test_quick_weights_drop_watch_reading_when_training_evidence_present():
    """手表读数只作底数：有训练分量在场时不参与加权——否则稀疏的间歇/分段
    分量一缺席，归一化就把大头让给最不可信的读数（真实库曾算出 58.7，
    而同年比赛/PB 硬证据只有 ~54）。"""
    acts = [_interval_act()]
    est = ab.compute_ability(acts, 68.0, profile_max_hr=185,
                             weight_profile=ab.QUICK_WEIGHTS)
    assert not any(e["source"] == "garmin_vo2max" for e in est["evidence"])
    iv = next(e for e in est["evidence"] if e["source"] == "interval_ability")
    assert est["vdot"] == iv["vdot"]      # 读数 68 完全不参与
    assert est["vdot"] < 60.0


def test_quick_weights_keep_watch_reading_as_last_resort():
    """没有任何训练分量时（新手只有手表读数）读数仍兜底，不返回空。"""
    est = ab.compute_ability([], 68.0, weight_profile=ab.QUICK_WEIGHTS)
    assert est["vdot"] == 68.0
    assert any(e["source"] == "garmin_vo2max" for e in est["evidence"])


def test_quick_weights_without_interval_fall_to_efforts():
    """没有带 work/rest 分段的间歇课时，间歇槽缺席 → _weighted 归一化把
    权重让给「近期最快分段」（速度能力的直接测量），仍是速度能力主导。
    快评口径分段权重 0.22 vs 默认 0.15——同一批数据下结果更贴近分段值；
    手表读数不参与（新语义：只在没有其它分量时兜底）。"""
    d = dates.today() - timedelta(days=10)
    eff = {"distance": "10K", "best_seconds": 2400, "date": d.isoformat(),
           "source": "effort", "vdot": 54.0}
    acts = [_q(300, 5), _q(300, 9)]     # 2 堂巡航课 → 阈值分量（VDOT≈40.9）
    base = ab.compute_ability(acts, 50.0, profile_max_hr=193, year_bests=[eff])
    quick = ab.compute_ability(acts, 50.0, profile_max_hr=193, year_bests=[eff],
                               weight_profile=ab.QUICK_WEIGHTS)
    assert not any(e["source"] == "interval_ability" for e in quick["evidence"])
    assert any(e["source"] == "recent_efforts" for e in quick["evidence"])
    assert quick["vdot"] > base["vdot"]
    assert abs(quick["vdot"] - 54.0) < abs(base["vdot"] - 54.0)
    assert not any(e["source"] == "garmin_vo2max" for e in base["evidence"])


def test_quick_weights_do_not_touch_components_absent_from_profile():
    """档案只覆盖列出的 kind：未列分量保留默认权重（不报错、不清零）。"""
    acts = [_interval_act()]
    est = ab.compute_ability(acts, 50.0, profile_max_hr=185,
                             weight_profile={"interval": 0.34})
    assert est["vdot"] is not None


def test_effort_window_days_narrows_effort_component():
    """effort_window_days 收窄「近期最快分段」的年龄上限：25 天前的分段
    在默认 30 天窗口内计权，传 21 时被排除（一键评估只看最近三周）。"""
    d = dates.today() - timedelta(days=25)
    eff = {"distance": "10K", "best_seconds": 2400, "date": d.isoformat(),
           "source": "effort", "vdot": 52.0}
    wide = ab.compute_ability([], 50.0, year_bests=[eff])
    narrow = ab.compute_ability([], 50.0, year_bests=[eff], effort_window_days=21)
    assert any(e["source"] == "recent_efforts" for e in wide["evidence"])
    assert not any(e["source"] == "recent_efforts" for e in narrow["evidence"])


# ---- 第十九批：手表读数兜底 / 全力测试跑通道 / 个人误差学习 ----

def test_vo2max_drops_when_other_components_present():
    """手表读数只在没有其它分量时兜底（默认口径）：有训练分量在场时不参与
    加权、不出证据——回测实证读数是默认加权里最差的单分量（真实库读数 68
    vs 比赛等效 ~54，单用它 16 场真实比赛偏差 −637s）。"""
    d = dates.today() - timedelta(days=10)
    eff = {"distance": "10K", "best_seconds": 2400, "date": d.isoformat(),
           "source": "effort", "vdot": 50.5}
    est = ab.compute_ability([], 68.0, year_bests=[eff])
    assert abs(est["vdot"] - 50.5) < 0.11
    assert not any(e["source"] == "garmin_vo2max" for e in est["evidence"])
    # 没有任何其它分量时读数仍兜底，不返回空
    est2 = ab.compute_ability([], 68.0)
    assert est2["vdot"] == 68.0
    assert any(e["source"] == "garmin_vo2max" for e in est2["evidence"])


def test_own_max_channel_requires_intensity_floor_and_no_rest():
    """比赛第三通道（对照当场峰值 ≥0.94）：必须叠加平均心率 ≥75% 档案
    最大心率的下限并排除带休息段的间歇结构——轻松跑心率漂移（比值同样
    好看）不能当比赛锚点（真实库踩过：漂移假比赛把半马预测拖到 43.6）。"""
    est_max = 193.0
    # 轻松跑漂移：对照当场峰值 0.944 但 平均/档案最大 0.699 < 0.75 → 不认
    slow = [_act(10, 330, 135, 143, 10000, 55 * 60, name="慢跑")]
    assert ab.best_recent_race(slow, est_max) is None
    # 真·全力计时跑：173/182 = 0.95 且 173/193 = 0.896 → 认（此前被 0.90
    # 线拒掉，真实库 18:31 的 5K 计时因此没进比赛锚点）
    timed = [_act(10, 222, 173, 182, 5000, 18 * 60 + 31, name="操场测验")]
    race = ab.best_recent_race(timed, est_max)
    assert race is not None and race["distance_m"] == 5000
    # 带休息段的间歇结构：比值达标也不认
    interval_race = [_act(4, 320, 170, 180, 10000, 43 * 60, name="间歇", structure=[
        {"type": "work", "distance_m": 800, "pace_s_km": 250, "avg_hr": 178},
        {"type": "rest", "distance_m": 400, "pace_s_km": 430, "avg_hr": 150},
        {"type": "work", "distance_m": 800, "pace_s_km": 252, "avg_hr": 179},
        {"type": "rest", "distance_m": 400, "pace_s_km": 432, "avg_hr": 151},
    ])]
    assert ab.best_recent_race(interval_race, est_max) is None
    # 同一条去掉休息段（连续全力跑）→ 认
    continuous = [_act(4, 320, 170, 180, 10000, 43 * 60, name="测验跑",
                       structure=[{"type": "work", "distance_m": 10000,
                                   "pace_s_km": 320, "avg_hr": 170}])]
    assert ab.best_recent_race(continuous, est_max) is not None


def test_detect_races_keeps_real_and_filters_drift_fake():
    """真实比赛检测（个人学习地面真值）：名称提示、或 平均心率 ≥75% 档案
    最大 且 对照当场峰值 ≥88%；心率漂移慢跑与间歇结构被滤掉。"""
    est_max = 193.0
    acts = [
        _act(30, 222, 173, 182, 5000, 18 * 60 + 31, name="操场计时"),  # 0.95/0.90 → 真
        _act(20, 330, 127, 135, 10300, 55 * 60, name="轻松跑"),       # 0.94/0.66 → 漂移假比赛
        _act(10, 260, 180, 190, 10000, 43 * 20, name="10K 比赛"),      # 名称提示 → 真
        _act(5, 320, 178, 185, 10000, 43 * 60, name="间歇", structure=[
            {"type": "work", "distance_m": 800, "pace_s_km": 250, "avg_hr": 178},
            {"type": "rest", "distance_m": 400, "pace_s_km": 430, "avg_hr": 150},
            {"type": "work", "distance_m": 800, "pace_s_km": 252, "avg_hr": 179},
            {"type": "rest", "distance_m": 400, "pace_s_km": 432, "avg_hr": 151},
        ]),
    ]
    races = ab.detect_races(acts, est_max)
    assert [(r["label"], r["name"]) for r in races] == \
        [("5K", "操场计时"), ("10K", "10K 比赛")]
    # 按日期升序，且带 day / actual_vdot / 标准距离标签
    assert [r["day"] for r in races] == sorted(r["day"] for r in races)
    assert all(r["actual_vdot"] > 0 for r in races)


def test_personal_history_applies_bias_and_intervals():
    """个人误差学习接入预估（批33 证据管线）：无训练/比赛证据时各距离按
    手表 VO2max 兜底、该距离历史误差校准（EWMA 慢学习 + 样本收缩 n/(n+3)）；
    预测区间由跨距离池化的去偏残差给出——该距离没比赛也有区间（比赛少
    ≠ 没有执行噪声基准），数据不足时才不给区间。"""
    history = [
        {"day": "2026-01-01", "label": "5K", "actual_vdot": 52.0,
         "pred_vdot": 50.0, "feats": {}},
        {"day": "2026-02-01", "label": "5K", "actual_vdot": 53.0,
         "pred_vdot": 51.0, "feats": {}},
    ]
    est = ab.compute_ability([], 50.0, personal_history=history)
    # 5K 历史误差 +2.0 ×2 → EWMA 0.72；应用 0.72×2/5 = 0.288 → +0.29 VDOT
    assert est["predictions"]["5K"] == vd.predict_time(5000, 50.3)
    # 其它距离无历史：不校准（保持 VO2max 兜底的原值）。管线预测用
    # predict_time 原始公式值（不取整秒），与 equivalent_times 的取整表
    # 只差亚秒——断言同一函数而不是取整表。
    assert est["predictions"]["10K"] == vd.predict_time(10000, 50.0)
    assert est["prediction_intervals"]["5K"]["n"] == 2
    # 区间半宽 = 1.28 × sqrt(σ²_exec + SE²_center)：σ_exec 为跨距离池化的
    # 去偏残差 RMSE（两场 5K，时序残差 2.0/1.9 → 1.95）向先验收缩（n=2, K=4）
    # → sqrt((1.95²×2 + 2.5²×4)/6) ≈ 2.33；无训练证据 SE=0 → 半宽 ≈ 2.98
    assert abs(est["prediction_intervals"]["5K"]["half_vdot"] - 2.98) < 0.01
    # 10K 没比过赛也有区间（执行噪声跨距离池化——比赛少 ≠ 没有区间基准）
    assert abs(est["prediction_intervals"]["10K"]["half_vdot"] - 2.98) < 0.01
    assert est["prediction_intervals"]["10K"]["n_pooled"] == 2
    assert any(e["source"] == "个人偏差校准" for e in est["evidence"])
    assert any(e["source"] == "手表 VO2max 兜底" for e in est["evidence"])


def test_best_effort_windows_ignore_pause_gap():
    """最快分段窗口不吃停表空档：空档里没有样本，不能按「缺口后那个样本的速度」
    替整段空档补出距离，空档时长也不能算进窗口用时（真实库 id=233：557 s
    自动暂停被算成 384 m，17 km 跑步的「最快 15K」反比全程均速还慢）。"""
    def _run(with_pause: bool):
        out, t = [], 0.0
        for _ in range(1200):                     # 快跑 6000 m（5 m/s）
            out.append((t, 5.0))
            t += 2.0
        if with_pause:
            t += 600.0                            # 停表 600 s，这段没有样本
        for _ in range(3):                        # 恢复期慢走 6 m
            out.append((t, 1.0))
            t += 2.0
        for _ in range(3000):                     # 快跑 15000 m
            out.append((t, 5.0))
            t += 2.0
        return [{"t_offset_s": a, "speed_mps": b, "hr": 170} for a, b in out]

    plain = ab._best_effort_windows(_run(False), None)["半马"][0]
    paused = ab._best_effort_windows(_run(True), None)["半马"][0]
    assert abs(plain * 1000 - 202) < 3            # 5 m/s → 200 s/km（含慢走）
    assert abs(paused - plain) * 1000 < 1.0       # 停表不改变最快分段配速
