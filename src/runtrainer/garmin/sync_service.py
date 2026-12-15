"""Garmin 同步编排：登录 → 档案 → 活动增量 → 每日健康 → 断点状态记录。

失败统一抛 AdapterError 并写入 sync_state.last_error，由 UI 横幅提示降级
（手动导入不受影响）。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

from ..db.repos import activity_repo, health_repo, profile_repo, sync_repo
from ..domain import activity_edit
from ..domain.workout_analysis import infer_max_hr
from ..services import settings_service
from ..utils import dates
from .adapter import AdapterError, GarminAdapter, RawActivity, RawDailyHealth
from .coros_adapter import CorosAdapter
from .garminconnect_adapter import GarminConnectAdapter
from .mock_adapter import MockAdapter
from .personal_api_adapter import GarminPersonalApiAdapter

log = logging.getLogger(__name__)

SOURCE = "garmin"
DEFAULT_LOOKBACK_DAYS = 365
HEALTH_MAX_BACKFILL_DAYS = 365
# 健康回溯分批：每天 4 个端点（sleep/hrv/stress/summary），全年约 1500 次
# 调用，单轮拉完会超时/限流 → 每轮最多 HEALTH_DAYS_PER_SYNC 天，
# 分多轮逐步回填一年（每轮断点推进，可断点续传）
HEALTH_DAYS_PER_SYNC = 90
# 同一健康日连续这么多轮拉取失败后跳过它（否则断点会永久卡在失败日）
HEALTH_RETRY_LIMIT = 3
# 不足这个时长的记录视为误触（手表刚开就停；真实库里的误触都在 45 秒内）
MIN_VALID_DURATION_S = 45
# 新活动详情回填窗口：与概要拉取范围一致（一年）——用户要求历史数据
# 具体到圈/课程，只回填半年会让更早的活动没有结构，课程识别只剩平均配速
DETAIL_BACKFILL_WINDOW_DAYS = 365
# 同步后自动 AI 分析失败后的冷却：LLM 调用慢/429/解析失败时连点同步
# 会反复重试同一批活动（每次最长 ~2×超时）。失败后 X 秒内跳过分析，
# 只把失败原因写日志——同步本身已不被分析阻塞（分析在后台线程跑）。
AUTO_ANALYZE_COOLDOWN_S = 600

# 登录失败退避：账号被锁/密码错误/风控（ACCOUNT_LOCKED、401、403、429）时，
# 每 5 分钟一轮的自动同步会不停重试密码登录，反而延长锁定时间 → 指数退避。
AUTH_BACKOFF_BASE_S = 600
AUTH_BACKOFF_MAX_S = 3600
_AUTH_ERROR_MARKERS = ("account_locked", "401", "unauthorized", "invalid username",
                       "403", "cloudflare", "429", "too many login")
_auth_state_lock = threading.Lock()
_auth_fail_count = 0
_auth_block_until = 0.0
_auth_last_error = ""


def _is_auth_error(msg: str) -> bool:
    m = msg.lower()
    return any(k in m for k in _AUTH_ERROR_MARKERS)


def _auth_backoff_remaining() -> float:
    with _auth_state_lock:
        return _auth_block_until - time.time()


def _note_auth_success() -> None:
    global _auth_fail_count, _auth_block_until, _auth_last_error
    with _auth_state_lock:
        _auth_fail_count, _auth_block_until, _auth_last_error = 0, 0.0, ""


def _note_auth_failure(err: str) -> None:
    global _auth_fail_count, _auth_block_until, _auth_last_error
    if not _is_auth_error(err):
        return
    with _auth_state_lock:
        _auth_fail_count += 1
        wait = min(AUTH_BACKOFF_MAX_S,
                   AUTH_BACKOFF_BASE_S * 2 ** (_auth_fail_count - 1))
        _auth_block_until = time.time() + wait
        _auth_last_error = err
    log.warning("Garmin 登录失败（连续 %d 次），%d 秒内不再重试登录：%s",
                _auth_fail_count, wait, err)


# 后台自动分析互斥（进程内）：并发同步只允许一个分析线程
_auto_analyze_lock = threading.Lock()


def _auto_analyze_worker() -> None:
    """同步后自动分析的后台线程体：失败只记日志+写冷却时间，不打扰主流程。"""
    if not _auto_analyze_lock.acquire(blocking=False):
        log.info("已有后台自动分析在跑，本轮跳过")
        return
    try:
        from ..services import coach_service
        state = sync_repo.get_sync_state(SOURCE)
        meta = json.loads(state["meta_json"]) if state["meta_json"] else {}
        fail_ts = meta.get("analysis_fail_ts")
        if fail_ts and time.time() - float(fail_ts) < AUTO_ANALYZE_COOLDOWN_S:
            log.info("自动分析在失败冷却期内（%ds 前失败），本轮跳过", time.time() - float(fail_ts))
            return
        res = coach_service.auto_analyze_new_activities()
        if res:
            log.info("后台自动分析完成：%s", res)
    except Exception as e:
        log.warning("同步后自动分析失败（后台，非致命，%ds 内不再重试）: %s",
                    AUTO_ANALYZE_COOLDOWN_S, e)
        try:
            # 只原子更新冷却时间戳（读-合并-写）：主流程可能刚推进过游标
            sync_repo.merge_sync_meta(SOURCE, {"analysis_fail_ts": time.time()})
        except Exception:
            pass
    finally:
        _auto_analyze_lock.release()


def _maybe_auto_analyze_async() -> str | None:
    """把同步后自动分析移出同步关键路径：Garmin 数据入库后立即返回，
    AI 分析在 daemon 线程慢慢跑（消息就绪后教练页可见）。

    此前分析同步执行——模型慢/429/超时会拖住同步按钮几十秒到数分钟，
    是「同步慢」的主因（Garmin 拉取本身秒级）。返回给 stats 的提示文案。
    """
    try:
        state = sync_repo.get_sync_state(SOURCE)
        meta = json.loads(state["meta_json"]) if state["meta_json"] else {}
        fail_ts = meta.get("analysis_fail_ts")
        if fail_ts and time.time() - float(fail_ts) < AUTO_ANALYZE_COOLDOWN_S:
            return "AI 自动分析在冷却期内跳过（上次分析失败，稍后再试）"
        threading.Thread(target=_auto_analyze_worker, daemon=True).start()
        return "AI 分析后台进行中（教练页稍后可见结果）"
    except Exception as e:
        log.warning("自动分析启动失败（非致命）: %s", e)
        return None


def get_adapter() -> GarminAdapter:
    """按设置返回适配器：mock / 佳明账号密码 / 佳明官方 Personal API / 高驰 COROS。"""
    if settings_service.is_mock_mode():
        return MockAdapter()
    source = settings_service.get_data_source()
    if source == "garmin_personal":
        api_key = settings_service.get_garmin_api_key()
        if not api_key:
            raise AdapterError("请先在设置页粘贴 Garmin Personal API Key")
        return GarminPersonalApiAdapter(api_key, is_cn=settings_service.is_garmin_cn())
    if source == "coros":
        tokens = settings_service.get_coros_tokens()
        if not tokens:
            raise AdapterError("请先在设置页连接高驰（COROS）账号")
        return CorosAdapter(tokens, on_tokens=settings_service.set_coros_tokens)
    username, password = settings_service.get_garmin_credentials()
    if not username or not password:
        raise AdapterError("请先在设置页配置 Garmin 账号")
    return GarminConnectAdapter(username, password, is_cn=settings_service.is_garmin_cn())


def _activity_source(adapter: GarminAdapter) -> str:
    """活动 source 列：佳明系（账号/官方 API/mock）沿用 garmin，高驰为 coros。

    同步状态行与断点键仍统一用 SOURCE="garmin"（表示「手表数据同步」这一通道），
    只有活动/健康行按实际品牌标注来源。
    """
    name = getattr(adapter, "name", "garmin") or "garmin"
    return "garmin" if name in ("garmin", "mock") else name


def _activity_to_row(a: RawActivity, source: str = SOURCE) -> dict:
    return {
        "source": source, "external_id": a.external_id, "file_path": None,
        "name": a.name, "sport": a.sport, "start_ts": a.start_ts,
        "tz_offset_min": a.tz_offset_min, "duration_s": a.duration_s,
        "distance_m": a.distance_m, "avg_pace_s_km": a.avg_pace_s_km,
        "avg_hr": a.avg_hr, "max_hr": a.max_hr, "avg_cadence": a.avg_cadence,
        "max_cadence": a.max_cadence, "stride_length_m": a.stride_length_m,
        "aerobic_te": a.aerobic_te, "anaerobic_te": a.anaerobic_te,
        "exercise_load": a.exercise_load,
        "elevation_gain_m": a.elevation_gain_m,
        "elevation_loss_m": a.elevation_loss_m, "calories": a.calories,
        # 主观数据只在详情接口有（列表概要为 None → upsert 会保留已存值）
        "feel": activity_edit.norm_feel(a.feel),
        "rpe": activity_edit.norm_rpe(a.rpe),
        "laps_json": json.dumps(a.laps, ensure_ascii=False) if a.laps else None,
        # 列表概要不知道有没有采样曲线；这个 0 不会冲掉已回填的 1（activity_repo
        # 的 upsert 有「采样标志不降级」收口，见迁移 0014）
        "has_samples": 0,
    }


def _health_to_fields(h: RawDailyHealth, source: str = SOURCE) -> dict:
    return {
        "source": source, "sleep_start_ts": h.sleep_start_ts, "sleep_end_ts": h.sleep_end_ts,
        "sleep_duration_s": h.sleep_duration_s, "deep_s": h.deep_s, "light_s": h.light_s,
        "rem_s": h.rem_s, "awake_s": h.awake_s, "sleep_score": h.sleep_score,
        "resting_hr": h.resting_hr, "avg_hr": h.avg_hr, "max_hr": h.max_hr,
        "hrv_avg_ms": h.hrv_avg_ms, "hrv_status": h.hrv_status, "stress_avg": h.stress_avg,
        "body_battery_min": h.body_battery_min, "body_battery_max": h.body_battery_max,
        "steps": h.steps, "raw_json": json.dumps(h.raw, ensure_ascii=False) if h.raw else None,
    }


def sync_all() -> dict:
    """完整同步。成功更新断点 meta；失败记录 error（保留断点）后抛 AdapterError。"""
    try:
        left = _auth_backoff_remaining()
        if left > 0:
            raise AdapterError(
                f"Garmin 登录失败（连续 {_auth_fail_count} 次），已暂停自动重试，"
                f"{int(left // 60) + 1} 分钟后恢复。上次原因：{_auth_last_error}"
            )
        # get_adapter 在 try 内：未配置账号等前置失败也要写入 sync_state，
        # 否则 UI 看不到任何失败迹象（此前静默显示"正常"）。
        adapter = get_adapter()
        try:
            adapter.login()
        except Exception as e:
            # 只对登录失败退避：已登录后的业务错误（单条活动/健康拉取失败）
            # 不该冻结后续同步
            _note_auth_failure(str(e))
            raise
        _note_auth_success()
        src = _activity_source(adapter)
        stats = {"profile": False, "activities": 0, "health_days": 0}

        # 1) 档案：真实适配器以新数据覆盖（含身高体重/vo2max），
        #    mock 演示仅填充空缺字段（演示数据不覆盖真实档案）
        try:
            p = adapter.fetch_profile()
            cur = profile_repo.get_profile() or {}
            if isinstance(adapter, MockAdapter):
                fill = {k: v for k, v in p.items()
                        if v is not None and not cur.get(k) and k in ("nickname", "sex", "birth_year")}
            else:
                fill = {k: v for k, v in p.items()
                        if v is not None and v != cur.get(k) and
                        k in ("nickname", "sex", "birth_year", "height_cm", "weight_kg", "vo2max")}
            if fill:
                profile_repo.upsert_profile(fill)
                stats["profile"] = True
        except Exception as e:
            log.warning("档案拉取失败（非致命）: %s", e)

        # 1.5) 真实模式下先清遗留演示健康行（upsert 合并会保留 mock 残留值，
        #      必须先删掉再回溯，避免假数据与真实数据混在一起）
        if not settings_service.is_mock_mode():
            removed_health = health_repo.purge_legacy_health()
            if removed_health:
                stats["health_purged"] = removed_health

        # 2) 活动增量（游标存于 meta.cursor_ts；失败不动游标，成功才推进）
        state = sync_repo.get_sync_state(SOURCE)
        meta = json.loads(state["meta_json"]) if state["meta_json"] else {}
        # 注意：last_sync_ts 语义是"上次尝试时间"，不能当游标用——
        # 否则每次同步都只拉最近 1 天。无游标时回溯 DEFAULT_LOOKBACK_DAYS。
        since_ts = meta.get("cursor_ts") or \
            int((datetime.now(timezone.utc) - timedelta(days=DEFAULT_LOOKBACK_DAYS)).timestamp())
        since = datetime.fromtimestamp(since_ts - 86400, timezone.utc)  # 重叠 1 天防漏
        # fetch_activities 内部按 Garmin 页偏移翻页拉全量（历史不再被截断）
        created = 0
        skipped = 0
        for a in adapter.fetch_activities(since, limit=100):
            # 误触记录（手表刚开始就按停：真实库有 11 条 <60 秒、2 条 0 距离）
            # 不计入训练量，也不该进能力评估
            if (a.duration_s or 0) < MIN_VALID_DURATION_S or (a.distance_m or 0) <= 0:
                skipped += 1
                continue
            _, is_new = activity_repo.upsert_activity(_activity_to_row(a, src))
            created += 1 if is_new else 0
        stats["activities"] = created
        if skipped:
            stats["activities_skipped"] = skipped

        # 2.2) 课表-活动自动配对（只补空值；执行率/周报/AI 复盘依赖它）
        if not settings_service.is_mock_mode():
            try:
                linked = _auto_link_plan_activities(dates.today())
                if linked:
                    stats["plan_linked"] = linked
            except Exception as e:
                log.warning("课表-活动配对失败（非致命）: %s", e)

        # 2.5) 详情回填：采样曲线（心率/配速/步频）+ 训练内容分段
        #      （间歇/休息识别）。仅真实模式；窗口内「新活动 + 已存但缺详情
        #      的旧活动」都回填——分页修复前的老数据只有概要，圈级/课程级
        #      信息缺失。单条失败不影响整体（下轮重试）。
        #      missing 直接查 DB 投影（本轮新活动概要已落库，自然含在其中），
        #      判据带 detail_attempted：真实无采样的活动拉过即不再重拉。
        if not settings_service.is_mock_mode():
            cutoff = int((datetime.now(timezone.utc)
                          - timedelta(days=DETAIL_BACKFILL_WINDOW_DAYS)).timestamp())
            missing = activity_repo.list_detail_missing(cutoff, src)
            if missing:
                filled = _backfill_activity_details(missing, src)
                if filled:
                    stats["details_backfilled"] = filled

        # 2.6) 分段规则升级：用库里已有采样重算窗口内活动的跑/休息/缓和结构
        #      （纯本地计算，不联网）。只在版本号落后时整轮做一次，失败不
        #      推进版本号，下轮重试。
        if not settings_service.is_mock_mode():
            from ..domain.workout_analysis import STRUCTURE_VERSION
            if int(meta.get("structure_version") or 0) < STRUCTURE_VERSION:
                try:
                    refreshed = _refresh_structures(cutoff, src)
                    meta["structure_version"] = STRUCTURE_VERSION
                    if refreshed:
                        stats["structures_refreshed"] = refreshed
                except Exception as e:
                    log.warning("分段结构重算失败（非致命，下轮重试）: %s", e)

        # 3) 每日健康（断点：上次健康同步日期；回溯上限一年、每轮 90 天分批）
        last_health = meta.get("last_health_date")
        start = (date.fromisoformat(last_health) + timedelta(days=1)) if last_health else \
            dates.today() - timedelta(days=HEALTH_MAX_BACKFILL_DAYS)
        end = min(dates.today(), start + timedelta(days=HEALTH_DAYS_PER_SYNC - 1))
        if start <= end:
            try:
                days = _fetch_health_chunks(adapter, start, end)
            except AdapterError as e:
                # 健康拉取失败不再中断整个同步（活动增量/课表重建已完成）：
                # 断点不动，下轮重试同一批
                days = []
                stats["health_error"] = str(e)
                log.warning("健康数据本轮拉取失败（非致命，下轮重试）: %s", e)
            pulled = []
            for h in days:
                health_repo.upsert_daily_health(h.date.isoformat(), _health_to_fields(h, src))
                stats["health_days"] += 1
                pulled.append(h.date)
            if pulled:
                # 断点只推进到「自 start 起连续成功」的最后一天。适配器会跳过
                # 单日失败并承诺下轮重拉，此前按 max(pulled) 推进，断点越过
                # 失败日后那一天就永久不再拉取（健康数据留永久空洞）。
                got = set(pulled)
                cursor = None
                d = start
                while d <= end and d in got:
                    cursor = d
                    d += timedelta(days=1)
                if cursor is not None:
                    meta["last_health_date"] = cursor.isoformat()
                blocker = d if d <= end else None
                if blocker is None:
                    meta["health_retry_date"] = None
                    meta["health_retry_count"] = 0
                else:
                    same = meta.get("health_retry_date") == blocker.isoformat()
                    tries = int(meta.get("health_retry_count") or 0) + 1 if same else 1
                    if tries >= HEALTH_RETRY_LIMIT:
                        # 同一天连续多轮失败：跳过，避免整段回溯永久卡死
                        log.warning("健康日 %s 连续 %d 轮失败，断点跳过该日",
                                    blocker, tries)
                        meta["last_health_date"] = blocker.isoformat()
                        meta["health_retry_date"] = None
                        meta["health_retry_count"] = 0
                    else:
                        meta["health_retry_date"] = blocker.isoformat()
                        meta["health_retry_count"] = tries
                if meta.get("last_health_date") and end < dates.today():
                    stats["health_backfill"] = \
                        f"回溯中：已到 {meta['last_health_date']}，再点同步继续分批回拉"

        # 3.5) 最大心率数据推断：采样峰值前 5 均值远比年龄公式准。
        #      仅真实模式；档案缺失时直接填，已有值与推断差 >8 bpm 才覆盖
        #      （2-3 bpm 的差异视为手表测量波动，不动用户手动设置的值）
        if not settings_service.is_mock_mode():
            peaks = activity_repo.list_sample_peak_hr(source=src, limit=5000)
            inf = infer_max_hr(peaks) if peaks else None
            if inf:
                prof = profile_repo.get_profile() or {}
                cur = prof.get("max_hr")
                if not cur or abs(cur - inf["value"]) > 8:
                    profile_repo.upsert_profile({"max_hr": inf["value"]})
                    stats["max_hr_inferred"] = \
                        f"最大心率按 {inf['n']} 次活动推断 {cur or '—'} → {inf['value']}"

        # 4) 真实同步成功后：清掉 mock/demo 演示活动，并按最新水平同步课表配速
        if not settings_service.is_mock_mode():
            removed = activity_repo.delete_demo_activities()
            if removed:
                stats["mock_purged"] = removed
            try:
                from ..services import plan_service
                refreshed = plan_service.refresh_active_plan()
                if refreshed:
                    # 键名沿用 plan_rebuilt（界面按它报「课表已更新」）；动作已
                    # 改为原地同步配速，不再整表重建
                    stats["plan_rebuilt"] = True
                    stats["plan_vdot"] = refreshed["target_vdot"]
                    stats["plan_vdot_source"] = "ability"
            except Exception as e:
                log.warning("课表配速同步失败（非致命）: %s", e)

        # 4.2) 课表自适应（决赛新增）：按最近健康 + 负荷 + 实际训练识别结果，
        #      自动生成未来几天的课表调整建议（本地规则，零成本）——全部为
        #      pending，必须在教练页人工点「批准」才生效，不自动改课表。
        if not settings_service.is_mock_mode():
            try:
                from ..services import adapt_service
                ad = adapt_service.propose(today=dates.today())
                if ad and ad.get("adjustments") is not None:
                    stats["auto_adapt"] = ad.get("summary") or (
                        f"课表自适应建议 {ad.get('adjustments', 0)} 项（待批准）")
            except Exception as e:
                log.warning("课表自适应建议生成失败（非致命）: %s", e)

        # 4.5) 同步后 → AI 教练自动分析（新训练点评 + 未来几天建议，消息
        #      kind=sync_analysis）。自 4.6 起在后台 daemon 线程执行：分析要
        #      调 LLM（慢/429/超时可达分钟级），不能让它拖住同步按钮。
        #      coach_service 按 last_analysis_act_ts 兜底去重（上轮失败/跳过的
        #      活动本轮补上）；失败有冷却（AUTO_ANALYZE_COOLDOWN_S）防连点
        #      同步反复打 LLM；成功游标才推进、不重复计费。
        if not settings_service.is_mock_mode():
            note = _maybe_auto_analyze_async()
            if note:
                stats["auto_analysis"] = note

        meta["cursor_ts"] = int(datetime.now(timezone.utc).timestamp())
        # 增量无变化的同步不要用全零统计覆盖上次结果：设置页「本次结果」
        # 保持最近一次有真实内容的摘要。复用前剔除过程性键——否则「上次
        # 重建过计划/分析过」会作为本轮结果反复显示（plan_rebuilt 每轮为
        # True 的假象即由此而来：本轮其实没重建）。
        if not (stats.get("activities") or stats.get("health_days")
                or stats.get("health_error") or stats.get("plan_rebuilt")
                or stats.get("mock_purged") or stats.get("auto_analysis")
                or stats.get("health_backfill") or stats.get("details_backfilled")
                or stats.get("structures_refreshed")
                or stats.get("max_hr_inferred")
                or stats.get("auto_adapt")):
            if meta.get("last_stats"):
                stats = {k: v for k, v in meta["last_stats"].items()
                         if not (k.startswith("plan_") or k.startswith("auto_analysis")
                                 or k.startswith("max_hr_")
                                 or k in ("health_purged", "mock_purged"))}
        meta["last_stats"] = stats
        # 只提交本函数负责的三个键：分析线程同时写的 last_analysis_act_ts /
        # analysis_fail_ts 不能被这份启动时的旧快照覆盖
        sync_repo.merge_sync_meta(SOURCE, {
            "cursor_ts": meta["cursor_ts"],
            "last_stats": stats,
            **{k: meta[k] for k in
               ("last_health_date", "health_retry_date", "health_retry_count",
                "structure_version")
               if k in meta},
        })
        log.info("Garmin 同步完成: %s", stats)
        return stats
    except Exception as e:
        err = str(e)
        sync_repo.record_sync_error(SOURCE, err)
        if isinstance(e, AdapterError):
            raise
        raise AdapterError(err) from e


def _save_activity_detail(detail: RawActivity, structure: list[dict],
                          source: str = SOURCE) -> int:
    """详情入库：采样曲线 + 训练内容结构。返回活动 id。"""
    from ..domain.workout_analysis import analyze_structure
    row = _activity_to_row(detail, source)
    # 保留已存活动的主体字段（start_ts 以已存为准）。
    # UNIQUE(source, external_id) 索引直达，替代此前全表线性扫描（N 活动 O(N²)）
    existing = activity_repo.get_by_external(source, detail.external_id)
    if existing:
        row["start_ts"] = existing["start_ts"]
        row["tz_offset_min"] = existing["tz_offset_min"]
        # 详情缺项时保留已存值：Garmin 单活动响应字段残缺（曾把全库
        # distance/duration/心率覆盖成 None），好数据不能被 None 冲掉
        for k, v in row.items():
            if v is None and existing.get(k) is not None:
                row[k] = existing[k]
    # Garmin 列表概要常缺 averageHR：详情采样补算平均心率/配速，
    # 否则课程识别（心率区归类）对这类活动只能返回「匀速跑」
    if detail.samples:
        hrs = [s.get("hr") for s in detail.samples if s.get("hr")]
        if row.get("avg_hr") is None and hrs:
            row["avg_hr"] = round(sum(hrs) / len(hrs), 1)
        spds = [s.get("speed_mps") for s in detail.samples if s.get("speed_mps")]
        if row.get("avg_pace_s_km") is None and spds:
            row["avg_pace_s_km"] = round(1000 / (sum(spds) / len(spds)), 1)
    if structure is None:
        structure = analyze_structure(detail.laps, detail.duration_s, detail.distance_m,
                                      samples=detail.samples)
    row["structure_json"] = json.dumps(structure, ensure_ascii=False) if structure else None
    # 详情无采样时不要清掉已有采样标记（采样行仍在库里，标记要保持一致）
    row["has_samples"] = 1 if detail.samples else int(existing.get("has_samples") or 0) if existing else 0
    aid, _ = activity_repo.upsert_activity(row)
    if detail.samples:
        activity_repo.save_samples(aid, [
            (s.get("t_offset_s"), s.get("hr"), s.get("speed_mps"), s.get("cadence"), s.get("altitude_m"))
            for s in detail.samples
        ])
    return aid


def _refresh_structures(cutoff_ts: int, source: str = SOURCE) -> int:
    """用库内采样重算分段结构（分段规则升级后的一次性回填，不联网）。"""
    from ..domain.workout_analysis import analyze_structure
    refreshed = 0
    for a in activity_repo.list_structure_refresh_rows(cutoff_ts, source):
        laps = json.loads(a["laps_json"]) if a["laps_json"] else []
        samples = activity_repo.get_samples(a["id"])
        structure = analyze_structure(laps, a["duration_s"], a["distance_m"], samples=samples)
        activity_repo.update_structure(
            a["id"], json.dumps(structure, ensure_ascii=False) if structure else None)
        refreshed += 1
    return refreshed


def _backfill_activity_details(missing: list[dict], source: str = SOURCE) -> int:
    """缺详情活动回填（DETAIL_BACKFILL_WINDOW_DAYS 窗口内），并行加速。

    - 速度：串行 2 请求/活动改为小线程池（3 worker，各自独立登录实例——
      garmin client 非线程安全不能跨线程共享；Cloudflare 防护下并发不宜过大）。
      首同步数百活动时墙钟约省 75%。
    - 准确：单条失败不影响整体（下轮重试）；成功即打 detail_attempted 标记，
      真实无采样的活动不再每轮被重复拉取（断掉永久重拉环）。
    """
    from ..domain.workout_analysis import analyze_structure
    if not missing:
        return 0
    cutoff = int((datetime.now(timezone.utc)
                  - timedelta(days=DETAIL_BACKFILL_WINDOW_DAYS)).timestamp())

    # 每个线程独立持有一个已登录适配器（threading.local 缓存，线程池复用）
    _local = threading.local()

    def _adapter() -> GarminAdapter:
        a = getattr(_local, "adapter", None)
        if a is None:
            a = get_adapter()
            a.login()
            _local.adapter = a
        return a

    def _fill_one(m: dict) -> int:
        if m["start_ts"] < cutoff:
            return 0
        external_id = m["external_id"]
        try:
            detail = _adapter().fetch_activity_detail(external_id)
            structure = analyze_structure(detail.laps, detail.duration_s, detail.distance_m,
                                          samples=detail.samples)
            aid = _save_activity_detail(detail, structure, source)
            activity_repo.mark_detail_attempted(aid)
            return 1
        except Exception as e:
            log.warning("活动 %s 详情回填失败（非致命，下轮重试）: %s", external_id, e)
            return 0

    filled = 0
    workers = min(3, len(missing))
    if workers <= 1:
        for m in missing:
            filled += _fill_one(m)
        return filled
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for n in ex.map(_fill_one, missing):
            filled += n
    return filled


def _auto_link_plan_activities(today: date) -> int:
    """把过期课表与实际跑步按「智能识别」配对，补 completed_activity_id。

    读取侧的 auto_done 只影响显示，库里始终是空的（真实库 5631 节课只有 4 条
    关联）——执行率、周报、AI 复盘都拿不到「哪节课被哪次跑完成」。这里只补
    空值、只处理已过去的日期，不覆盖手动标记，也不改 status。

    配对依据不再只是「同日跑够一半距离」，而是先识别实际训练类型（间歇/阈值/
    轻松/长距离…），只在类型相容 + 距离达标时建立关联（session_match）。
    """
    from ..db.repos import plan_repo, profile_repo
    from ..domain import load_metrics, session_match
    plan = plan_repo.get_active_plan()
    if not plan:
        return 0
    end = (today - timedelta(days=1)).isoformat()
    if end < plan["start_date"]:
        return 0
    all_rows = plan_repo.get_workouts(plan["id"], plan["start_date"], end)
    todo = [w for w in all_rows
            if not w.get("completed_activity_id") and w.get("status") != "skipped"
            and (w.get("distance_km") or 0) > 0]
    if not todo:
        return 0
    acts = [a for a in activity_repo.list_activities(plan["start_date"], end, limit=1500)
            if a.get("distance_m") and load_metrics.is_running(a.get("sport"))]
    profile = profile_repo.get_profile() or {}
    matched = session_match.match_period(all_rows, acts, profile)["matches"]
    linked = 0
    for w in todo:
        m = matched.get(w["id"])
        if not m:
            continue
        aid = m["activity"].get("id")
        if aid and plan_repo.link_completed_activity(w["id"], aid):
            linked += 1
    return linked


def refresh_recent(hours: int = 48) -> dict:
    """AI 教练的「借助数据源端口读最新数据」（轻量实时读取，不跑全量同步）。

    通过当前配置的数据源适配器（佳明官方 Personal API / 佳明账号 / 高驰 MCP）
    拉取最近 N 小时的活动概要 + 最近 2 天健康数据并入库，然后让教练上下文
    用上这些最新数据。不推进全量同步游标、不触发计划重建与自动分析，失败
    抛异常由调用方降级。
    """
    if settings_service.is_mock_mode():
        return {"source": "mock", "source_label": "Mock 模式", "activities": 0,
                "activities_new": 0, "health_days": 0}
    adapter = get_adapter()
    adapter.login()
    src = _activity_source(adapter)
    since = datetime.now(timezone.utc) - timedelta(hours=max(1, int(hours or 48)))
    total = new_count = 0
    for a in adapter.fetch_activities(since, limit=100):
        if (a.duration_s or 0) < MIN_VALID_DURATION_S or (a.distance_m or 0) <= 0:
            continue
        total += 1
        _, is_new = activity_repo.upsert_activity(_activity_to_row(a, src))
        if is_new:
            new_count += 1
    health_days = 0
    health_error = None
    try:
        today = dates.today()
        for h in adapter.fetch_daily_health(today - timedelta(days=1), today):
            health_repo.upsert_daily_health(h.date.isoformat(), _health_to_fields(h, src))
            health_days += 1
    except Exception as e:  # 健康接口失败不影响活动数据的实时读取
        health_error = str(e)
        log.warning("教练实时读取健康数据失败（非致命）: %s", e)
    label = settings_service.DATA_SOURCE_LABELS.get(
        settings_service.get_data_source(), settings_service.get_data_source())
    return {"source": getattr(adapter, "name", "garmin"), "source_label": label,
            "activities": total, "activities_new": new_count,
            "health_days": health_days, **({"health_error": health_error} if health_error else {})}


def _fetch_health_chunks(adapter: GarminAdapter, start: date, end: date) -> list[RawDailyHealth]:
    """健康逐日拉取：mock 串行（演示实例已登录）；真实模式切 3 段并行。

    每段独立登录实例（client 非线程安全）。段内单日失败由适配器跳过
    （断点按成功日推进）；整段失败仅日志——该段断点不推进，下轮重拉该段，
    不拖累其余成功段。
    """
    total_days = (end - start).days + 1
    if isinstance(adapter, MockAdapter) or total_days <= 1:
        return adapter.fetch_daily_health(start, end)
    spans = []
    seg_days = max(1, (total_days + 2) // 3)
    s = start
    while s <= end:
        e = min(end, s + timedelta(days=seg_days - 1))
        spans.append((s, e))
        s = e + timedelta(days=1)

    def _seg(s0: date, s1: date) -> list:
        a = get_adapter()
        a.login()
        return a.fetch_daily_health(s0, s1)

    days: list = []
    with ThreadPoolExecutor(max_workers=len(spans)) as ex:
        futures = [ex.submit(_seg, s0, s1) for s0, s1 in spans]
        for f in futures:
            try:
                days.extend(f.result())
            except AdapterError as e:
                log.warning("健康分片拉取失败（该分段下轮重试）: %s", e)
    return days


def fetch_activity_detail(external_id: str) -> int:
    """按需拉取单条活动详情（含采样曲线），更新 DB。返回活动 id。"""
    adapter = get_adapter()
    adapter.login()
    detail = adapter.fetch_activity_detail(external_id)
    aid = _save_activity_detail(detail, None)
    # 无论详情有无采样都标记：无采样活动不被后续同步永久重拉
    activity_repo.mark_detail_attempted(aid)
    return aid
