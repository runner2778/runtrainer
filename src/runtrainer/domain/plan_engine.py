"""周期化课表生成器（确定性规则引擎，不依赖 AI）。

阶段比例：base 35% / early 20% / transition 18% / final 15% / taper 12%（最大余数法取整）
周跑量：每 3 周 +10%（封顶峰值），第 4 周 down week -20%；taper 按 80/60/40%·峰值递减
质量日：Q1 周三 / Q2 周六，间隔 ≥2 天，前后必为 E/休息；LR 每周固定日（默认周日）
容量上限：I ≤8% 周量且 ≤10km；R ≤5% 且 ≤8km；T ≤50min；M ≤32km；LR ≤30% 周量
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import date, timedelta

from ..config import ENGINE_VERSION
from ..utils import jsonutil
from . import vdot as vd
from .workout_catalog import (
    DBL_EASY, E_30, E_40, LR_MENU, LRM_MENU, Q_TABLES, REC_30, REC_35,
    STRENGTH, TUNEUP, Template, build_segments, clamp_subt_main,
    distance_class, double_threshold_pair, lr_template, session_stats,
)

PHASE_ORDER = ("base", "early", "transition", "final", "taper")
PHASE_RATIOS = {"base": 0.35, "early": 0.20, "transition": 0.18, "final": 0.15, "taper": 0.12}
DISTANCES = (5000, 10000, 21097, 42195)
MIN_WEEKS = {5000: 8, 10000: 8, 21097: 12, 42195: 12}
PEAK_CAP = {5000: 60.0, 10000: 75.0, 21097: 85.0, 42195: 110.0}
# 动态填充轻松跑单次上限：避免高周量/职业双练模式下把剩余跑量全部塞进一天（曾出现 3–4 小时轻松跑）
MAX_EASY_FILLER_MIN = 90.0
TUNEUP_KM = {"5K": 3.0, "10K": 4.0, "HM": 5.0, "FM": 5.0}

DIST_LABEL = {5000: "5K", 10000: "10K", 21097: "半马", 42195: "全马"}
# 比赛日临场指引按距离分级（躯干相同、战术不同）——写进日历卡片/提示词
RACE_DESC = {
    "5K": "比赛！5K 无补给需求：起跑 2–3 分钟内压住冲动，配速进入目标节奏后顶住不掉速，"
          "最后 600–800m 全力冲刺。",
    "10K": "比赛！前 3 公里比目标配速略克制（-3~5 秒/公里），中段巡航稳住节奏，"
           "最后 2 公里逐步加力到底。",
    "HM": "比赛！前半程比目标配速略克制，14 公里处补一次水/电解质，"
          "过半后如状态好再稳中提速，最后 3 公里全力。",
    "FM": "比赛！前 1/3 严格压住目标配速（宁慢勿快），每 5 公里补水、按计划补胶；"
          "30 公里后才允许考虑提速——全马是后半程的比赛。",
}


def pro_extra_km(vdot_val: float) -> float:
    """职业双练模式每周固定叠加跑量：7 天 × 30 分钟放松晚跑的量（展示用）。"""
    return 7 * session_stats(DBL_EASY, vdot_val)["total_km"]


@dataclass
class PlanSpec:
    goal_distance_m: int
    race_date: date
    vdot: float
    base_weekly_km: float
    start_date: date | None = None
    weeks: int | None = None
    run_days: int = 5
    long_run_weekday: int = 6          # 0=周一 … 6=周日
    goal_name: str | None = None
    target_seconds: int | None = None
    start_phase: str | None = None     # None=完整周期；否则从该时期向后生成（截断前面时期）
    double_days: int = 0               # 每周一天两练天数（0–2）
    double_mode: str = "auto"          # threshold=双阈值拆分 / easy=强度后放松跑 / auto=按阶段自动
    strength_days: int = 0             # 每周力量课次数（0–2，穿插在轻松填充日）
    pro_mode: bool = False             # 职业双练模式：休息日轻松跑单练，其余每天两练
    # ---- 计划灵活度（参考 Garmin / COROS / 华为训练计划的节奏与日程选项） ----
    ramp_pct: float = 0.10             # 周跑量递增比例（默认 10%，安全范围 0–15%）
    recovery_every: int = 4            # 每几周一个减量恢复周（默认 3 周递增 + 1 周减量；可 3–5）
    training_days: tuple[int, ...] | None = None  # 自定义训练日（0=周一…6=周日）；None=按 run_days 自动


@dataclass
class WorkoutDraft:
    date: date
    week_index: int
    phase: str
    kind: str
    title: str
    description: str
    pace_zone: str | None
    distance_km: float | None
    duration_min: float | None
    pace_slow_s_km: float | None
    pace_fast_s_km: float | None
    segments: list = field(default_factory=list)
    is_quality: bool = False
    hard_km: float = 0.0
    slot: int = 1                       # 一天两练时段：1=当日第一练，2=第二练

    def to_row(self) -> dict:
        return {
            "date": self.date.isoformat(), "slot": self.slot,
            "week_index": self.week_index,
            "phase": self.phase, "kind": self.kind, "title": self.title,
            "description": self.description, "distance_km": self.distance_km,
            "duration_min": self.duration_min, "pace_zone": self.pace_zone,
            "pace_slow_s_km": self.pace_slow_s_km, "pace_fast_s_km": self.pace_fast_s_km,
            "target_hr_zone": None, "source": "engine",
            "segments_json": jsonutil.dumps(self.segments) if self.segments else None,
        }


@dataclass
class PlanResult:
    start_date: date
    race_date: date
    total_weeks: int
    phase_weeks: dict
    vdot: float
    base_weekly_km: float
    peak_weekly_km: float
    weekly_km: list
    workouts: list
    warnings: list
    start_phase: str | None = None
    ramp_pct: float = 0.10
    recovery_every: int = 4


def allocate_phases(weeks: int, start_phase: str | None = None) -> dict:
    """按比例分配阶段周数（最大余数法），保证总量 == weeks 且每阶段 ≥1。

    start_phase：只分配该时期及之后的阶段（比例重新归一），之前阶段为 0
    ——「从所选时期向后制定，截断冗长课表」。完整周期时各阶段 ≥1。
    """
    if start_phase is not None and start_phase not in PHASE_ORDER:
        raise ValueError(f"未知训练时期：{start_phase}")
    if weeks < 5 and start_phase is None:
        raise ValueError(f"周数过少（{weeks}），至少需要 5 周")
    active = PHASE_ORDER if start_phase is None else PHASE_ORDER[PHASE_ORDER.index(start_phase):]
    if start_phase is None:
        ratios = dict(PHASE_RATIOS)
    else:
        total = sum(PHASE_RATIOS[p] for p in active)
        ratios = {p: PHASE_RATIOS[p] / total for p in active}
    raw = {p: weeks * ratios.get(p, 0.0) for p in PHASE_ORDER}
    alloc = {p: int(raw[p]) for p in PHASE_ORDER}
    remaining = weeks - sum(alloc.values())
    # 0 周但属于活跃时期的阶段保底 1 周（截断起点之前的时期保持 0）
    for p in PHASE_ORDER:
        if p in active and alloc[p] == 0 and remaining > 0:
            alloc[p] = 1
            remaining -= 1
    fracs = sorted(((raw[p] - alloc[p], -i) for i, p in enumerate(PHASE_ORDER) if p in active),
                   reverse=True)
    idx = 0
    while remaining > 0:
        _, neg_i = fracs[idx % len(fracs)]
        p = PHASE_ORDER[-neg_i]
        alloc[p] += 1
        remaining -= 1
        idx += 1
    return alloc


def weekly_km_targets(weeks: int, base: float, peak: float, taper_weeks: int,
                      ramp_pct: float = 0.10, recovery_every: int = 4) -> list[float]:
    """周期化周量曲线：默认 3 周递增 + 第 4 周减量 20%；taper 末段 80/60/40%·峰值。

    参考 Garmin/COROS/华为的 3+1 或 2+1 节奏：ramp_pct 控制周递增幅度，
    recovery_every 控制每几周安排一次恢复周（恢复周量 -20%）。
    """
    out = []
    level = min(base, peak)
    step = max(3, min(5, int(recovery_every)))
    for w in range(weeks):
        if w >= weeks - taper_weeks:
            back = weeks - 1 - w
            out.append(round(peak * {0: 0.4, 1: 0.6}.get(back, 0.8), 1))
        elif w % step == step - 1:
            out.append(round(level * 0.8, 1))
            level = min(level * (1.0 + ramp_pct), peak)
        else:
            out.append(round(min(level, peak), 1))
    return out


def generate_plan(spec: PlanSpec) -> PlanResult:
    warnings: list[str] = []
    dist = spec.goal_distance_m
    if dist not in DISTANCES:
        raise ValueError(f"目标距离 {dist}m 不在支持范围内（5K/10K/半马/全马）")

    vdot_val = spec.vdot
    if not 30 <= vdot_val <= 85:
        vdot_val = min(85.0, max(30.0, vdot_val))
        warnings.append("VDOT 超出 30–85 合理范围，已钳制")

    run_days = min(7, max(4, spec.run_days))
    if run_days != spec.run_days:
        warnings.append(f"每周训练天数已钳制到 {run_days} 天（4–7）")

    double_days = min(2, max(0, spec.double_days))
    if double_days != spec.double_days:
        warnings.append(f"一周两练天数已钳制到 {double_days}（0–2）")
    double_mode = spec.double_mode if spec.double_mode in ("threshold", "easy", "auto") else "auto"
    if double_mode != spec.double_mode:
        warnings.append("一天两练形式未知，已回退为按阶段自动")
    strength_days = min(2, max(0, spec.strength_days))
    if strength_days != spec.strength_days:
        warnings.append(f"每周力量课次数已钳制到 {strength_days}（0–2）")

    # 周量递增与恢复周节奏（参考 Garmin/COROS/华为安全护栏：递增上限 15%，恢复周 3–5 周一次）
    ramp_pct = float(spec.ramp_pct) if spec.ramp_pct is not None else 0.10
    if not (0.0 <= ramp_pct <= 0.15):
        warnings.append(f"周量递增 {ramp_pct * 100:.0f}% 超出 0–15% 安全范围，已钳制")
        ramp_pct = min(0.15, max(0.0, ramp_pct))
    recovery_every = int(spec.recovery_every) if spec.recovery_every else 4
    if recovery_every != max(3, min(5, recovery_every)):
        warnings.append("恢复周节奏已限制在每 3–5 周一次")
        recovery_every = max(3, min(5, recovery_every))

    lr_cal = spec.long_run_weekday if 0 <= spec.long_run_weekday <= 6 else 6
    if lr_cal != spec.long_run_weekday:
        warnings.append("长距离日不在有效范围内，已回退到周日")

    min_w = MIN_WEEKS[dist]
    if spec.start_date and spec.start_date < spec.race_date:
        days = (spec.race_date - spec.start_date).days
        if days < 7:
            raise ValueError("比赛日期须在开始日期至少 1 周之后")
        weeks = max(1, math.ceil(days / 7))
    else:
        weeks = spec.weeks or min_w
    if weeks < min_w:
        warnings.append(f"备赛周期 {weeks} 周少于该距离建议的 {min_w} 周，计划强度会较为紧凑")

    start = spec.race_date - timedelta(days=weeks * 7 - 1)   # 末周最后一天 = 比赛日
    start_wd = start.weekday()                              # 周框架首日的真实星期（0=周一）

    def _rel(cal_wd: int) -> int:
        """真实星期（0=周一…6=周日）→ 当前周框架内的天索引（0=首日…6=末日前）"""
        return (int(cal_wd) - start_wd) % 7

    if spec.race_date.weekday() != 6:
        warnings.append(
            "比赛日期不是周日：课表按真实星期安排训练日（长距离仍落在你所选的星期），"
            "比赛周前两天安排休息并按比赛日收尾")

    # ---- 自定义训练日（Garmin/COROS/华为式：按你实际能跑的日子排课）----
    custom_rel: set[int] = set()
    if spec.training_days:
        try:
            clean = sorted({int(d) for d in spec.training_days if 0 <= int(d) <= 6})
        except (TypeError, ValueError):
            clean = []
        if len(clean) >= 4:
            custom_rel = {_rel(d) for d in clean}
        elif clean:
            warnings.append("自定义训练日少于 4 天，已回退为按「每周训练天数」自动安排")

    lr_wd = _rel(lr_cal)
    if custom_rel and lr_wd not in custom_rel:
        # 长距离日不在训练日集合中：选最后一个可用训练日（优先不是比赛日 wd6）替代
        cands = sorted(r for r in custom_rel if r != 6) or sorted(custom_rel)
        lr_wd = cands[-1] if cands else lr_wd
        warnings.append("所选长距离日不在自定义训练日中，已改到训练日内的最后一天")

    cap = PEAK_CAP[dist]
    peak = min(cap, spec.base_weekly_km * 1.5)
    base = spec.base_weekly_km
    if spec.base_weekly_km * 1.5 > cap:
        warnings.append(f"峰值跑量受距离上限 {cap:.0f}km 约束（1.5 倍基础为 {spec.base_weekly_km * 1.5:.0f}km）")
    if base > peak:
        base = peak
        warnings.append(f"基础周跑量超过峰值上限，已钳制为 {peak:.0f}km")

    phase_weeks = allocate_phases(weeks, spec.start_phase)
    offsets: dict[str, int] = {}
    acc = 0
    for p in PHASE_ORDER:
        offsets[p] = acc
        acc += phase_weeks[p]
    taper_weeks = phase_weeks["taper"]
    targets = weekly_km_targets(weeks, base, peak, taper_weeks,
                                ramp_pct=ramp_pct, recovery_every=recovery_every)

    # ---- 职业双练模式（效仿职业运动员）：休息日轻松跑单练，其余每天两练 ----
    # 第二练/休息日轻松跑带来固定跑量增量（7 天 × ~30 分钟轻松跑）。课表内配速、
    # 容量护栏与填充跑量仍按原目标曲线约束（第二练不计入），周量展示在返回处上浮。
    pro_extra = pro_extra_km(vdot_val) if spec.pro_mode else 0.0

    # 默认休息日：按真实星期（周一/周五等），再映射到周框架；与自定义训练日互斥
    rest_cal: set[int] = set()
    if run_days <= 4:
        rest_cal = {0, 4, 3}
    elif run_days == 5:
        rest_cal = {0, 4}
    elif run_days == 6:
        rest_cal = {0}
    else:                          # 7 天：不设固定休息日
        rest_cal = set()
    default_rest_rel = {_rel(d) for d in rest_cal}
    if custom_rel:
        custom_rest_rel = set(range(7)) - custom_rel
    else:
        custom_rest_rel = None

    cls = distance_class(dist)
    paces = vd.pace_table(vdot_val)
    workouts: list[WorkoutDraft] = []
    q1_menu, q2_menu = Q_TABLES[cls]["q1"], Q_TABLES[cls]["q2"]   # 距离专项菜单

    # ---- 双练日拆分对（挪威法形态菜单轮换）----
    # 以拆分累计次数为下标轮换：AM 3 形（LT1 长段巡航 5–10′×3–5 组）× PM 4 形
    # 互素取模 → 12 种组合一轮不重复；PM 按位置 A/B 隔次交替：偶位 I 短间歇
    # （400/600m，VO2max 下午段）、奇位 T 短段（800/1000m，纯正 LT2）。
    # PM 距离制组按跑力缩量（clamp_subt_main），低跑力也保证主体 ≤35 分钟。
    subt_idx = 0

    def _sub_pair() -> tuple[Template, Template]:
        nonlocal subt_idx
        am, pm = double_threshold_pair(cls, subt_idx)
        subt_idx += 1
        return am, clamp_subt_main(pm, vdot_val)

    for w in range(weeks):
        phase = next(p for p in reversed(PHASE_ORDER) if w >= offsets[p])
        pi = w - offsets[phase]
        is_taper = w >= weeks - taper_weeks
        is_race_week = w == weeks - 1
        target = targets[w]
        week_start = start + timedelta(days=7 * w)

        # ---- 长距离（30% 上限按含热身冷身的总量约束）----
        lr_tpl: Template | None = None
        lr_km = m_block = 0.0
        lr_m_at = "end"
        if not is_race_week:
            lr_tpl = lr_template(phase, pi, dist)
            wucd = session_stats(lr_tpl, vdot_val, lr_km=0.0, m_block_km=0.0)["total_km"]
            cap_lr = max(0.0, 0.30 * target - wucd)
            menu = LR_MENU[cls]
            lr_km = min(menu[pi % len(menu)], cap_lr)
            if is_taper:
                lr_km *= 0.6
            if lr_tpl.lr_m:
                mlr, mm = LRM_MENU[cls][pi % len(LRM_MENU[cls])]
                lr_km = min(mlr, cap_lr)
                m_block = min(mm, lr_km * 0.5, 32.0)
                lr_m_at = ("end", "mid", "front")[pi % 3]   # M 段前/中/后轮换（防同构连轴）
                if m_block < 5:      # M 段太短则退化为普通长距离
                    m_block = 0.0
                    lr_tpl = lr_template("base", 0, dist)

        # ---- 质量课（按容量上限钳制组数）----
        def _pick(menu, phase_key, pidx):
            tpl = menu[phase_key][pidx % len(menu[phase_key])]
            if tpl.kind == "I":
                cap_km = min(0.08 * target, 10.0)
            elif tpl.kind == "R":
                cap_km = min(0.05 * target, 8.0)
            else:
                return tpl
            n, m = tpl.reps[0]
            max_n = max(1, int(cap_km * 1000 / m))
            if n > max_n:
                return replace(tpl, reps=((max_n, m),))
            return tpl

        q1_tpl = q2_tpl = None
        if is_race_week:
            q1_tpl = REC_35
        elif is_taper:
            q1_tpl = _pick(q1_menu, "taper", pi)
            # 减量期 Q2 无质量课；轻松跑时长按减量周轮换（不再每个减量周同款 40′）
            tap_menu = q2_menu["taper"]
            q2_tpl = tap_menu[pi % len(tap_menu)]
        else:
            q1_tpl = _pick(q1_menu, phase, pi)
            q2_tpl = _pick(q2_menu, phase, pi)
            if lr_tpl.lr_m:            # LR 含 M 段 → 周日已强度，周六改轻松
                q2_tpl = E_40
        # 最终强度期倒数第 3 周设测试赛（Q2 位）；测试周 LR 不叠加 M 段
        tuneup_km = 0.0
        if phase == "final" and phase_weeks["final"] >= 3 and pi == phase_weeks["final"] - 3:
            q2_tpl = TUNEUP
            tuneup_km = TUNEUP_KM[cls]
            if lr_tpl.lr_m:
                lr_tpl = lr_template("base", 0, dist)
                m_block = 0.0

        # ---- 质量日槽位（Q1 优先周三 / Q2 优先周六，按真实星期映射；与 LR 冲突时错开）----
        q1_wd, q2_wd = _rel(2), _rel(5)
        if custom_rel:
            # 自定义训练日：在可用训练日里给质量课挑位置（避开长距离日）
            avail = [r for r in sorted(custom_rel) if r != lr_wd]
            if q1_wd not in custom_rel or q1_wd == lr_wd:
                q1_wd = avail[0] if avail else q1_wd
            if q2_wd not in custom_rel or q2_wd in (lr_wd, q1_wd):
                rest_avail = [r for r in avail if r != q1_wd]
                q2_wd = rest_avail[-1] if rest_avail else q2_wd
        else:
            if lr_wd == q1_wd:
                q1_wd = (q1_wd + 1) % 7
            if lr_wd == q2_wd:
                q2_wd = (q2_wd - 1) % 7
            if q2_wd == q1_wd:
                q2_wd = (q2_wd - 1) % 7

        # ---- 休息日（真实星期对齐 / 自定义训练日）----
        rest_days = set(custom_rest_rel) if custom_rest_rel is not None else set(default_rest_rel)
        if is_race_week:
            rest_days |= {4, 5}
        else:
            # 用户指定的长距离日 / 质量课日优先于自动休息日：落在自动休息日时自动转为训练日
            if lr_tpl and lr_wd in rest_days:
                rest_days.discard(lr_wd)
            if q1_tpl and q1_wd in rest_days:
                rest_days.discard(q1_wd)
            if q2_tpl and q2_wd in rest_days:
                rest_days.discard(q2_wd)
        # 职业双练模式：休息日改为轻松跑单练（减量/比赛周除外）
        rest_easy_wds: set[int] = set()
        if spec.pro_mode and not is_race_week and not is_taper:
            rest_easy_wds = set(rest_days)
            rest_days = set()

        # ---- 一天两练（slot=2）----
        # 职业双练模式（效仿职业运动员）：休息日轻松跑单练，其余所有训练日两练
        # ——T 日按挪威模式拆上午长段（LT1 巡航阈）+ 下午短段（菜单隔次轮换
        # I 短间歇/T 短段），其他日主课 + 30 分钟放松晚跑；down 恢复周保留二练
        # 频率但降级为放松晚跑；减量/比赛周不排。
        # 普通模式：每周 double_days 天二练优先挑 T 日；减量/比赛/down 周不排。
        def _pair(tpl: Template | None) -> tuple[Template | None, Template | None]:
            if tpl is None:
                return None, None
            if tpl.kind == "T" and double_mode in ("threshold", "auto"):
                return _sub_pair()
            if tpl.is_quality:
                return tpl, DBL_EASY
            return tpl, None

        q1_slot2 = q2_slot2 = None
        extra_slot2: dict[int, Template] = {}   # 职业模式：质量日以外日子的第二练
        if spec.pro_mode:
            if not is_race_week and not is_taper:
                split_ok = double_mode in ("threshold", "auto") and w % recovery_every != recovery_every - 1
                for wd in range(7):
                    if wd in rest_easy_wds:
                        continue
                    if wd == q1_wd:
                        if q1_tpl.kind == "T" and split_ok:
                            q1_tpl, q1_slot2 = _sub_pair()
                        else:
                            q1_slot2 = DBL_EASY
                    elif wd == q2_wd:
                        if q2_tpl.kind == "T" and split_ok:
                            q2_tpl, q2_slot2 = _sub_pair()
                        else:
                            q2_slot2 = DBL_EASY
                    else:
                        extra_slot2[wd] = DBL_EASY
        elif double_days and not is_race_week and not is_taper and w % recovery_every != recovery_every - 1:
            if double_days >= 2:
                q2_tpl, q2_slot2 = _pair(q2_tpl)
                q1_tpl, q1_slot2 = _pair(q1_tpl)
            else:
                # 单日二练优先挑 T 日做双阈值拆分（挪威模式）；无 T 日则配 Q2 强度日
                if q2_tpl is not None and q2_tpl.kind == "T":
                    q2_tpl, q2_slot2 = _pair(q2_tpl)
                elif q1_tpl is not None and q1_tpl.kind == "T":
                    q1_tpl, q1_slot2 = _pair(q1_tpl)
                elif q2_tpl is not None:
                    q2_tpl, q2_slot2 = _pair(q2_tpl)
                elif q1_tpl is not None:
                    q1_tpl, q1_slot2 = _pair(q1_tpl)

        # ---- 质量课/长距离占用 ----
        def _stats(tpl, **kw):
            return session_stats(tpl, vdot_val, **kw)

        lr_stats = _stats(lr_tpl, lr_km=lr_km, m_block_km=m_block) if lr_tpl else None
        q1_stats = _stats(q1_tpl) if q1_tpl else None
        q1s2_stats = _stats(q1_slot2) if q1_slot2 else None
        q2_stats = _stats(q2_tpl, tuneup_km=tuneup_km) if q2_tpl else None
        q2s2_stats = _stats(q2_slot2) if q2_slot2 else None
        used = (lr_stats["total_km"] if lr_stats else 0) + \
               (q1_stats["total_km"] if q1_stats else 0) + \
               (q2_stats["total_km"] if q2_stats else 0)
        if not spec.pro_mode:
            # 普通模式的二练计入周量平衡
            used += (q1s2_stats["total_km"] if q1s2_stats else 0) + \
                    (q2s2_stats["total_km"] if q2s2_stats else 0)
        else:
            # 职业模式：质量日的第二练（双阈值下段 T/I 等）属于主训练量，必须计入 used；
            # 只有轻松类二练/原休息日 30 分钟跑才属于 pro_extra 固定增量（不计入主目标）。
            if q1_slot2 is not None and getattr(q1_slot2, "is_quality", False):
                used += q1s2_stats["total_km"] if q1s2_stats else 0
            if q2_slot2 is not None and getattr(q2_slot2, "is_quality", False):
                used += q2s2_stats["total_km"] if q2s2_stats else 0

        # ---- 力量课（穿插在轻松填充日，不占跑量；比赛周/减量周不排）----
        # 保留至少 1 个纯跑填充日兜住周跑量；候选日即后续的填充日
        # 比赛周没有 LR 课，此时长距离日变回普通可训练日（否则会因被排除而漏排课）
        lr_day = lr_wd if lr_tpl else -1
        q1_day = q1_wd if q1_tpl else -1
        q2_day = q2_wd if q2_tpl else -1
        strength_wds: list[int] = []
        if strength_days and not is_race_week and not is_taper:
            cands = [wd for wd in range(7)
                     if wd not in rest_days and wd not in rest_easy_wds
                     and wd not in (q1_day, q2_day, lr_day)]
            strength_wds = cands[:min(strength_days, max(0, len(cands) - 1))]

        # ---- 填充日（恢复跑 + 动态轻松跑分摊剩余跑量）----
        filler_wds = [wd for wd in range(7)
                      if wd not in rest_days and wd not in rest_easy_wds
                      and wd not in (q1_day, q2_day, lr_day)
                      and wd not in strength_wds]
        down_week = (not is_taper and not is_race_week and w % recovery_every == recovery_every - 1)
        # down 周仍按 -20% 目标量精确填充（用轻松跑）；比赛周填充用恢复跑
        rec_wds = [wd for wd in filler_wds if is_race_week]
        dyn_wds = [wd for wd in filler_wds if wd not in rec_wds]
        rec_used = sum(_stats(REC_30)["total_km"] for _ in rec_wds)
        # 剩余跑量先按动态天数均摊；人均 <3km 的日子改成恢复跑 30 分钟
        # （避免 2km 小碎跑），但只改到人均回到 ≥3km 为止——REC_30 固定
        # 5km+，无脑全改会突破周量目标（一天两练吃掉跑量后尤其明显）。
        rec_km = _stats(REC_30)["total_km"]
        remaining = target - used - rec_used
        k = 0
        while k < len(dyn_wds) and remaining > 0 \
                and remaining / (len(dyn_wds) - k) < 3.0:
            k += 1
            remaining -= rec_km
        if remaining < 0 and k > 0:      # 改过头会超目标，回退一步
            k -= 1
            remaining += rec_km
        fillers: dict[int, Template | None] = {wd: REC_30 for wd in rec_wds}
        for wd in dyn_wds[:k]:
            fillers[wd] = REC_30
        for wd in dyn_wds[k:]:
            fillers[wd] = None        # 动态轻松跑，距离按剩余跑量均摊
        dyn_wds = dyn_wds[k:]
        dyn_each = remaining / len(dyn_wds) if dyn_wds else 0.0

        # ---- 组装一周 ----
        def _append_extra(wd_: int, slot_: int = 2, title: str | None = None) -> None:
            """职业模式：当日第二练（质量日以外的日子，或主课被跑量挤掉时降为单练）。"""
            t2 = extra_slot2.get(wd_)
            if not t2:
                return
            workouts.append(_mk_draft(
                d, w, phase, t2, title or t2.name, t2.description, paces,
                _stats(t2), build_segments(t2), is_quality=False, slot=slot_))

        for wd in range(7):
            d = week_start + timedelta(days=wd)
            if d > spec.race_date:
                continue
            if is_race_week and wd == 6:
                label = spec.goal_name or DIST_LABEL[dist]
                workouts.append(WorkoutDraft(
                    date=d, week_index=w, phase=phase, kind="RACE", title=f"比赛日 · {label}",
                    description=RACE_DESC[cls],
                    pace_zone=None, distance_km=round(dist / 1000, 1),
                    duration_min=round(spec.target_seconds / 60, 1) if spec.target_seconds else None,
                    pace_slow_s_km=None, pace_fast_s_km=None, is_quality=True,
                    hard_km=round(dist / 1000, 1)))
                continue
            if wd in rest_days:
                continue
            if wd in rest_easy_wds:
                # 职业模式休息日 → 轻松跑单练（30 分钟，不排第二练）
                stats = _stats(E_30)
                workouts.append(_mk_draft(
                    d, w, phase, E_30, "轻松跑 30 分钟（原休息日）", E_30.description,
                    paces, stats, build_segments(E_30), is_quality=False))
                continue
            if wd == lr_wd and lr_tpl:
                title = f"长距离 {lr_km:.0f}km" + (f"（含 {m_block:.0f}km M 配速）" if m_block else "")
                desc = lr_tpl.description
                if m_block:
                    pos = {"end": "后段接", "mid": "中段夹", "front": "前段放"}[lr_m_at]
                    desc = f"长距离轻松跑，{pos} {m_block:.0f}km 马拉松配速段，模拟比赛节奏；M 段位置逐周轮换。"
                workouts.append(_mk_draft(
                    d, w, phase, lr_tpl, title, desc, paces, lr_stats,
                    build_segments(lr_tpl, lr_km=lr_km, m_block_km=m_block, m_block_at=lr_m_at),
                    is_quality=lr_tpl.lr_m))
                _append_extra(wd)
            elif wd == q1_wd and q1_tpl:
                workouts.append(_mk_draft(
                    d, w, phase, q1_tpl, q1_tpl.name, q1_tpl.description, paces, q1_stats,
                    build_segments(q1_tpl, tuneup_km=tuneup_km),
                    is_quality=q1_tpl.is_quality, slot=1))
                if q1_slot2:
                    workouts.append(_mk_draft(
                        d, w, phase, q1_slot2, q1_slot2.name, q1_slot2.description, paces,
                        q1s2_stats, build_segments(q1_slot2),
                        is_quality=q1_slot2.is_quality, slot=2))
            elif wd == q2_wd and q2_tpl:
                workouts.append(_mk_draft(
                    d, w, phase, q2_tpl, q2_tpl.name, q2_tpl.description, paces, q2_stats,
                    build_segments(q2_tpl, tuneup_km=tuneup_km),
                    is_quality=q2_tpl.is_quality, slot=1))
                if q2_slot2:
                    workouts.append(_mk_draft(
                        d, w, phase, q2_slot2, q2_slot2.name, q2_slot2.description, paces,
                        q2s2_stats, build_segments(q2_slot2),
                        is_quality=q2_slot2.is_quality, slot=2))
            elif wd in strength_wds:
                workouts.append(WorkoutDraft(
                    date=d, week_index=w, phase=phase, kind=STRENGTH.kind,
                    title=STRENGTH.name, description=STRENGTH.description,
                    pace_zone=None, distance_km=None, duration_min=40.0,
                    pace_slow_s_km=None, pace_fast_s_km=None,
                    segments=build_segments(STRENGTH), is_quality=False, slot=1))
                _append_extra(wd)
            else:
                t = fillers[wd]
                if t is None:
                    if dyn_each <= 0:
                        # 质量课/二练已吃满周量目标：职业模式下降为单练放松跑，普通模式放假
                        _append_extra(wd, slot_=1, title="轻松跑 30 分钟")
                        continue
                    km = max(3.0, dyn_each)
                    e_slow = paces["E"]["slow_s_km"]
                    # 单次动态轻松跑硬上限 90 分钟：剩余跑量超过上限时不再往一天里硬塞，
                    # 宁可当日留出余量，也不排 3–4 小时的「轻松跑」。
                    max_km = MAX_EASY_FILLER_MIN * 60.0 / e_slow
                    if km > max_km:
                        km = max_km
                    minutes = km * e_slow / 60.0
                    minutes = max(1.0, min(MAX_EASY_FILLER_MIN, round(minutes)))
                    workouts.append(WorkoutDraft(
                        date=d, week_index=w, phase=phase, kind="E",
                        title=f"轻松跑 {minutes:.0f} 分钟",
                        description="轻松有氧，按体感放松完成（单次上限 90 分钟，超出部分不硬堆到单日）。",
                        pace_zone="E", distance_km=round(km, 1),
                        duration_min=minutes,
                        pace_slow_s_km=paces["E"]["slow_s_km"],
                        pace_fast_s_km=paces["E"]["fast_s_km"],
                        segments=build_segments(E_30, easy_min=round(minutes)), is_quality=False))
                    _append_extra(wd)
                else:
                    stats = _stats(t)
                    workouts.append(_mk_draft(
                        d, w, phase, t, t.name, t.description, paces, stats,
                        build_segments(t), is_quality=False))
                    _append_extra(wd)

    return PlanResult(
        start_date=start, race_date=spec.race_date, total_weeks=weeks,
        phase_weeks=phase_weeks, vdot=vdot_val,
        base_weekly_km=round(base + pro_extra, 1),
        peak_weekly_km=round(peak + pro_extra, 1),
        weekly_km=[round(t + pro_extra, 1) if w < weeks - taper_weeks else t
                   for w, t in enumerate(targets)],
        workouts=workouts, warnings=warnings, start_phase=spec.start_phase,
        ramp_pct=ramp_pct, recovery_every=recovery_every,
    )


def _mk_draft(d: date, w: int, phase: str, tpl: Template, title: str, description: str,
              paces: dict, stats: dict, segments: list, is_quality: bool,
              slot: int = 1) -> WorkoutDraft:
    slow = fast = None
    if tpl.pace_zone:
        if tpl.pace_zone == "E":
            # 区间课：E 档（原书 E 列，含恢复跑）慢/快两端分别落带（低 % 端慢）；
            # 其余 M/T/I/R 为单值课
            slow, fast = paces[tpl.pace_zone]["slow_s_km"], paces[tpl.pace_zone]["fast_s_km"]
        else:
            slow = fast = paces[tpl.pace_zone]
    return WorkoutDraft(
        date=d, week_index=w, phase=phase, kind=tpl.kind, title=title,
        description=description, pace_zone=tpl.pace_zone,
        distance_km=round(stats["total_km"], 1),
        duration_min=round(stats["duration_min"], 0) or None,
        pace_slow_s_km=slow, pace_fast_s_km=fast, segments=segments,
        is_quality=is_quality, hard_km=round(stats["hard_km"], 2), slot=slot)
