"""训练内容分析：从单圈/采样数据识别课表结构（间歇/休息分段）与周聚合。

纯函数层，不碰 DB/网络，独立单测。
"""
from __future__ import annotations

from datetime import date, timedelta

# 速度波动阈值：最快圈/最慢圈速度比 ≥ 1.25 判定为间歇类课程
INTERVAL_SPEED_RATIO = 1.25
# 快于整体配速 5% 记为「跑段」，慢于整体配速 5% 记为「休息段」
WORK_PACE_FACTOR = 0.95
REST_PACE_FACTOR = 1.05
# 单圈最短有效距离（米）：比这短的圈（如起终点碎圈）不做分段判断
MIN_LAP_DISTANCE_M = 100.0

# ---- 采样级结构识别（详情曲线可用时优先于圈级）----
SAMPLE_RUN_MIN_MPS = 1.5     # 跑动速度下限（低于视为走/停，不参与跑速基线）
SAMPLE_WORK_FACTOR = 1.12    # 快于基线 12% → 快跑候选
SAMPLE_WORK_MIN_S = 10.0     # 快段最短持续（秒）——冲刺训练 12~28s/组也要能识别
SAMPLE_WORK_MIN_M = 40.0     # 快段最短距离（米）
SAMPLE_MERGE_GAP_S = 15.0    # 快游程间 ≤ 此间隔视为同一快段（容忍瞬时掉速）
SAMPLE_BLOCK_GAP_S = 1200.0  # 两个快段间隔超过此值 = 两块独立提速，不算间歇课
SAMPLE_REST_FACTOR = 0.90    # 快段间区域平均速度必须 ≤ 基线×此值才算休息；
                             # 否则是匀速跑中的正常波动，不算间歇课
SAMPLE_REGION_MIN_S = 30.0   # 热身/冷身段最短持续（秒）
SAMPLE_GAP_REST_S = 10.0     # 快段间无采样间隙 ≥ 此值 = 暂停休息（静止）
SAMPLE_WORK_MIN_SHARE = 0.20  # 快段合计距离占全程的比例下限：GPS 速度毛刺拼不出间歇课

# ---- 按休息段切课（两侧识别）----
# 阈值型间歇（3×3000m、组间 70s 慢跑）的工作段本身就是中位配速，按「比基线
# 快 12%」一个快段也找不到；但休息段仍是明显低谷，用休息段切课才能看出
# 「3 组 + 2 段休息」。普通跑途中的两三次停顿过不了「跑段规律」校验。
REST_DIP_FACTOR = 0.85       # 慢于速度基线 15% → 休息候选
REST_MIN_S = 20.0            # 休息段最短持续
REST_SPREAD = (0.5, 1.8)     # 各休息时长相对中位数的允许区间
REP_SPREAD = (0.6, 1.6)      # 各跑段时长相对中位数的允许区间
REP_MIN_DIST_M = 200.0       # 跑段最短距离（短于它的碎段不参与结构）
WARMUP_PACE_FACTOR = 1.15    # 慢于跑段中位配速 15% → 热身/冷身
BASELINE_PERCENTILE = 0.75   # 速度基线取 75 分位：长热身不把基线拖到热身配速
# 佳明圈类型佐证：真课表才出现休息/热身/冷身圈，普通跑步只有 INTERVAL_ACTIVE
INTERVAL_LAP_HINTS = ("INTERVAL_REST", "INTERVAL_WARMUP", "INTERVAL_COOLDOWN")

# 分段规则版本：算法改动 +1，同步时用库内采样给老活动重算一次（不联网）
STRUCTURE_VERSION = 2


def analyze_structure(laps: list[dict] = None, duration_s=None, distance_m=None,
                      samples: list[dict] = None) -> list[dict]:
    """识别训练内容结构。返回分段列表：

    - 均匀跑：[{type: "continuous", distance_m, duration_s, pace_s_km, avg_hr}]
    - 间歇课：[{type: "work"/"rest"/"recovery", distance_m, duration_s, pace_s_km, avg_hr}, ...]
    - 圈数 <2 或圈数据不足：[{type: "continuous", ...}]（用整体数据）

    laps: 规范圈 [{distance_m, elapsed_s, avg_hr, pace_s_km}]；
    samples: 详情采样 [{t_offset_s, hr, speed_mps, ...}]。有采样时优先用
    采样级识别（splitSummaries 圈太粗、自动暂停吞休息圈，巨段会被误判成
    间歇）；采样识别不出间歇即按连续跑处理，不再回退圈级粗分。
    采样级先找「比基线快」的快段（经典 I/R 间歇），找不到再用休息段切课
    （阈值型间歇的工作段不加速，只靠组间慢跑/走路辨认）。
    """
    if samples:
        segs = _structure_from_samples(samples, duration_s, distance_m)
        if segs:
            return segs
        segs = _structure_from_dips(samples, laps)
        if segs:
            return segs
        return _continuous(duration_s, distance_m, laps, samples)

    usable = [l for l in laps or []
              if l.get("distance_m") and l.get("distance_m") >= MIN_LAP_DISTANCE_M
              and l.get("elapsed_s")]
    if len(usable) < 2:
        return _continuous(duration_s, distance_m, laps, samples)

    paces = [l["pace_s_km"] for l in usable if l.get("pace_s_km")]
    if len(paces) < 2:
        return _continuous(duration_s, distance_m, laps, samples)
    fastest = min(paces)
    slowest = max(paces)
    # 间歇判定：圈间速度波动足够大
    if fastest <= 0 or slowest / fastest < INTERVAL_SPEED_RATIO:
        return _continuous(duration_s, distance_m, laps, samples)

    whole = _overall(duration_s, distance_m, laps, samples)
    whole_pace = whole.get("pace_s_km")
    if not whole_pace:
        return _continuous(duration_s, distance_m, laps, samples)
    segments = []
    for l in usable:
        p = l["pace_s_km"]
        if p is None:
            continue
        if p <= whole_pace * WORK_PACE_FACTOR:
            seg_type = "work"
        elif p >= whole_pace * REST_PACE_FACTOR:
            seg_type = "rest"
        else:
            seg_type = "work"  # 中间强度并入跑段
        segments.append({
            "type": seg_type,
            "distance_m": round(l["distance_m"]),
            "duration_s": round(l["elapsed_s"]),
            "pace_s_km": round(p, 1),
            "avg_hr": round(l["avg_hr"], 1) if l.get("avg_hr") is not None else None,
        })
    # 首尾热身/冷身慢段标 recovery（不属于主循环的 work/rest）
    if len(segments) > 1:
        if segments[0]["type"] == "rest":
            segments[0]["type"] = "recovery"
        if segments[-1]["type"] == "rest":
            segments[-1]["type"] = "recovery"
    return segments or _continuous(duration_s, distance_m, laps, samples)


