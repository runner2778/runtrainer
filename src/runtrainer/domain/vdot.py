"""VDOT（伪最大摄氧量）与训练配速表（纯函数，不查表）。

基于 Daniels-Gilbert 公式：
  VO2cost(v)  = -4.60 + 0.182258·v + 0.000104·v²      (v: m/min, ml/kg/min)
  fraction(t) = 0.8 + 0.1894393·e^(-0.012778t) + 0.2989558·e^(-0.1932605t)   (t: min)
即持续运动 t 分钟时可维持的 VO2max 比例；VDOT = VO2cost / fraction。

强度区就是原书的五档 E/M/T/I/R，本应用不再另设「恢复跑」区：恢复课在原书里
本来就是 E 配速（跑慢端），单列一个区会让同一个动作出现两套配速。各区 %VDOT
按丹尼尔斯配速表的表列逐档反推校准（VDOT 30–85）：
  E: 63–73%（32 档反推，两端均在 2 秒内——印刷表公里/英里两列各自取整所致）
  M: 全马等效配速（反推 77.8–84.3%，随档位升）  T1: 84%  T: 88%  I: 97.7%
  R: I 配速 − 15 秒/公里（＝每 400 米快 6 秒，反推 103–112%）
逐列验差：T/I 与表列差 ≤1 秒，M 在 VDOT ≥46 差 ≤1 秒（更低的档位表列比全马
等效配速慢，最多 11 秒，见 pace_m 注释），E 两端 ≤2 秒。原书正文把 E 写成
59–74% VO2max，那是更宽的口语带；表列配速实际落在 63–73%，这里以表列为准
（配速表要跟印刷表逐秒对上）。
旧口径（E 59–74 / 恢复跑单列 62–66 / M 固定 82% / I 98% / R 固定 105%）在低 VDOT
档会差到 5–6 秒/公里。
2026-09 文献复核（见 docs/training-science-3000m-hm.md）：% 锚与群体实测同构——
大样本实测 VT2 速度均值 ≈87.6±3.9% vVO2peak（Estéve-Lanao 等，n=1411）对应 T=88%；
VT1 速度均值仅 ≈73.9±5.5%，远低于 84%，故 T1/LT1 的操作义是「低于 LT2 的阈下
巡航带」（挪威双阈值日上午段、比 T 慢 5–10 秒/公里），不是 VT1/有氧阈。血乳酸
绝对值（上午段 ≈2–2.5 mmol 量级）与 HRmax% 随个体/疲劳漂移，不写死为锚点定义。
% 锚均为群体均值，个体可能整档偏离（心率-配速失配实验）——体感+配速裁决。
"""
from __future__ import annotations

import math

# ---- 强度区间 %VDOT ----
# E 带＝原书表格 E 列（VDOT58 = 4:23–4:57）。原书不单列恢复跑：恢复课跑 E 配速。
E_LOW, E_HIGH = 0.63, 0.73

M_PCT = 0.82              # M 的名义 %（≈VDOT 50 全马等效反推值）；实际 M 走 pace_m()
LT1_PCT = 0.84            # T1=LT1 巡航阈（双阈值日上午段；低于 LT2 的阈下带，非 VT1/有氧阈）
T_PCT = 0.88              # 乳酸阈 LT2（双阈值日下午段）
I_PCT = 0.977             # 间歇（原表 I 列逐档反推）
R_DELTA_S = 15.0          # R = I 配速 − 15 秒/公里（原书：每 400 米快 6 秒）
R_PCT = 1.05              # R 的名义 %（仅供反推估计，落在 R 带内）
R_LOW, R_HIGH = 1.03, 1.12   # R 带：按上面的 R 规则在 VDOT 30–85 的反推范围

KINDS = ("E", "M", "T", "I", "R")

# 常用比赛距离（用于等效成绩换算）
DISTANCES = {"5K": 5000.0, "10K": 10000.0, "半马": 21097.5, "全马": 42195.0}
MARATHON_M = DISTANCES["全马"]

