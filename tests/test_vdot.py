"""M3：VDOT 公式与配速表——对照公开 VDOT 表锚点。

锚点来源：丹尼尔斯配速表（E/M/T/I/R 五档）。
校准强度：E 63–73%（不单列恢复跑）、M＝全马等效配速、T1=84%、T=88%、
I=97.7%、R＝I 配速快 15 秒/公里。
"""
import pytest

from runtrainer.domain import vdot

# (vdot, kind, 表值 s/km, 容差 s/km)
PACE_ANCHORS = [
    (45, "M", 296, 3),   # 4:56/km
    (45, "T", 278, 3),   # 4:38/km
    (45, "I", 255, 3),   # 4:15/km
    (50, "M", 271, 3),   # 4:31/km
    (50, "T", 255, 3),   # 4:15/km
    (50, "I", 235, 3),   # 3:55/km
    (50, "R", 221, 3),   # 3:41/km
    (55, "M", 250, 3),   # 4:10/km
    (55, "T", 236, 3),   # 3:56/km
    (55, "I", 216, 3),   # 3:36/km
]

# (距离, 成绩 s, 期望 VDOT, 容差)
VDOT_EQUIVALENTS = [
    (10000.0, 41 * 60 + 20, 50, 0.7),          # 10K 41:20 → VDOT 50
    (42195.0, 3 * 3600 + 10 * 60 + 49, 50, 0.7),  # 全马 3:10:49 → VDOT 50
    (10000.0, 45 * 60 + 13, 45, 0.7),          # 10K 45:13 → VDOT 45
    (10000.0, 38 * 60 + 6, 55, 0.7),           # 10K 38:06 → VDOT 55
]

# (VDOT, 距离, 期望成绩 s, 容差 s)
TIME_PREDICTIONS = [
    (50, 42195.0, 3 * 3600 + 10 * 60 + 49, 60),
    (45, 10000.0, 45 * 60 + 13, 15),
    (50, 10000.0, 41 * 60 + 20, 15),
    (55, 21097.5, 84 * 60 + 16, 30),
]


@pytest.mark.parametrize("vd,kind,expected,tol", PACE_ANCHORS)
def test_pace_table_anchors(vd, kind, expected, tol):
    table = vdot.pace_table(vd)
    assert abs(table[kind] - expected) <= tol, f"VDOT {vd} {kind} 配速 {table[kind]} 偏离表值 {expected}"


@pytest.mark.parametrize("dist,time_s,expected,tol", VDOT_EQUIVALENTS)
def test_estimate_vdot_equivalents(dist, time_s, expected, tol):
    assert abs(vdot.estimate_vdot(dist, time_s) - expected) <= tol


@pytest.mark.parametrize("vd,dist,expected,tol", TIME_PREDICTIONS)
def test_predict_time(vd, dist, expected, tol):
    assert abs(vdot.predict_time(dist, vd) - expected) <= tol


def test_estimate_predict_roundtrip():
    """成绩 → VDOT → 同距离预测成绩应复原。"""
    for dist, time_s in [(5000, 21 * 60 + 49), (10000, 45 * 60 + 13), (42195, 3 * 3600 + 28 * 60 + 16)]:
        vd = vdot.estimate_vdot(dist, time_s)
        assert abs(vdot.predict_time(dist, vd) - time_s) <= 1.0


def test_pace_ordering():
    """配速快慢顺序：E_slow > E_fast > M > T > I > R（s/km 越大越慢）。"""
    for vd in (35, 40, 45, 50, 55, 60, 70):
        t = vdot.pace_table(vd)
        assert t["E"]["slow_s_km"] > t["E"]["fast_s_km"] > t["M"] > t["T"] > t["I"] > t["R"]


def test_vdot_monotonic():
    """同距离越快 VDOT 越高；同 VDOT 距离越长用时越长。"""
    assert vdot.estimate_vdot(10000, 40 * 60) > vdot.estimate_vdot(10000, 45 * 60)
    assert vdot.predict_time(42195, 55) < vdot.predict_time(42195, 50) < vdot.predict_time(42195, 45)


def test_v_for_vo2_inverse():
    for vo2 in (30.0, 45.0, 60.0, 70.0):
        v = vdot.v_for_vo2(vo2)
        assert abs(vdot._vo2cost(v) - vo2) < 1e-9


def test_equivalent_times_known_values():
    eq = vdot.equivalent_times(50)
    assert abs(eq["10K"] - 2480) <= 15
    assert abs(eq["全马"] - 11449) <= 60
    assert eq["5K"] < eq["10K"] < eq["半马"] < eq["全马"]


def test_invalid_inputs():
    with pytest.raises(ValueError):
        vdot.estimate_vdot(0, 100)
    with pytest.raises(ValueError):
        vdot.estimate_vdot(1000, 0)
    with pytest.raises(ValueError):
        vdot.pace_table(0)
    with pytest.raises(ValueError):
        vdot.predict_time(10000, -5)


def test_no_separate_recovery_zone():
    """不单列「恢复跑」区：五区＝原书 E/M/T/I/R，恢复课落 E 档。

    恢复跑在原书里就是 E 配速（跑慢端）；单列一档配速会让同一种课出现两套数字。
    """
    keys = [z["key"] for z in vdot.PACE_ZONES]
    assert keys == ["easy", "aerobic", "threshold", "vo2max", "anaerobic"]
    t = vdot.pace_table(50.0)
    assert "RECOVERY" not in t
    rows = vdot.intensity_zones(50.0)
    assert [r["key"] for r in rows] == keys
    assert (rows[0]["pace_slow_s_km"], rows[0]["pace_fast_s_km"]) == (
        t["E"]["slow_s_km"], t["E"]["fast_s_km"])
    # 恢复课模板直接带 E 档（kind 仍是 RECOVERY）
    from runtrainer.domain import workout_catalog as wc
    assert wc.REC_30.pace_zone == wc.REC_35.pace_zone == wc.DBL_EASY.pace_zone == "E"
    assert wc.REC_30.kind == "RECOVERY"
    # E 中值（距离/时长换算用）＝整条 E 带的中点
    assert wc.easy_pace(50.0) == vdot.pace_s_km(50.0, (vdot.E_LOW + vdot.E_HIGH) / 2)