def _structure_from_samples(samples, duration_s, distance_m) -> list[dict] | None:
    """采样级结构识别：速度基线 + 快窗口 → 间歇分段；不满足则返回 None。

    splitSummaries 圈粒度太粗（真实数据中单圈 2~17km），圈级速度比会把
    长距离匀速跑里的单段提速误判成间歇课；秒级采样曲线可精确切分快跑段/
    休息段，自动暂停的间隙也能识别为静止休息。
    """
    rows = sorted((s for s in samples or []
                   if s.get("t_offset_s") is not None and s.get("speed_mps")),
                  key=lambda s: s["t_offset_s"])
    if len(rows) < 60:
        return None  # 采样太短/太稀，退回匀速路径
    run_spds = [s["speed_mps"] for s in rows if s["speed_mps"] >= SAMPLE_RUN_MIN_MPS]
    if len(run_spds) < 30:
        return None
    baseline = sorted(run_spds)[len(run_spds) // 2]
    if baseline <= 0:
        return None
    n = len(rows)
    # 不做滚动平滑：2s/行的稀疏采样下，7~11 点窗口会把 12~18s 的冲刺段
    # 衰减到阈值以下；单点 GPS 毛刺（1~3 个采样）由 SAMPLE_WORK_MIN_S 过滤
    fast = [s["speed_mps"] >= baseline * SAMPLE_WORK_FACTOR for s in rows]
    # 快采样游程 → 合并间隔 ≤15s 的相邻游程（快段内部短暂掉速）
    runs = []
    i = 0
    while i < n:
        if fast[i]:
            j = i
            # 游程不跨采样间隙：自动暂停处两快段间没有非快采样行，
            # 只按 fast 标志会把两段并成一段
            while (j + 1 < n and fast[j + 1]
                   and rows[j + 1]["t_offset_s"] - rows[j]["t_offset_s"] <= SAMPLE_MERGE_GAP_S):
                j += 1
            runs.append([i, j])
            i = j + 1
        else:
            i += 1
    merged = []
    for r in runs:
        if merged and rows[r[0]]["t_offset_s"] - rows[merged[-1][1]]["t_offset_s"] <= SAMPLE_MERGE_GAP_S:
            merged[-1][1] = r[1]
        else:
            merged.append(list(r))
    works = []
    for lo, hi in merged:
        seg = _seg_from_rows(rows, lo, hi)
        if ((seg["duration_s"] or 0) >= SAMPLE_WORK_MIN_S
                and (seg["distance_m"] or 0) >= SAMPLE_WORK_MIN_M):
            works.append((lo, hi, seg))
    if len(works) < 2:
        return None  # 单段提速不是间歇课
    total_dist = _seg_from_rows(rows, 0, n - 1)["distance_m"] or 0.0
    if sum(w[2]["distance_m"] or 0 for w in works) < total_dist * SAMPLE_WORK_MIN_SHARE:
        # 几个 GPS 速度毛刺就能凑出「两段快跑」，但合计距离只占全程 2%
        # （实测某节 6×1000m 被识别成 recovery/work/rest/work/recovery）
        return None
    between_spds = []
    for (a_lo, a_hi, _), (b_lo, b_hi, _) in zip(works, works[1:]):
        if rows[b_lo]["t_offset_s"] - rows[a_hi]["t_offset_s"] > SAMPLE_BLOCK_GAP_S:
            return None  # 两块相距过远的提速是两次独立安排，不算间歇
        between = _seg_from_rows(rows, a_hi + 1, b_lo - 1)
        if between["distance_m"] > 0 and between["duration_s"] > 0:
            between_spds.append(between["distance_m"] / between["duration_s"])
    if between_spds:
        # 快段间区域的速度中位数必须真慢（走路/慢跑）才算间歇课的休息；
        # 匀速跑中的正常波动（如缓下坡提速）之间仍接近基线 → 不算间歇。
        # 用中位数而非全部：热身段的快慢波动混入时仍能识别出主间歇块
        med = sorted(between_spds)[len(between_spds) // 2]
        if med > baseline * SAMPLE_REST_FACTOR:
            return None
    # 组装：首快段前=recovery，快段间=rest（含暂停间隙），末快段后=recovery
    segments = []
    prev_hi = -1
    for k, (lo, hi, seg) in enumerate(works):
        if k == 0:
            before = _seg_from_rows(rows, 0, lo - 1)
            if before["duration_s"] >= SAMPLE_REGION_MIN_S:
                segments.append({**before, "type": "recovery"})
        else:
            gap = rows[lo]["t_offset_s"] - rows[prev_hi]["t_offset_s"]
            between = _seg_from_rows(rows, prev_hi + 1, lo - 1)
            if between["duration_s"] < 1 and gap >= SAMPLE_GAP_REST_S:
                # 自动暂停：两快段间没有任何采样 → 静止休息
                between = {"distance_m": 0.0, "duration_s": round(gap, 1),
                           "pace_s_km": None, "avg_hr": None}
            if between["duration_s"] >= 1:
                segments.append({**between, "type": "rest"})
        segments.append({**seg, "type": "work"})
        prev_hi = hi
    after = _seg_from_rows(rows, prev_hi + 1, n - 1)
    if after["duration_s"] >= SAMPLE_REGION_MIN_S:
        segments.append({**after, "type": "recovery"})
    return segments


def _percentile(vals: list[float], q: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    return s[min(len(s) - 1, int(len(s) * q))]


def _interval_lap_hint(laps) -> bool:
    """佳明圈类型佐证：真课表才出现休息/热身/冷身圈，普通跑步只有 ACTIVE。"""
    for l in laps or []:
        if str(l.get("split_type") or "").upper() in INTERVAL_LAP_HINTS:
            return True
    return False


def _structure_from_dips(samples, laps=None) -> list[dict] | None:
    """按「明显变慢的休息段」切课：work/rest/recovery。

    与 _structure_from_samples 方向相反——那条路径找快于基线 12% 的快段，
    适合经典 I/R 间歇；阈值型间歇（3×3000m、组间 70s 慢跑）工作段就是
    基线速度，快段一个也找不到，但组间休息仍是速度低谷。

    切完之后必须过「跑段规律」校验：每组时长彼此接近，休息时长也彼此
    接近。长跑途中遇到两三次红灯的课，跑段长短悬殊，过不了校验；只剩
    1 段休息时无法自证规律，要求佳明圈类型里有休息/热身/冷身圈作证。

    基线取跑动速度的 75 分位而不是中位数：带 10 分钟热身的课，中位数会
    被热身配速拖下来，休息段就不再「明显低于基线」。
    """
    rows = sorted((s for s in samples or []
                   if s.get("t_offset_s") is not None and s.get("speed_mps") is not None),
                  key=lambda s: s["t_offset_s"])
    if len(rows) < 60:
        return None
    run_spds = [s["speed_mps"] for s in rows if s["speed_mps"] >= SAMPLE_RUN_MIN_MPS]
    if len(run_spds) < 30:
        return None
    baseline = _percentile(run_spds, BASELINE_PERCENTILE)
    if baseline <= 0:
        return None
    thr = baseline * REST_DIP_FACTOR
    n = len(rows)

    # 休息候选一：速度低于基线的连续行
    runs = []
    i = 0
    while i < n:
        if rows[i]["speed_mps"] < thr:
            j = i
            while (j + 1 < n and rows[j + 1]["speed_mps"] < thr
                   and rows[j + 1]["t_offset_s"] - rows[j]["t_offset_s"] <= SAMPLE_MERGE_GAP_S):
                j += 1
            runs.append({"a": i - 1, "b": j + 1,
                         "t0": rows[i]["t_offset_s"], "t1": rows[j]["t_offset_s"]})
            i = j + 1
        else:
            i += 1
    # 休息候选二：行间空气隙（自动暂停/停表，静止时没有采样行）
    for k in range(n - 1):
        if rows[k + 1]["t_offset_s"] - rows[k]["t_offset_s"] >= SAMPLE_GAP_REST_S:
            runs.append({"a": k, "b": k + 1,
                         "t0": rows[k]["t_offset_s"], "t1": rows[k + 1]["t_offset_s"]})
    runs.sort(key=lambda r: r["t0"])
    merged = []
    for r in runs:
        if merged and r["t0"] - merged[-1]["t1"] <= SAMPLE_MERGE_GAP_S:
            merged[-1]["b"] = max(merged[-1]["b"], r["b"])
            merged[-1]["t1"] = max(merged[-1]["t1"], r["t1"])
        else:
            merged.append(dict(r))
    runs = [r for r in merged if r["t1"] - r["t0"] >= REST_MIN_S]
    if len(runs) < 2 and not (runs and _interval_lap_hint(laps)):
        return None  # 0 段休息没有结构；1 段休息需佳明圈类型佐证

    first_t, last_t = rows[0]["t_offset_s"], rows[-1]["t_offset_s"]
    # 按休息段把课切成 work / rest / recovery；贴开头/结尾的慢段是热身/冷身
    seq: list[tuple[str, dict]] = []
    prev_b = 0
    for r in runs:
        if r["a"] >= prev_b:
            block = _seg_from_rows(rows, prev_b, r["a"])
            if block["distance_m"] > 0 or block["duration_s"] > 0:
                seq.append(("work", block))
        seg = _seg_from_rows(rows, r["a"] + 1, r["b"] - 1)
        if seg["duration_s"] <= 0:  # 静止段没有采样行，按时间差补
            seg = {"distance_m": 0.0, "duration_s": round(r["t1"] - r["t0"], 1),
                   "pace_s_km": None, "avg_hr": None}
        edge = r["t0"] <= first_t or r["t1"] >= last_t
        seq.append(("recovery" if edge else "rest", seg))
        prev_b = r["b"]
    if prev_b <= n - 1:
        block = _seg_from_rows(rows, prev_b, n - 1)
        if block["distance_m"] > 0 or block["duration_s"] > 0:
            seq.append(("work", block))

    rest_n = sum(1 for t, _ in seq if t == "rest")
    if rest_n < 2 and not _interval_lap_hint(laps):
        return None
    works = [s for t, s in seq if t == "work" and (s.get("distance_m") or 0) >= REP_MIN_DIST_M]
    if len(works) < 2:
        return None

    # 跑段中位配速之上 15% 的慢块当热身/冷身（热身若已贴开头，前面不会再有它）
    med_pace = sorted(w["pace_s_km"] for w in works if w.get("pace_s_km"))
    if not med_pace:
        return None
    ref_pace = med_pace[len(med_pace) // 2]
    out: list[dict] = []
    reps: list[dict] = []
    for typ, seg in seq:
        if (typ == "work" and seg.get("pace_s_km")
                and seg["pace_s_km"] >= ref_pace * WARMUP_PACE_FACTOR):
            typ = "recovery"
        out.append({**seg, "type": typ})
        if typ == "work":
            reps.append(seg)
    if len(reps) < 2:
        return None
    rep_d = [s["duration_s"] for s in reps]
    rm = sorted(rep_d)[len(rep_d) // 2]
    if not (rm * REP_SPREAD[0] <= min(rep_d) and max(rep_d) <= rm * REP_SPREAD[1]):
        return None
    rest_d = [s["duration_s"] for t, s in seq if t == "rest"]
    rd = sorted(rest_d)[len(rest_d) // 2]
    if not (rd * REST_SPREAD[0] <= min(rest_d) and max(rest_d) <= rd * REST_SPREAD[1]):
        return None
    return out


def _seg_from_rows(rows, lo, hi) -> dict:
    """rows[lo..hi]（含）合成段：距离积分（梯形 dt）、时长、配速、平均心率。"""
    r = rows[lo:hi + 1]
    if not r:
        return {"distance_m": 0.0, "duration_s": 0.0, "pace_s_km": None, "avg_hr": None}
    dist = 0.0
    for i, s in enumerate(r):
        if i == 0:
            dt = (r[1]["t_offset_s"] - r[0]["t_offset_s"]) / 2 if len(r) > 1 else 0
        elif i == len(r) - 1:
            dt = (r[i]["t_offset_s"] - r[i - 1]["t_offset_s"]) / 2
        else:
            dt = (r[i + 1]["t_offset_s"] - r[i - 1]["t_offset_s"]) / 2
        dist += s["speed_mps"] * dt
    dur = r[-1]["t_offset_s"] - r[0]["t_offset_s"]
    hrs = [s.get("hr") for s in r if s.get("hr")]
    return {"distance_m": round(dist, 1),
            "duration_s": round(dur, 1),
            "pace_s_km": round(dur / (dist / 1000.0), 1) if dist > 1 else None,
            "avg_hr": round(sum(hrs) / len(hrs), 1) if hrs else None}


def _continuous(duration_s, distance_m, laps, samples=None) -> list[dict]:
    whole = _overall(duration_s, distance_m, laps, samples)
    if not whole.get("duration_s") and not whole.get("distance_m"):
        return []
    return [whole]


def _overall(duration_s, distance_m, laps, samples=None) -> dict:
    """整体摘要：优先整体字段，缺项时依次用采样曲线/圈数据补算。"""
    dur = duration_s
    dist = distance_m
    hr = None
    if (not dur or not dist) and samples:
        rows = sorted((s for s in samples
                       if s.get("t_offset_s") is not None and s.get("speed_mps")),
                      key=lambda s: s["t_offset_s"])
        if rows:
            seg = _seg_from_rows(rows, 0, len(rows) - 1)
            dur = dur or seg["duration_s"]
            dist = dist or seg["distance_m"]
    if (not dur or not dist) and laps:
        laps_ok = [l for l in laps if l.get("elapsed_s")]
        dur = sum(l.get("elapsed_s") or 0 for l in laps_ok) or dur
        dist = sum(l.get("distance_m") or 0 for l in laps_ok) or dist
    if samples:
        hrs = [s.get("hr") for s in samples if s.get("hr")]
        if hrs:
            hr = round(sum(hrs) / len(hrs), 1)
    if hr is None and laps:
        hrs = [l.get("avg_hr") for l in laps if l.get("avg_hr")]
        if hrs:
            hr = round(sum(hrs) / len(hrs), 1)
    pace = None
    if dur and dist and dist > 0:
        pace = round(dur / (dist / 1000.0), 1)
    return {"type": "continuous", "distance_m": round(dist) if dist else None,
            "duration_s": round(dur) if dur else None, "pace_s_km": pace, "avg_hr": hr}


def summarize_structure(segments: list[dict]) -> dict:
    """分段结构的人类可读摘要（活动列表/详情展示用）。"""
    if not segments:
        return {"label": "", "kind": "unknown", "work_segments": 0, "rest_segments": 0}
    types = [s["type"] for s in segments]
    if "rest" in types:
        works = [s for s in segments if s["type"] == "work"]
        rests = [s for s in segments if s["type"] == "rest"]
        work_km = sum((s.get("distance_m") or 0) for s in works) / 1000
        return {
            "label": f"间歇：{len(works)} 组跑段共 {work_km:.1f} km，{len(rests)} 段休息",
            "kind": "interval",
            "work_segments": len(works),
            "rest_segments": len(rests),
        }
    pace = segments[0].get("pace_s_km")
    return {"label": "匀速跑", "kind": "continuous",
            "work_segments": 0, "rest_segments": 0, "pace_s_km": pace}


HR_VALID_MIN = 90.0      # 心率有效性钳制：腕式脱落/误录的平均心率不参与对照
HR_VALID_MAX = 220.0
FAST_PACE_S = 240.0      # 4:00/km：更快配速必须伴随足够心率，否则视为 GPS 漂移
FAST_PACE_HR_MIN = 130.0


def _valid_pace_hr(a: dict) -> bool:
    """一行活动是否可参与配速-心率对照（无效数据排除）：

    - 有配速/心率/时间戳
    - 心率 90–220（腕式传感器脱落/误录剔除）
    - max_hr 与 avg_hr 自洽（与课程分类同一套传感器垃圾保护）
    - 快于 4:00/km 的配速要求心率 ≥130（GPS 漂移假快配速心率异常低）
    """
    p = a.get("avg_pace_s_km")
    hr = a.get("avg_hr")
    if not p or not hr or not a.get("start_ts"):
        return False
    if not (HR_VALID_MIN <= hr <= HR_VALID_MAX):
        return False
    mx = a.get("max_hr")
    if mx and (mx < 120 or mx < hr):
        return False
    if p < FAST_PACE_S and hr < FAST_PACE_HR_MIN:
        return False
    return True


def weekly_pace_hr(activities: list[dict], start: date, end: date) -> list[dict]:
    """各周平均配速与平均心率（ISO 周聚合），供「配速-心率变化曲线」。

    activities: 含 start_ts/avg_pace_s_km/avg_hr/distance_m 的活动（任意顺序）。
    返回按周降序（最新在前）：[{week_start, avg_pace_s_km, avg_hr, runs,
    distance_km}]，仅包含有效数据（_valid_pace_hr）的活动周。
    """
    from ..utils import dates as dutil
    buckets: dict[str, list[dict]] = {}
    for a in activities:
        if not _valid_pace_hr(a):
            continue
        day = dutil.ts_to_date(a["start_ts"])
        if day < start or day > end:
            continue
        week_start = day - timedelta(days=day.weekday())
        buckets.setdefault(week_start.isoformat(), []).append(a)
    out = []
    for week in sorted(buckets, reverse=True):
        rows = buckets[week]
        # 距离加权平均配速与平均心率（同口径）：10km 长跑与 3km 放松跑
        # 不该等权——短慢跑会把周平均心率/配速拉向错误方向
        dists = [(a.get("distance_m") or 0) for a in rows]
        total_dist = sum(dists)
        wsum = sum(d or 1 for d in dists)
        pace = (sum((a["avg_pace_s_km"] or 0) * (d or 1) for a, d in zip(rows, dists))
                / wsum) if rows else None
        out.append({
            "week_start": week,
            "avg_pace_s_km": round(pace, 1) if pace else None,
            "avg_hr": round(sum((a["avg_hr"] or 0) * (d or 1)
                                for a, d in zip(rows, dists)) / wsum, 1) if rows else None,
            "runs": len(rows),
            "distance_km": round(total_dist / 1000, 1),
        })
    return out


def weekly_subjective(activities: list[dict], start: date, end: date) -> list[dict]:
    """各周平均主观感受 / 用力程度（ISO 周聚合），供健康页的「主观负荷」曲线。

    activities: 含 start_ts/feel/rpe/distance_m 的活动。
    返回按周降序：[{week_start, runs, rpe_avg, rpe_n, feel_avg, feel_n}]。

    用简单平均而不是像配速那样按距离加权：RPE 是「这一趟的主观用力」，
    10km 跑的一次不是 3km 跑的 3 倍信息量——加权会把周均值变成「长跑怎么说」。
    没标标签的周仍然输出（rpe_avg=None），否则曲线会在没跑步的周断开。
    """
    from ..utils import dates as dutil
    buckets: dict[str, list[dict]] = {}
    for a in activities:
        ts = a.get("start_ts")
        if not ts:
            continue
        day = dutil.ts_to_date(ts)
        if day < start or day > end:
            continue
        week_start = day - timedelta(days=day.weekday())
        buckets.setdefault(week_start.isoformat(), []).append(a)
    out = []
    for week in sorted(buckets, reverse=True):
        rows = buckets[week]
        rpes = [a["rpe"] for a in rows if a.get("rpe")]
        feels = [a["feel"] for a in rows if a.get("feel")]
        out.append({
            "week_start": week,
            "runs": len(rows),
            "rpe_n": len(rpes),
            "rpe_avg": round(sum(rpes) / len(rpes), 1) if rpes else None,
            "feel_n": len(feels),
            "feel_avg": round(sum(feels) / len(feels), 1) if feels else None,
        })
    return out


PACE_BIN_S = 30          # 配速梯度档宽（s/km）
PACE_BIN_MIN_S = 180     # 3:00/km：更快的是坏数据/短冲刺测试，不参与对照
PACE_BIN_MAX_S = 900     # 15:00/km：更慢的不是跑步（走路/通勤），不参与对照
MIN_BIN_RUNS = 2         # 每档每期至少 2 次才出点（单次跑噪声太大）
# 整档最少样本数：一次课的两个段就能被滚动窗摊成 3 个点，画出「假趋势」
# （真实库里 6:40 档只有 2 段·1.5km）。样本太薄的档不进下拉框。
MIN_BIN_SEGS = 4

# ---- 周化同配速心率视图（比 pace_bin_hr 更细的梯度 + 自然周刻度）----
PACE_BIN_WEEKLY_S = 20       # 周化视图档宽：20s/km（3:00/3:20/3:40… 正好把 3:20 做成档界）
PACE_BIN_WEEKS = 16          # 默认窗口：近 16 个自然周
# 次内分段口径：整场平均配速会把间歇课抹平（3:20/km 的重复跑整场看是 4:30），
# 改用 structure_json 的段级 pace_s_km/avg_hr 后，快档才有样本。实测
# （2026-10-02 真实库近 16 周）：整场口径 3:20–3:45 档完全为空，段级口径
# 3:00/3:20/3:40 分别有 16/42/11 段、出点 13/13/11 周。
PACE_SEG_SKIP_TYPES = ("rest",)  # 组间休息段不进分桶（走路恢复的心率被前一组快跑污染）
# 4 周窗口：既是首/末对照的块宽，也是周曲线每个点的滚动窗宽。
# 实测（2026-10-02 真实库）：当周单点口径下主配速档 16 周只有 8 周出点，
# 曲线断成一段段；改滚动 4 周后 5:00/5:30/4:45 档拉满 16/16。
PACE_TREND_EDGE_WEEKS = 4
HR_TREND_FLAT_BPM = 3        # 同配速心率持平带（±3 bpm 内视为无变化）

# ---- 课程分类 ----
SPRINT_MAX_DIST_M = 500.0    # ≤500m 的跑段才可能算冲刺段（R 距离区间）
SPRINT_PACE_FACTOR = 0.85    # 快于整体配速 15% 才算冲刺（相对强度）
WALK_MIN_PACE_S_KM = 480.0   # 休息段慢于 8:00/km = 走路，否则慢跑
# 心率区 → 课程类别；由轻到重。有静息心率时按 %HRR（储备心率）解释，
# 否则按 %HRmax。区带以两个乳酸阈值为生理界标（第十四批整改细化）：
#   LT1（≈78% HRR）以下 = 纯有氧（恢复 + 低/中有氧）；
#   LT1 ~ LT2（≈88% HRR）= 高强度有氧（耐力上限建设区）；
#   ≥ LT2 = 阈值与无氧（质量训练区）。
# 低/中/高有氧的细分依据：LT1 线下是「轻松跑得动」的基础有氧，线上到
# LT2 是高强度有氧（长时间维持会快速累积疲劳的顶格有氧）。
# recovery 线取 60%（Z1 顶）：训练有素者恢复跑通常压在 65%HRmax 以下，
# 62%HRR 会把轻松慢跑（用户实测 121-137）误划成恢复。
LT1_HRR = 0.78
LT2_HRR = 0.88
HR_ZONE_KINDS = [
    ("recovery", 0.0, 0.60, "恢复跑"),
    ("easy", 0.60, 0.70, "低有氧跑"),
    ("aerobic", 0.70, LT1_HRR, "中有氧跑"),
    ("high_aerobic", LT1_HRR, LT2_HRR, "高有氧跑"),
    ("tempo", LT2_HRR, 0.96, "阈值跑"),
    ("anaerobic", 0.96, 1.0, "无氧/冲刺"),
]
# 区带公开元数据（供前端画「本次训练相对 LT1/LT2 的位置」条带图）
ZONE_META = [{"key": k, "name": n, "lo": lo, "hi": hi}
             for k, lo, hi, n in HR_ZONE_KINDS]
SEG_KIND_LABELS = {
    "sprint": "冲刺段", "fast": "快跑段", "walk": "休息·走路",
    "jog": "休息·慢跑", "stand": "休息·静止", "warmup": "热身/冷身",
}


def estimate_max_hr(birth_year: int | None) -> float | None:
    """无手表/手动 max_hr 时的经验估计（Tanaka 公式）。"""
    if not birth_year:
        return None
    age = max(0, date.today().year - birth_year)
    return round(208 - 0.7 * age, 1)


def infer_max_hr(peaks: list[float], min_n: int = 20) -> dict | None:
    """从活动采样峰值推断真实最大心率（比年龄公式准一个量级）。

    peaks: 每条活动的采样最大心率（一次训练可能摸不到 max_hr，
    但多活动峰值的前 5 均值是公认的稳健估计，单次腕式心率毛刺被稀释）。
    返回 {value, n, p99, top5_mean}；样本不足或数值离群（<160 / >220）
    时返回 None（宁缺毋滥，不拿垃圾数据覆盖档案）。
    """
    peaks = [p for p in peaks if p and 60 <= p <= 220]
    if len(peaks) < min_n:
        return None
    ps = sorted(peaks, reverse=True)
    top5 = ps[:5]
    value = round(sum(top5) / len(top5), 1)
    if value < 160:
        return None
    return {"value": value, "n": len(ps),
            "p99": ps[max(0, int(len(ps) * 0.01))],
            "top5_mean": value}


def pace_bin_hr(activities: list[dict], start: date, end: date,
                bin_s: int = PACE_BIN_S, periods: int | None = None) -> dict:
    """同配速不同时期的平均心率对照：配速按 bin_s 梯度分桶 × 时期等宽切分。

    目的：直接回答「同一配速下，不同时期的平均心率是多少」——
    同一配速档心率更低 = 有氧能力进步。比「周平均配速 vs 周平均心率」
    更直观（后者两条轴都在变，无法对照）。

    activities: 含 start_ts/avg_pace_s_km/avg_hr/distance_m 的活动。
    返回 {bins: [{start_s, end_s}], periods: [{label, start, end,
           hr: [每档心率或 None], runs: [次数], distance_km: [跑量]}]}，
    hr/runs/distance_km 与 bins 对齐；不足 MIN_BIN_RUNS 次的格子为 None。
    """
    from ..utils import dates as dutil
    rows = []
    for a in activities:
        if not _valid_pace_hr(a):
            continue  # 无效数据排除：心率离群/传感器垃圾/GPS 漂移假快配速
        p = a["avg_pace_s_km"]
        if p < PACE_BIN_MIN_S or p > PACE_BIN_MAX_S:
            continue  # 钳制：只对照真实跑步配速，垃圾值不撑爆坐标轴
        day = dutil.ts_to_date(a["start_ts"])
        if day < start or day > end:
            continue
        rows.append((day, a))
    if not rows:
        return {"bins": [], "periods": []}

    days = (end - start).days + 1
    n_periods = periods or max(2, min(6, round(days / 40)))
    per = days / n_periods
    # 时期边界（含起含止）：第 i 期 = [start + i*per, start + (i+1)*per - 1]
    p_start = [start + timedelta(days=int(i * per)) for i in range(n_periods)]
    p_end = [start + timedelta(days=int((i + 1) * per) - 1) for i in range(n_periods)]
    p_end[-1] = end

    # 先按「时期 × 配速档」聚合（档位用起始秒数做键）
    # cells: (period_idx, bin_start) -> [dist_sum, hr_dist_wsum, runs]
    cells: dict[tuple[int, int], list[float]] = {}
    for day, a in rows:
        pi = min(int((day - start).days / per), n_periods - 1)
        b = int(a["avg_pace_s_km"] // bin_s) * bin_s
        dist = a.get("distance_m") or 1
        cell = cells.setdefault((pi, b), [0.0, 0.0, 0])
        cell[0] += dist
        cell[1] += a["avg_hr"] * dist
        cell[2] += 1

    # 坐标轴只覆盖「可见档」：某个时期达到 MIN_BIN_RUNS 的档位。
    # 各档每个时期都只有 1 次跑步的散步档不参与定轴，避免撑爆横轴。
    visible = sorted({b for (pi, b), c in cells.items() if c[2] >= MIN_BIN_RUNS})
    if not visible:
        return {"bins": [], "periods": []}
    lo, hi = visible[0], visible[-1]
    bin_starts = list(range(lo, hi + bin_s, bin_s))

    periods_out = []
    for pi in range(n_periods):
        hr_arr, runs_arr, dist_arr = [], [], []
        for b in bin_starts:
            cell = cells.get((pi, b))
            if cell and cell[2] >= MIN_BIN_RUNS:
                hr_arr.append(round(cell[1] / cell[0], 1))
                runs_arr.append(cell[2])
                dist_arr.append(round(cell[0] / 1000, 1))
            else:
                hr_arr.append(None)
                runs_arr.append(0 if not cell else int(cell[2]))
                dist_arr.append(0.0 if not cell else round(cell[0] / 1000, 1))
        periods_out.append({
            # 短标签带年份（YY/MM）：一年窗口跨两个年份，纯 MM-DD 有歧义；
            # 长格式 6 项会让图例换行压住 x 轴
            "label": f"{p_start[pi].year % 100:02d}/{p_start[pi].month:02d}",
            "start": p_start[pi].isoformat(), "end": p_end[pi].isoformat(),
            "hr": hr_arr, "runs": runs_arr, "distance_km": dist_arr,
        })
    # 没有有效数据点（无档位达到 MIN_BIN_RUNS）的时期整行是死线，
    # 图例里徒增噪声（真实数据：一年里前 3 期零跑步）→ 丢弃
    periods_out = [p for p in periods_out if max(p["runs"]) >= MIN_BIN_RUNS]
    # 最新在前：对照从最近的时期往回看，最近一条加粗高亮最直观
    periods_out.reverse()
    return {
        "bins": [{"start_s": b, "end_s": b + bin_s} for b in bin_starts],
        "periods": periods_out,
        "summary": _pace_hr_summary(periods_out, bin_starts),
    }


def _pace_hr_summary(periods: list[dict], bin_starts: list[int]) -> dict:
    """对照摘要：最近期 vs 最初期在同一配速档的平均心率差。

    periods 最新在前（periods[0]=最近）。只对比首尾两期都达到
    MIN_BIN_RUNS 的档；取两期跑量合计最大的档作为代表档（最常跑的
    配速档，避免单次极端档——如 GPS 漂移假快配速——带偏头条结论）。"""
    if len(periods) < 2:
        return {"note": "", "best_drop": None, "best_label": None}
    latest, earliest = periods[0], periods[-1]
    best: tuple[float, int] | None = None
    for bi, b in enumerate(bin_starts):
        l, e = latest["hr"][bi], earliest["hr"][bi]
        if l is None or e is None:
            continue
        w = latest["runs"][bi] + earliest["runs"][bi]
        drop = l - e
        if best is None or w > best[1]:
            best = (drop, w, b)
    if best is None:
        return {"note": "首尾时期缺少同一配速档的对照数据", "best_drop": None, "best_label": None}
    drop, _w, b = best
    m, sec = divmod(b, 60)
    label = f"{m}:{sec:02d}"
    if drop <= -HR_TREND_FLAT_BPM:
        return {"note": f"同一配速（{label}/km）下平均心率较最初时期下降 {abs(drop):.0f} bpm"
                        f"——有氧能力进步",
                "best_drop": round(drop, 1), "best_label": label}
    if drop >= HR_TREND_FLAT_BPM:
        return {"note": f"同一配速（{label}/km）下平均心率较最初时期上升 {drop:.0f} bpm"
                        f"——注意疲劳/恢复不足或天气影响",
                "best_drop": round(drop, 1), "best_label": label}
    return {"note": "同一配速下平均心率与最初时期基本持平（±3 bpm 内）",
            "best_drop": round(drop, 1), "best_label": label}


def _pace_week_note(drop: float | None, label: str, edge: int) -> str:
    """单档周趋势的结论句（与 pace_bin_hr 同一套 ±3 bpm 阈值）。"""
    if drop is None:
        return f"首/末各 {edge} 周样本不足，暂无法对照"
    if drop <= -HR_TREND_FLAT_BPM:
        return (f"同一配速（{label}/km）下平均心率较最初 {edge} 周下降 {abs(drop):.0f} bpm"
                f"——有氧能力进步")
    if drop >= HR_TREND_FLAT_BPM:
        return (f"同一配速（{label}/km）下平均心率较最初 {edge} 周上升 {drop:.0f} bpm"
                f"——注意疲劳/恢复不足或天气影响")
    return f"同一配速（{label}/km）下平均心率与最初 {edge} 周基本持平（±3 bpm 内）"


def pace_hr_segments(activities: list[dict]) -> list[dict]:
    """把活动行摊平成「次内分段」配速-心率行（同配速心率对照的取数口径）。

    为什么要分段：一次跑步的**整场平均配速**会把间歇课抹平——3:20/km 的
    重复跑整场看是 4:30，于是快配速档永远没有样本。改用 structure_json 的
    段级 pace_s_km/avg_hr 后，间歇课被拆成 work/rest 段，快档才画得出趋势。
    匀速跑的结构本就是一段 continuous（≈整场），所以段级口径完整覆盖整场
    口径，且各段距离之和仍是整场距离——不会重复计数。

    组间休息（type="rest"，通常是走路恢复）不进分桶：其心率受前一组快跑
    影响而偏高，会污染「同配速对应心率」的对照；热身/冷身（recovery）是
    真实的轻松跑，保留。

    无 structure（CSV/FIT 手动导入不生成结构）时回退整场一行，口径与
    改版前一致，不因缺结构就把整次跑丢掉。

    activities: activity_repo.list_structure_rows 的行。
    返回行满足 _valid_pace_hr 的字段契约：
    {start_ts, distance_m, avg_pace_s_km, avg_hr, max_hr, type}。
    """
    from ..utils import jsonutil
    rows = []
    for a in activities:
        # 段级没有自己的峰值心率，整场 max 借用：整场心率垃圾的时段级一起剔除
        base = {"start_ts": a.get("start_ts"), "max_hr": a.get("max_hr")}
        segs = jsonutil.loads(a.get("structure_json")) or []
        kept = 0
        for s in segs:
            if (s.get("type") or "") in PACE_SEG_SKIP_TYPES:
                continue
            rows.append({
                **base,
                "distance_m": s.get("distance_m"),
                "avg_pace_s_km": s.get("pace_s_km"),
                "avg_hr": s.get("avg_hr"),
                "type": s.get("type") or "continuous",
            })
            kept += 1
        if not kept:
            rows.append({
                **base,
                "distance_m": a.get("distance_m"),
                "avg_pace_s_km": a.get("avg_pace_s_km"),
                "avg_hr": a.get("avg_hr"),
                "type": "whole",
            })
    return rows


def pace_bin_weekly(activities: list[dict], end: date, weeks: int = PACE_BIN_WEEKS,
                    bin_s: int = PACE_BIN_WEEKLY_S) -> dict:
    """同配速档的近 N 个自然周心率趋势（周化 + 细梯度，供「选定档 → 折线」）。

    与 pace_bin_hr 的取舍不同：这里时期按 ISO 自然周切（每周一个点）、档宽
    更细（20s），回答「这一个配速档，近 16 周心率怎么变」。周样本天然薄
    （实测多数周每档仅 1–2 个样本），当周单点会让曲线断成一段段，因此主曲线
    用**滚动 PACE_TREND_EDGE_WEEKS 周窗口**的距离加权均值（每点 = 该周及之前
    若干周），逐点连续；当周实际值另存 `hr` 供 tooltip 说明「这周练了没」。
    每档的首/末各 PACE_TREND_EDGE_WEEKS 周均值（early_hr / recent_hr）与
    滚动曲线两端重合，结论句和参考线因此自洽。

    activities: 已被 pace_hr_segments 摊平的**段级行**（含 start_ts/
        avg_pace_s_km/avg_hr/distance_m）。直接喂整场活动行也能跑，但那样
        间歇课的快段会被整场均值抹平（见 pace_hr_segments 的说明）。
        **需多喂 roll-1 周的数据**（流水线见 bridge 的 list_pace_bin_weekly），
        否则最早几个点的滚动窗口会残缺。
    end: 窗口右端（最后一周为进行中的部分周，标 partial=True）。
    返回 {bin_s, weeks: [{start, end, label, partial}], roll_weeks,
    default_start_s, bins: [{start_s, end_s, label, segs, distance_km,
    hr, hr_roll, week_segs, early_hr, recent_hr, drop, note}]}；bins 按
    跑量降序（跑得最多的档排最前，UI 默认选它）；滚动点不足 2 个、或总样本
    少于 MIN_BIN_SEGS 的薄档连不成线，都不进 bins。
    """
    from ..utils import dates as dutil
    weeks = max(2, min(52, int(weeks)))
    roll = max(1, min(PACE_TREND_EDGE_WEEKS, weeks))
    end_mon = end - timedelta(days=end.weekday())
    mons = [end_mon - timedelta(weeks=weeks - 1 - i) for i in range(weeks)]
    lo = mons[0]
    # 每个周的滚动窗口要往回看 roll-1 周，故数据接受范围比展示范围早这么多——
    # 这样 16 个点每个都建立在等宽的 roll 周窗上（前几点不会因窗口残缺而偏薄）
    lo_data = lo - timedelta(weeks=roll - 1)

    # cells: (week_idx, bin_start) -> [dist_sum, hr_dist_wsum, n]；week_idx 可为负
    cells: dict[tuple[int, int], list[float]] = {}
    for a in activities:
        if not _valid_pace_hr(a):
            continue
        p = a["avg_pace_s_km"]
        if p < PACE_BIN_MIN_S or p > PACE_BIN_MAX_S:
            continue
        day = dutil.ts_to_date(a["start_ts"])
        if day < lo_data or day > end:
            continue
        wi = (day - timedelta(days=day.weekday()) - lo).days // 7
        dist = a.get("distance_m") or 1
        c = cells.setdefault((wi, int(p // bin_s) * bin_s), [0.0, 0.0, 0])
        c[0] += dist
        c[1] += a["avg_hr"] * dist
        c[2] += 1

    weeks_out = [{
        "start": m.isoformat(),
        "end": min(m + timedelta(days=6), end).isoformat(),
        "label": f"{m.month:02d}/{m.day:02d}",
        "partial": m + timedelta(days=6) > end,   # 最后一周通常只过了几天
    } for m in mons]

    edge = min(PACE_TREND_EDGE_WEEKS, weeks // 2)

    def _span(b: int, wi_to: int, n_weeks: int) -> list[float] | None:
        """[wi_to-n_weeks+1, wi_to] 各周的距离加权均值（不足 MIN_BIN_RUNS 返回 None）。"""
        d = w = n = 0.0
        for wi in range(wi_to - n_weeks + 1, wi_to + 1):
            c = cells.get((wi, b))
            if c:
                d += c[0]
                w += c[1]
                n += c[2]
        return round(w / d, 1) if n >= MIN_BIN_RUNS and d else None

    # 每档的总样本数（含展示窗之前的 roll-1 周，那是滚动曲线的真实依据）
    bin_totals: dict[int, int] = {}
    for (_w, b), c in cells.items():
        bin_totals[b] = bin_totals.get(b, 0) + int(c[2])

    bins_out = []
    for b in sorted({b for (_w, b) in cells}):
        if bin_totals[b] < MIN_BIN_SEGS:
            continue  # 样本太薄：一次课的几个段也能摊出「趋势」，那是假信号
        hr_arr, roll_arr, segs_arr = [], [], []
        dist_sum = 0.0
        for wi in range(weeks):
            c = cells.get((wi, b))
            # hr：当周实际（横轴的诚实刻度，也用于 tooltip 说明该周练了没）
            hr_arr.append(round(c[1] / c[0], 1)
                          if c and c[2] >= MIN_BIN_RUNS else None)
            # hr_roll：滚动 roll 周距离加权——主曲线用它，逐点连续、不再是断线
            roll_arr.append(_span(b, wi, roll))
            segs_arr.append(int(c[2]) if c else 0)
            dist_sum += c[0] if c else 0.0
        if sum(1 for v in roll_arr if v is not None) < 2:
            continue  # 单点连不成趋势线，不进下拉框

        early, recent = _span(b, edge - 1, edge), _span(b, weeks - 1, edge)
        drop = (round(recent - early, 1)
                if early is not None and recent is not None else None)
        m, s = divmod(b, 60)
        label = f"{m}:{s:02d}"
        bins_out.append({
            "start_s": b, "end_s": b + bin_s, "label": label,
            "segs": int(sum(segs_arr)),
            "distance_km": round(dist_sum / 1000, 1),
            "hr": hr_arr, "hr_roll": roll_arr, "week_segs": segs_arr,
            "early_hr": early, "recent_hr": recent, "drop": drop,
            "note": _pace_week_note(drop, label, edge),
        })

    # 跑量最大的档排最前（跑得最多的配速 = 训练主配速）→ UI 默认选中。
    # 不能用样本段数排序：间歇课的段又短又多，段级口径下 3:20 档有 41 段却只有
    # 16.6km，而主配速 5:00 档 35 段有 314km——按段数排会把默认档停在间歇配速上。
    bins_out.sort(key=lambda x: (-x["distance_km"], x["start_s"]))
    return {
        "bin_s": bin_s, "weeks": weeks_out, "roll_weeks": roll,
        "bins": bins_out,
        "default_start_s": bins_out[0]["start_s"] if bins_out else None,
    }


def _seg_kind(seg: dict, whole_pace: float | None) -> str | None:
    """单段细分：work → 冲刺段/快跑段；rest → 走路/慢跑/静止；recovery → 热身冷身。"""
    t = seg.get("type")
    if t == "recovery":
        return "warmup"
    if t == "rest":
        p = seg.get("pace_s_km")
        if not seg.get("distance_m") or not p:
            return "stand"
        return "walk" if p >= WALK_MIN_PACE_S_KM else "jog"
    if t == "work":
        p = seg.get("pace_s_km")
        dist = seg.get("distance_m") or 0
        if (whole_pace and p and dist <= SPRINT_MAX_DIST_M
                and p <= whole_pace * SPRINT_PACE_FACTOR):
            return "sprint"
        return "fast"
    return None


def classify_workout(segments: list[dict], duration_s=None, distance_m=None,
                     avg_hr=None, max_hr=None, rest_hr=None) -> dict:
    """课程级识别（不止单一平均配速）：
    - 间歇跑：跑段细分快跑段/冲刺段，休息段细分走路/慢跑/静止
    - 重复跑：只有跑段没有可识别休息段（自动暂停切掉了休息圈）
    - 匀速跑按心率区归类：恢复/低有氧/中有氧/高有氧（LT1 界）/阈值（LT2 界）/
      无氧冲刺 六带（HR_ZONE_KINDS，带 LT1/LT2 生理锚点）。
      静息心率已知时用 Karvonen 储备心率（%HRR）——训练有素者储备大，
      用 %HRmax 会把「基础有氧」课（实测 73-77%HRmax）整体误升一档；
      rest_hr 缺失时回退 %HRmax。

    返回 {kind, label, work: {fast, sprint}, rest: {walk, jog, stand},
          hr_pct, hr_metric: "hrr"|"hrmax"|None, lt1, lt2,
          zones: [区带元数据（前端画强度条带）],
          seg_kinds: [每段细分]（与 segments 对齐）}。
    """
    segs = segments or []
    whole_pace = _overall(duration_s, distance_m, segs).get("pace_s_km")
    seg_kinds = [_seg_kind(s, whole_pace) for s in segs]
    work_n = sum(1 for s in segs if s.get("type") == "work")
    rest_n = sum(1 for s in segs if s.get("type") == "rest")
    work_kinds = [k for k in seg_kinds if k in ("fast", "sprint")]
    rest_kinds = [k for k in seg_kinds if k in ("walk", "jog", "stand")]
    # 传感器异常保护：max_hr < 120 或 max_hr < avg_hr（不可能组合）说明
    # 心率数据不可信（腕式传感器脱落/误录），不参与心率区归类，否则
    # 一条 avg=52 的垃圾记录会被判成「恢复跑」污染统计
    if max_hr and (max_hr < 120 or (avg_hr and max_hr < avg_hr)):
        avg_hr = None
    hr_pct = None
    hr_metric = None
    if avg_hr and max_hr:
        if rest_hr and max_hr > rest_hr and avg_hr > rest_hr:
            # Karvonen 储备心率
            hr_pct = round((avg_hr - rest_hr) / (max_hr - rest_hr), 3)
            hr_metric = "hrr"
        else:
            hr_pct = round(avg_hr / max_hr, 3)
            hr_metric = "hrmax"

    def _counts(kinds):
        return {k: kinds.count(k) for k in dict.fromkeys(kinds)}

    if work_n and rest_n:
        wc = _counts(work_kinds)
        label = f"间歇跑：{work_n} 组跑段"
        if wc.get("sprint"):
            label += f"（冲刺段 ×{wc['sprint']}）"
        if wc.get("fast"):
            label += f"（快跑段 ×{wc['fast']}）"
        rc = _counts(rest_kinds)
        label += f"，休息 {rest_n} 段"
        if rc:
            names = {"walk": "走路", "jog": "慢跑", "stand": "静止"}
            label += "（" + "/".join(names[k] for k in rc) + "）"
        return {"kind": "interval", "label": label,
                "work": {"fast": wc.get("fast", 0), "sprint": wc.get("sprint", 0)},
                "rest": {"walk": rc.get("walk", 0), "jog": rc.get("jog", 0),
                         "stand": rc.get("stand", 0)},
                "hr_pct": hr_pct, "hr_metric": hr_metric,
                "lt1": LT1_HRR, "lt2": LT2_HRR, "zones": ZONE_META,
                "seg_kinds": seg_kinds}

    if work_n >= 2:
        # 只有快段没有休息段：间歇课但休息圈被自动暂停吞掉（Garmin 常见）
        wc = _counts(work_kinds)
        label = f"重复跑：{work_n} 组"
        if wc.get("sprint"):
            label += f"（冲刺段 ×{wc['sprint']}）"
        if wc.get("fast"):
            label += f"（快跑段 ×{wc['fast']}）"
        label += "，休息未记录（自动暂停）"
        return {"kind": "repeats", "label": label,
                "work": {"fast": wc.get("fast", 0), "sprint": wc.get("sprint", 0)},
                "rest": {"walk": 0, "jog": 0, "stand": 0},
                "hr_pct": hr_pct, "hr_metric": hr_metric,
                "lt1": LT1_HRR, "lt2": LT2_HRR, "zones": ZONE_META,
                "seg_kinds": seg_kinds}

    # 匀速跑：按心率区归类；缺心率/缺 max_hr 时无法归类
    kind, label = "unknown", "匀速跑（缺心率数据）"
    if hr_pct is not None:
        for k, lo, hi, name in HR_ZONE_KINDS:
            if lo <= hr_pct < hi:
                kind, label = k, name
                break
    return {"kind": kind, "label": label,
            "work": {"fast": 0, "sprint": 0},
            "rest": {"walk": 0, "jog": 0, "stand": 0},
            "hr_pct": hr_pct, "hr_metric": hr_metric,
            "lt1": LT1_HRR, "lt2": LT2_HRR, "zones": ZONE_META,
            "seg_kinds": seg_kinds}