# 全区间配速表（供「水平预估 → 各区对应配速」展示）。
# 五区＝原书 E/M/T/I/R；区间上下界＝各区在该表里的配速反推带。有氧 75–84 与阈值
# 83–88 在书上本来就重叠，照原样保留。R 带取 103–112%，是「I 配速快 15 秒/公里」
# 这条原表规则的反推范围（原书正文另写 ≈105–110%，与表里的配速在低档差 5 秒；
# 配速以表为准，区间取反推值以便单值落在带内）。
# 单值锚点（M/T1/T/I/R）见 anchor_values()：M 与 R 走配速规则（对齐原表那一列），
# 其余走固定 %锚。

PACE_ZONES = (
    {"key": "easy", "label": "轻松跑", "mark": "E", "pct_lo": E_LOW,
     "pct_hi": E_HIGH, "use": "日常轻松跑与恢复跑（原书 E 档）"},
    {"key": "aerobic", "label": "有氧跑", "mark": "M", "pct_lo": 0.75, "pct_hi": 0.84,
     "use": "长距离/马拉松配速（M 列＝全马等效配速）"},
    {"key": "threshold", "label": "乳酸阈值", "mark": "T", "pct_lo": 0.83, "pct_hi": 0.88,
     "use": "节奏跑/巡航间歇（T 83–88%）"},
    {"key": "vo2max", "label": "最大摄氧量", "mark": "I", "pct_lo": 0.95, "pct_hi": 1.00,
     "use": "V·O2max 间歇（I 95–100%）"},
    {"key": "anaerobic", "label": "无氧冲刺", "mark": "R", "pct_lo": R_LOW,
     "pct_hi": R_HIGH, "use": "短冲重复跑（R 列＝I 配速快 15 秒/公里）"},
)

# 恢复课（kind=RECOVERY）的目标配速＝整条 E 带。原书不给恢复跑单独一档配速，
# 恢复跑就是「E 配速跑慢端」，所以这里不另立区间。
RECOVERY_ZONE = "E"


def intensity_zones(vdot: float) -> list[dict] | None:
    """给定 VDOT 的各强度区间配速表（配速随 %VDOT 升高而变快）。

    返回 PACE_ZONES 每行加 pace_slow_s_km（低 % 端，慢）/pace_fast_s_km
    （高 % 端，快），供水平预估卡/向导预览/日历区间标注共用。
    """
    if not vdot or vdot <= 0:
        return None
    rows = []
    for z in PACE_ZONES:
        slow = pace_s_km(vdot, z["pct_lo"])
        fast = pace_s_km(vdot, z["pct_hi"])
        rows.append({**z,
                     "band": f"{int(z['pct_lo'] * 100)}–{int(z['pct_hi'] * 100)}% VDOT",
                     "pace_slow_s_km": round(slow),
                     "pace_fast_s_km": round(fast)})
    return rows


def _vo2cost(v_m_min: float) -> float:
    return -4.60 + 0.182258 * v_m_min + 0.000104 * v_m_min * v_m_min


def _fraction(t_min: float) -> float:
    return (0.8
            + 0.1894393 * math.exp(-0.012778 * t_min)
            + 0.2989558 * math.exp(-0.1932605 * t_min))


def estimate_vdot(distance_m: float, time_s: float) -> float:
    """由比赛成绩估算 VDOT。distance_m: 米；time_s: 秒。"""
    if distance_m <= 0 or time_s <= 0:
        raise ValueError("距离与时间必须为正")
    t_min = time_s / 60.0
    v = distance_m / t_min
    return _vo2cost(v) / _fraction(t_min)


def v_for_vo2(vo2: float) -> float:
    """反解 VO2cost 二次方程，返回速度 m/min。"""
    a, b, c = 0.000104, 0.182258, -4.60 - vo2
    disc = b * b - 4 * a * c
    if disc < 0:
        raise ValueError(f"vo2 过小无法反解: {vo2}")
    return (-b + math.sqrt(disc)) / (2 * a)