def test_intensity_bands_match_daniels_book():
    """各区上下界＝按丹尼尔斯配速表逐档反推的强度带（%VO2max）。

    2026-10-12 复核：照丹尼尔斯配速表（VDOT 30–85）反推——E 档（原表 E 列）
    恰好 63–73%。原书正文另写 E＝59–74%，那是更宽的口语带；表列配速落在
    63–73%，本应用以表列为准（配速表要跟印刷表逐秒对上），也不再单列恢复跑。
    R 带 103–112% 是「I 配速快 15 秒/公里」这条原表规则的反推范围（原书正文
    另写 ≈105–110%，与表里的配速在低档差 5 秒，配速以表为准）。
    """
    bands = {z["key"]: (z["pct_lo"], z["pct_hi"]) for z in vdot.PACE_ZONES}
    assert bands["easy"] == (0.63, 0.73)
    assert "recovery" not in bands
    assert bands["aerobic"] == (0.75, 0.84)
    assert bands["threshold"] == (0.83, 0.88)
    assert bands["vo2max"] == (0.95, 1.00)
    assert bands["anaerobic"] == (1.03, 1.12)
    # 名义锚点落在自己那条带里（M/R 的实际配速另走规则，见下个用例）
    assert bands["aerobic"][0] <= vdot.M_PCT <= bands["aerobic"][1]
    assert bands["threshold"][0] <= vdot.T_PCT <= bands["threshold"][1]
    assert bands["vo2max"][0] <= vdot.I_PCT <= bands["vo2max"][1]
    assert bands["anaerobic"][0] <= vdot.R_PCT <= bands["anaerobic"][1]


# 丹尼尔斯配速表 E 列（VDOT 30–85，min/km）。来源：队友核对的原始配速表（成员二）。
# 印刷表公里/英里两列各自取整，故表列与反推带之间有多 1–2 秒的抖动。
DANIELS_E = [
    # vdot, E_slow, E_fast
    (30, "8:14", "7:27"),
    (32, "7:52", "7:05"),
    (38, "6:54", "6:11"),
    (47, "5:51", "5:12"),
    (54, "5:14", "4:38"),
    (58, "4:57", "4:22"),
    (60, "4:49", "4:15"),
    (70, "4:15", "3:44"),
    (77, "3:56", "3:28"),
    (84, "3:40", "3:13"),
]

# 同一张表的单值列（M/T/I，min/km）。VDOT <46 的 M 列比全马等效配速慢（最多 11
# 秒/公里，见 vdot.pace_m 注释），故只钉 46 起；R 列印刷表只给 200–800 米分段，
# 没有每公里值，R 走「I 配速快 15 秒/公里」这条原表规则（见下个用例）。
DANIELS_ANCHORS = [
    # vdot, M, T, I
    (46, "4:51", "4:33", "4:12"),
    (50, "4:31", "4:15", "3:55"),
    (55, "4:10", "3:56", "3:37"),
    (58, "3:59", "3:46", "3:28"),
    (70, "3:24", "3:14", "2:59"),
    (85, "2:52", "2:46", "2:33"),
]


def _mmss(txt: str) -> int:
    m, s = txt.split(":")
    return int(m) * 60 + int(s)


@pytest.mark.parametrize("v,e_slow,e_fast", DANIELS_E)
def test_e_band_matches_daniels_table(v, e_slow, e_fast):
    """E 列两端都要跟原表对上（容差 3 秒：印刷表公里/英里两列各自取整，
    反推带与表列最大差 2.22 秒，出现在 VDOT 30 的慢端 8:14/8:17）。"""
    tbl = vdot.pace_table(float(v))
    assert abs(tbl["E"]["slow_s_km"] - _mmss(e_slow)) <= 3
    assert abs(tbl["E"]["fast_s_km"] - _mmss(e_fast)) <= 3


@pytest.mark.parametrize("v,m,t,i", DANIELS_ANCHORS)
def test_anchor_columns_match_daniels_table(v, m, t, i):
    """M/T/I 单值列跟原表逐秒对上（容差 1 秒＝原表四舍五入）。"""
    tbl = vdot.pace_table(float(v))
    assert abs(tbl["M"] - _mmss(m)) <= 1
    assert abs(tbl["T"] - _mmss(t)) <= 1
    assert abs(tbl["I"] - _mmss(i)) <= 1


def test_anchor_values_stay_inside_their_zones():
    """单值锚点归属写死在各区（M 在高档位反推 84%，% 反查会误判到阈值区）。"""
    from runtrainer.domain import training_table as tt
    for v in (30.0, 50.0, 70.0, 85.0):
        got = tt.anchors_for(v)
        assert set(got) == {"aerobic", "threshold", "vo2max", "anaerobic"}
        marks = {a["mark"] for a in got["aerobic"]} == {"M"}
        assert marks
        assert {a["mark"] for a in got["anaerobic"]} == {"R"}
        # R＝I 配速快 15 秒/公里
        i_pace = got["vo2max"][0]["pace_s_km"]
        assert got["anaerobic"][0]["pace_s_km"] == i_pace - 15
    # M 配速＝全马等效配速
    v = 58.0
    assert abs(vdot.pace_m(v) - vdot.predict_time(42195.0, v) / 42.195) < 1e-9