def predict_time(distance_m: float, vdot: float) -> float:
    """二分法求等价成绩（秒）。estimate_vdot 随用时单调递减。"""
    if distance_m <= 0:
        raise ValueError("距离必须为正")
    if vdot <= 0:
        raise ValueError("vdot 必须为正")
    lo, hi = 1.0, 2 * 3600.0
    # 扩大上界直至 estimate(hi) < vdot（即 hi 足够慢）
    while estimate_vdot(distance_m, hi) > vdot and hi < 1e7:
        hi *= 2
    for _ in range(80):
        mid = (lo + hi) / 2
        if estimate_vdot(distance_m, mid) > vdot:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def pace_s_km(vdot: float, pct: float) -> float:
    """给定 %VDOT 对应的配速（秒/公里）。"""
    v = v_for_vo2(vdot * pct)
    return 1000.0 * 60.0 / v


def pct_for_pace(vdot: float, pace_s_km_: float) -> float:
    """由配速反推 %VDOT（锚点归属、展示用）。"""
    return _vo2cost(1000.0 * 60.0 / pace_s_km_) / vdot


def pace_m(vdot: float) -> float:
    """M（马拉松）配速＝全马等效配速（原表 M 列就是这么来的）。

    反推 % 随档位在 77.8–84.3% 之间漂：低档全马耗时长、可维持的 VO2max 比例低。
    与印刷表比对：VDOT ≥46 逐秒对上（≤1 秒），VDOT 30–45 印刷表比全马等效慢
    （VDOT 30 差 11 秒）——低档以公式为准，印刷表在慢档那段另有取整/旧版口径。
    """
    return predict_time(MARATHON_M, vdot) / (MARATHON_M / 1000.0)


def pace_r(vdot: float) -> float:
    """R（重复冲刺）配速＝I 配速快 15 秒/公里（原书：每 400 米快 6 秒）。"""
    return pace_s_km(vdot, I_PCT) - R_DELTA_S


def anchor_values(vdot: float) -> dict[str, dict]:
    """单值锚点：{标记: {"pace_s_km", "pct"}}，配速表矩阵与区间卡共用。

    M ／R 走配速规则（对齐原表那一列），T1/T/I 走固定 %锚。
    """
    out = {}
    for mark, pct in (("T1", LT1_PCT), ("T", T_PCT), ("I", I_PCT)):
        out[mark] = {"pace_s_km": pace_s_km(vdot, pct), "pct": pct}
    for mark, pace in (("M", pace_m(vdot)), ("R", pace_r(vdot))):
        out[mark] = {"pace_s_km": pace, "pct": pct_for_pace(vdot, pace)}
    return out


def pace_table(vdot: float) -> dict:
    """E/M/T1/T/I/R 配速表（s/km）——原书五档。

    E 为区间 [slow, fast]（slow 慢端），M/T1/T/I/R 为单值（T1 = LT1 巡航阈，
    双阈值日上段配速）；均四舍五入到整数秒。恢复课按 kind=RECOVERY 记，配速
    取 E 档（见 RECOVERY_ZONE）。
    """
    if vdot <= 0:
        raise ValueError("vdot 必须为正")
    a = anchor_values(vdot)
    return {
        "vdot": round(vdot, 1),
        "E": {"slow_s_km": round(pace_s_km(vdot, E_LOW)),
              "fast_s_km": round(pace_s_km(vdot, E_HIGH))},
        "M": round(a["M"]["pace_s_km"]),          # 全马等效配速
        "T1": round(a["T1"]["pace_s_km"]),        # LT1 巡航阈（双阈值日上段）
        "T": round(a["T"]["pace_s_km"]),          # LT2 乳酸阈
        "I": round(a["I"]["pace_s_km"]),
        "R": round(a["R"]["pace_s_km"]),          # I 配速快 15 秒/公里
    }


def pace_zone_bounds(vdot: float) -> tuple[float, float]:
    """全表配速范围（s/km），供 AI 护栏校验配速落表用。"""
    return pace_s_km(vdot, E_LOW), pace_r(vdot)


def equivalent_times(vdot: float) -> dict:
    """常用距离等效成绩（秒），用于向导预览。"""
    return {label: round(predict_time(dist, vdot))
            for label, dist in DISTANCES.items()}
