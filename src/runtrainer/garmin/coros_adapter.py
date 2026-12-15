"""高驰 COROS 数据源适配器：通过官方 COROS MCP 读取运动/健康数据。

实现与佳明适配器相同的 GarminAdapter 接口（同步编排层不关心品牌）：
- 档案：queryUserInfo（+ queryFitnessAssessmentOverview 的 VO2max）
- 活动列表：querySportRecords（按 30 天窗口分段拉取，再本地筛跑步）
- 活动详情：getActivityDetail + queryActivityLapData + FIT 下载链接（采样）
- 每日健康：querySleepOverview / querySleepHrv / queryDailyHealthData /
  queryRestingHeartRate / queryStressLevel

注意：COROS MCP 的工具返回结构由服务端定义且会演进，本模块全部防御式解析
（字段缺失 → None；多种常见别名都兜住），拿不到的数据保持空，不编造。
"""
from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta, timezone

import requests

from ..utils import dates
from .adapter import AdapterError, GarminAdapter, RawActivity, RawDailyHealth
from .coros_mcp import (TOKEN_REFRESH_WINDOW_S, CorosApiError, CorosAuthError,
                        CorosMcpClient, refresh_access_token)

log = logging.getLogger(__name__)

RUNNING_CODES = {100, 101, 102, 103, 104}  # 高驰运动类型码：户外跑/室内跑/越野跑/田径场跑 等
RUNNING_WORDS = ("跑", "run", "jog", "treadmill", "trail", "track")
ACTIVITY_WINDOW_DAYS = 30   # querySportRecords 单次查询窗口（保守分段，避免大结果失败）
REQUEST_TIMEOUT_S = 30
DAILY_ROW_KEYS = ("dataList", "records", "recordList", "list", "items", "data",
                  "sportRecords", "activities", "dailyList", "days", "rows")


# ---- 通用解析小工具 ----
def _ci(row, *keys):
    """不区分大小写取第一个非空字段。"""
    if not isinstance(row, dict):
        return None
    for k in keys:
        v = row.get(k)
        if v is not None:
            return v
    lower = {str(k).lower(): v for k, v in row.items()}
    for k in keys:
        v = lower.get(str(k).lower())
        if v is not None:
            return v
    return None


def _num(v):
    try:
        return float(v) if v is not None and not isinstance(v, bool) else None
    except (TypeError, ValueError):
        return None


def _to_ts(v) -> int | None:
    """时间戳/时间字符串 → epoch 秒。"""
    if v is None:
        return None
    n = _num(v)
    if n is not None:
        if n > 1e11:  # 毫秒
            return int(n / 1000.0)
        if n > 1e8:
            return int(n)
        else:  # 8 位数字可能是 YYYYMMDD
            if 19000101 <= n <= 21001231:
                try:
                    d = datetime.strptime(str(int(n)), "%Y%m%d")
                    return int(d.replace(tzinfo=dates.local_tz()).timestamp())
                except ValueError:
                    return None
            return None
    text = str(v).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d"):
        try:
            dt = datetime.fromisoformat(text) if fmt is None else datetime.strptime(text, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=dates.local_tz())
            return int(dt.timestamp())
        except ValueError:
            continue
    return None


def _to_day(v) -> str | None:
    """时间戳/日期字符串 → ISO 日期（YYYY-MM-DD）。"""
    ts = _to_ts(v)
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=dates.local_tz()).date().isoformat()


def _list_of_dicts(obj) -> list | None:
    if isinstance(obj, list) and (not obj or isinstance(obj[0], dict)):
        return obj
    return None


def _rows(payload) -> list[dict]:
    """从任意层级响应中找行列表：优先已知容器键，其次取最长的 dict 列表。"""
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if not isinstance(payload, dict):
        return []
    for k in DAILY_ROW_KEYS:
        rows = _list_of_dicts(payload.get(k))
        if rows:
            return rows
        if isinstance(payload.get(k), dict):
            nested = _rows(payload[k])
            if nested:
                return nested
    found: list[list] = []

    def walk(o, depth=0):
        if depth > 4:
            return
        if isinstance(o, list):
            if o and all(isinstance(x, dict) for x in o[:5]):
                found.append(o)
            for x in o[:20]:
                walk(x, depth + 1)
        elif isinstance(o, dict):
            for v in list(o.values())[:40]:
                walk(v, depth + 1)

    walk(payload)
    return max(found, key=len) if found else []


def _dicts(payload, depth=3) -> list[dict]:
    """收集 payload 里前几层的 dict（用于从包装结构里取值）。"""
    out: list[dict] = []
    if isinstance(payload, dict):
        out.append(payload)
        if depth > 0:
            for k in ("data", "userInfo", "user", "profile", "info", "summary",
                      "assessment", "overview", "result", "body", "_text"):
                v = payload.get(k)
                if isinstance(v, dict):
                    out.extend(_dicts(v, depth - 1))
    return out


def _pick(payload, *keys):
    for d in _dicts(payload):
        v = _ci(d, *keys)
        if v is not None:
            return v
    return None


def _duration_s(row, keys) -> float | None:
    """按时长字段名里的单位换算秒：hour→×3600，min→×60，其余按秒。"""
    lower = {str(k).lower(): v for k, v in row.items()} if isinstance(row, dict) else {}
    for k in keys:
        v = _num(_ci(row, k))
        if v is None:
            continue
        kl = str(k).lower()
        if "hour" in kl or kl.endswith("_h"):
            return v * 3600
        if "min" in kl:
            return v * 60
        return v
    return None


def _distance_m(row, keys) -> float | None:
    for k in keys:
        v = _num(_ci(row, k))
        if v is None:
            continue
        if "km" in str(k).lower():
            return v * 1000
        return v
    return None


def _sleep_stage_s(row, base: str) -> float | None:
    """睡眠分期时长：显式单位键优先；裸字段按「≤24 视为小时、否则秒」保守处理。"""
    for k in (f"{base}Seconds", f"{base}Secs", f"{base}_seconds"):
        v = _num(_ci(row, k))
        if v is not None:
            return v
    for k in (f"{base}Minutes", f"{base}Mins"):
        v = _num(_ci(row, k))
        if v is not None:
            return v * 60
    for k in (f"{base}Hours",):
        v = _num(_ci(row, k))
        if v is not None:
            return v * 3600
    v = _num(_ci(row, base))
    if v is None:
        return None
    return v * 3600 if v <= 24 else v


def _sport_info(raw) -> tuple[int | None, str]:
    """运动类型 → (数字码或 None, 文本标签)。兼容 int / str / dict。"""
    if isinstance(raw, dict):
        code = _num(_ci(raw, "code", "sportType", "type", "value", "id"))
        label = str(_ci(raw, "name", "label", "title", "typeName", "sportName") or "")
        return (int(code) if code is not None else None), label
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return int(raw), ""
    text = str(raw or "").strip()
    if text.isdigit():
        return int(text), ""
    n = _num(text)
    if n is not None and n == int(n):
        return int(n), ""
    return None, text


def _is_running(code: int | None, label: str, row: dict) -> bool:
    if code is not None and code in RUNNING_CODES:
        return True
    text = label.lower()
    if any(w in text for w in RUNNING_WORDS):
        return True
    for k in ("sportType", "sportTypeCode", "sportName", "sport", "activityType"):
        v = _ci(row, k)
        if v is not None:
            c, l = _sport_info(v)
            if c in RUNNING_CODES or any(w in l.lower() for w in RUNNING_WORDS):
                return True
    return False


def _sport_arg(sport):
    if sport is None:
        return None
    s = str(sport)
    return int(s) if s.isdigit() else s


def _extract_fit_url(payload) -> str | None:
    """从 FIT 下载链接工具响应中找第一个 URL。"""
    for r in _rows(payload):
        for k in ("downloadUrl", "download_url", "fileUrl", "file_url", "fitUrl",
                  "fit_url", "url", "link", "href"):
            v = _ci(r, k)
            if isinstance(v, str) and v.startswith("http"):
                return v
    for d in _dicts(payload):
        for k in ("downloadUrl", "download_url", "fileUrl", "file_url", "fitUrl", "url"):
            v = _ci(d, k)
            if isinstance(v, str) and v.startswith("http"):
                return v
    return None


class CorosAdapter(GarminAdapter):
    name = "coros"

    def __init__(self, tokens: dict, on_tokens=None, session: requests.Session | None = None,
                 mcp_url: str | None = None):
        self._tokens = dict(tokens or {})
        self._on_tokens = on_tokens
        self._session = session or requests.Session()
        self._mcp_url = mcp_url
        self._client: CorosMcpClient | None = None

    # ---- 登录/令牌 ----
    def login(self, username: str | None = None, password: str | None = None) -> None:
        self._ensure_token(force=False)
        try:
            if self._client is None:
                self._client = CorosMcpClient(self._tokens["access_token"],
                                              session=self._session,
                                              **({"mcp_url": self._mcp_url} if self._mcp_url else {}))
            self._client.initialize()
        except CorosAuthError as e:
            raise AdapterError(f"高驰 MCP 登录失败：{e}") from e
        except CorosApiError as e:
            raise AdapterError(f"高驰 MCP 初始化失败：{e}") from e

    def _ensure_token(self, force: bool = False) -> None:
        tok = self._tokens.get("access_token")
        exp = _num(self._tokens.get("expires_at")) or 0.0
        if not force and tok and (exp == 0.0 or exp - time.time() > TOKEN_REFRESH_WINDOW_S):
            return
        rt = self._tokens.get("refresh_token")
        cid = self._tokens.get("client_id")
        if not rt or not cid:
            raise AdapterError("高驰授权已过期，请在设置页重新连接高驰账号")
        try:
            new = refresh_access_token(self._session, cid, rt)
        except CorosAuthError as e:
            raise AdapterError(f"高驰授权刷新失败，请在设置页重新连接高驰账号：{e}") from e
        updated = {**self._tokens, **{k: v for k, v in new.items() if v not in (None, "")}}
        if not updated.get("expires_at"):
            updated["expires_at"] = time.time() + 3600
        self._tokens = updated
        if self._on_tokens:
            try:
                self._on_tokens(updated)
            except Exception as e:  # 持久化失败不阻断本轮同步
                log.warning("保存高驰令牌失败: %s", e)
        if self._client is not None:
            self._client.set_access_token(updated["access_token"])

    def _call(self, name: str, arguments: dict | None = None):
        """调用一个 COROS MCP 工具；令牌失效时自动刷新并重试一次。"""
        self._ensure_token(force=False)
        if self._client is None:
            self._client = CorosMcpClient(self._tokens["access_token"], session=self._session,
                                          **({"mcp_url": self._mcp_url} if self._mcp_url else {}))
        try:
            return self._client.call_tool(name, arguments or {})
        except CorosAuthError:
            log.info("高驰 MCP 令牌被拒，刷新令牌后重试 %s", name)
            self._ensure_token(force=True)
            self._client.set_access_token(self._tokens["access_token"])
            try:
                return self._client.call_tool(name, arguments or {})
            except (CorosAuthError, CorosApiError) as e:
                raise AdapterError(f"高驰 {name} 调用失败：{e}") from e
        except CorosApiError as e:
            raise AdapterError(f"高驰 {name} 调用失败：{e}") from e

    # ---- 档案 ----
    def fetch_profile(self) -> dict:
        try:
            info = self._call("queryUserInfo", {})
        except AdapterError as e:
            raise AdapterError(f"获取高驰档案失败：{e}") from e
        gender = str(_pick(info, "gender", "sex") or "").strip().upper()
        sex = None
        if gender in ("MALE", "M", "男", "1"):
            sex = "male"
        elif gender in ("FEMALE", "F", "女", "2"):
            sex = "female"
        birth = _pick(info, "birthday", "birthDate", "birth_day", "birthYear")
        year = None
        if birth is not None:
            text = str(birth)
            if len(text) >= 4 and text[:4].isdigit():
                year = int(text[:4])
            else:
                n = _num(birth)
                if n and 1900 <= int(n) <= 2030:
                    year = int(n)
        height = _num(_pick(info, "height", "heightCm", "height_cm", "stature"))
        if height and height < 3:  # 米 → 厘米
            height *= 100
        weight = _num(_pick(info, "weight", "weightKg", "weight_kg"))
        if weight and weight > 300:  # 克 → 千克
            weight /= 1000.0
        vo2 = None
        try:
            fit = self._call("queryFitnessAssessmentOverview", {})
            vo2 = _num(_pick(fit, "vo2max", "vo2Max", "maxOxygenUptake", "vo2MaxRunning"))
        except AdapterError as e:
            log.debug("高驰体能评估拉取失败（非致命）: %s", e)
        return {
            "nickname": _pick(info, "nickname", "nickName", "name", "userName", "displayName"),
            "sex": sex,
            "birth_year": year,
            "height_cm": round(height, 1) if height and height <= 260 else None,
            "weight_kg": round(weight, 1) if weight and 20 <= weight <= 300 else None,
            "vo2max": vo2,
            "max_hr": None,
            "rest_hr": None,
        }

    # ---- 活动 ----
    def fetch_activities(self, since: datetime, limit: int = 100) -> list[RawActivity]:
        """按 30 天窗口调用 querySportRecords，本地筛跑步并按 external_id 去重。"""
        today = dates.today()
        start_day = since.date() if since.tzinfo else since.date()
        if start_day > today:
            return []
        if start_day < today - timedelta(days=365):
            start_day = today - timedelta(days=365)  # 高驰历史窗口保守限制在一年内
        since_ts = int(since.timestamp())
        out: dict[str, RawActivity] = {}
        win_start = start_day
        while win_start <= today:
            win_end = min(today, win_start + timedelta(days=ACTIVITY_WINDOW_DAYS - 1))
            payload = self._call("querySportRecords", {
                "startDate": win_start.isoformat(), "endDate": win_end.isoformat(),
                "limit": max(int(limit or 0), 100),
            })
            for row in _rows(payload):
                act = self._row_to_activity(row)
                if act is None or act.start_ts < since_ts:
                    continue
                out[act.external_id] = act
            win_start = win_end + timedelta(days=1)
        return list(out.values())

    def _row_to_activity(self, row: dict) -> RawActivity | None:
        if not isinstance(row, dict):
            return None
        sport_raw = _ci(row, "sportType", "sportTypeCode", "sport_type", "sport", "sportName",
                        "activityType")
        code, label = _sport_info(sport_raw)
        if not _is_running(code, label, row):
            return None
        label_id = _ci(row, "labelId", "label_id", "activityId", "activity_id", "id",
                       "recordId", "workoutId")
        if label_id is None:
            return None
        start_ts = _to_ts(_ci(row, "startTime", "startTimestamp", "start_time", "startDate",
                              "beginTime", "timestamp", "date"))
        if start_ts is None:
            return None
        dur = _duration_s(row, ("duration", "durationSeconds", "duration_s", "totalTime",
                                "totalDuration", "durationSec", "time"))
        dist = _distance_m(row, ("distance", "distanceMeters", "distance_m", "totalDistance",
                                 "distanceKm", "distance_km"))
        pace = _num(_ci(row, "avgPace", "avgPaceSeconds", "avgPaceSec", "pace"))
        if pace is None and dur and dist:
            pace = dur / (dist / 1000.0)
        sport_key = code if code is not None else (label or "run")
        off = dates.local_tz().utcoffset(datetime.fromtimestamp(start_ts, tz=timezone.utc))
        return RawActivity(
            external_id=f"{label_id}@{sport_key}",
            name=str(_ci(row, "name", "activityName", "title", "workoutName") or "高驰跑步活动"),
            sport="running",
            start_ts=start_ts,
            tz_offset_min=int(off.total_seconds() // 60) if off else 0,
            duration_s=dur,
            distance_m=dist,
            avg_pace_s_km=round(pace, 1) if pace else None,
            avg_hr=_num(_ci(row, "avgHr", "avgHR", "avgHeartRate", "averageHeartRate", "avg_hr",
                            "heartRate")),
            max_hr=_num(_ci(row, "maxHr", "maxHR", "maxHeartRate", "max_hr")),
            avg_cadence=_num(_ci(row, "avgCadence", "averageCadence", "avg_cadence")),
            max_cadence=_num(_ci(row, "maxCadence", "max_cadence")),
            stride_length_m=_num(_ci(row, "avgStrideLength", "strideLength", "avgStride")),
            aerobic_te=_num(_ci(row, "aerobicTrainingEffect", "aerobicTE", "trainingEffect")),
            anaerobic_te=_num(_ci(row, "anaerobicTrainingEffect", "anaerobicTE")),
            exercise_load=_num(_ci(row, "trainingLoad", "exerciseLoad", "trainingLoadScore")),
            elevation_gain_m=_num(_ci(row, "elevationGain", "totalAscent", "ascent")),
            elevation_loss_m=_num(_ci(row, "elevationLoss", "totalDescent", "descent")),
            calories=int(_num(_ci(row, "calories", "totalCalories", "calorie")) or 0) or None,
            laps=[],
        )

    def fetch_activity_detail(self, external_id: str) -> RawActivity:
        if "@" in str(external_id):
            label_id, sport = str(external_id).split("@", 1)
        else:
            label_id, sport = str(external_id), None
        args = {"labelId": label_id, **({"sportType": _sport_arg(sport)} if sport else {})}
        detail = lap_payload = None
        errors: list[str] = []
        try:
            detail = self._call("getActivityDetail", args)
        except AdapterError as e:
            errors.append(str(e))
        try:
            lap_payload = self._call("queryActivityLapData", args)
        except AdapterError as e:
            errors.append(str(e))
        fit = self._download_fit(label_id, sport)
        if detail is None and lap_payload is None and fit is None:
            raise AdapterError(f"获取高驰活动详情失败：{external_id}（{'; '.join(errors)}）")
        dur = _num(_pick(detail, "duration", "durationSeconds", "totalTime", "totalDuration")) \
            if detail else None
        dist = _num(_pick(detail, "distance", "distanceMeters", "totalDistance")) if detail else None
        avg_hr = _num(_pick(detail, "avgHr", "avgHR", "avgHeartRate", "averageHeartRate")) \
            if detail else None
        if dur is None and fit:
            dur = fit.duration_s
        if dist is None and fit:
            dist = fit.distance_m
        if avg_hr is None and fit:
            avg_hr = fit.avg_hr
        laps = self._parse_laps(lap_payload if lap_payload is not None else detail)
        if not laps and fit:
            laps = [{"distance_m": l.get("distance_m"), "elapsed_s": l.get("elapsed_s"),
                     "avg_hr": l.get("avg_hr"),
                     "pace_s_km": round(l["elapsed_s"] / (l["distance_m"] / 1000.0), 1)
                     if l.get("distance_m") and l.get("elapsed_s") else None,
                     "split_type": l.get("split_type")} for l in fit.laps]
        name = _pick(detail, "name", "activityName", "title", "workoutName") if detail else None
        start_ts = _to_ts(_pick(detail, "startTime", "startTimestamp", "start_time")) if detail else None
        if start_ts is None and fit:
            start_ts = fit.start_ts
        return RawActivity(
            external_id=external_id,
            name=str(name or (fit.name if fit else None) or "高驰跑步活动"),
            sport="running",
            start_ts=start_ts or int(dates.date_to_ts(date.today())),
            tz_offset_min=fit.tz_offset_min if fit else 480,
            duration_s=dur,
            distance_m=dist,
            avg_pace_s_km=(dur / (dist / 1000.0)) if dur and dist else None,
            avg_hr=avg_hr,
            max_hr=_num(_pick(detail, "maxHr", "maxHR", "maxHeartRate")) if detail else (
                fit.max_hr if fit else None),
            avg_cadence=_num(_pick(detail, "avgCadence", "averageCadence")) if detail else (
                fit.avg_cadence if fit else None),
            max_cadence=_num(_pick(detail, "maxCadence")) if detail else (
                fit.max_cadence if fit else None),
            stride_length_m=_num(_pick(detail, "avgStrideLength", "strideLength")) if detail else None,
            aerobic_te=_num(_pick(detail, "aerobicTrainingEffect", "aerobicTE")) if detail else None,
            anaerobic_te=_num(_pick(detail, "anaerobicTrainingEffect", "anaerobicTE")) if detail else None,
            exercise_load=_num(_pick(detail, "trainingLoad", "exerciseLoad")) if detail else None,
            elevation_gain_m=_num(_pick(detail, "elevationGain", "totalAscent")) if detail else (
                fit.elevation_gain_m if fit else None),
            calories=int(_num(_pick(detail, "calories", "totalCalories")) or 0) or (
                fit.calories if fit else None),
            laps=laps,
            samples=fit.samples if fit else [],
        )

    @staticmethod
    def _parse_laps(payload) -> list[dict]:
        laps = []
        for row in _rows(payload):
            dist = _distance_m(row, ("distance", "distanceMeters", "distance_m", "totalDistance",
                                     "distanceKm", "distance_km"))
            dur = _duration_s(row, ("duration", "durationSeconds", "elapsedTime", "elapsed_s",
                                    "time", "totalTime"))
            if not dist and not dur:
                continue
            pace = _num(_ci(row, "avgPace", "pace", "pace_s_km"))
            if pace is None and dist and dur:
                pace = dur / (dist / 1000.0)
            laps.append({
                "distance_m": dist, "elapsed_s": dur,
                "avg_hr": _num(_ci(row, "avgHr", "avgHR", "avgHeartRate", "averageHeartRate")),
                "pace_s_km": round(pace, 1) if pace else None,
                "split_type": _ci(row, "splitType", "intensityType", "type"),
            })
        return laps

    def _download_fit(self, label_id: str, sport) -> RawActivity | None:
        """按活动查 FIT 下载链接并解析（拿不到链接/下载失败返回 None）。"""
        from .fit_blob import parse_fit_blob
        args = {"labelId": label_id, **({"sportType": _sport_arg(sport)} if sport else {}),
                "limit": 1}
        try:
            payload = self._call("queryActivityFitFileDownloadUrls", args)
        except AdapterError as e:
            log.debug("高驰 FIT 下载链接获取失败: %s", e)
            return None
        url = _extract_fit_url(payload)
        if not url:
            return None
        try:
            resp = self._session.get(url, timeout=REQUEST_TIMEOUT_S,
                                     headers={"User-Agent": "RunTrainer/0.1"})
            if not resp.ok:
                return None
            blob = resp.content
        except requests.RequestException as e:
            log.debug("高驰 FIT 下载失败: %s", e)
            return None
        return parse_fit_blob(blob)

    # ---- 每日健康 ----
    def fetch_daily_health(self, start: date, end: date) -> list[RawDailyHealth]:
        today = dates.today()
        days_n = max(1, (today - start).days + 1)
        if start > end:
            return []
        a, b = start.isoformat(), end.isoformat()
        calls = [
            ("sleep", "querySleepOverview", {"startDate": a, "endDate": b}),
            ("hrv", "querySleepHrv", {"startDate": a, "endDate": b}),
            ("daily", "queryDailyHealthData", {"days": days_n}),
            ("rhr", "queryRestingHeartRate", {"days": days_n}),
            ("stress", "queryStressLevel", {"days": days_n}),
        ]
        data: dict[str, list[dict]] = {}
        errors: list[str] = []
        for key, tool, args in calls:
            try:
                payload = self._call(tool, args)
            except AdapterError as e:
                errors.append(str(e))
                continue
            data[key] = _rows(payload)
        if not data:
            raise AdapterError(f"高驰健康数据拉取失败（{a}~{b}）：{errors[0] if errors else '无响应'}")
        sleep_by = {d: r for r in data.get("sleep", []) if (d := self._row_day(r))}
        hrv_by = {d: r for r in data.get("hrv", []) if (d := self._row_day(r))}
        daily_by = {d: r for r in data.get("daily", []) if (d := self._row_day(r))}
        rhr_by = {d: r for r in data.get("rhr", []) if (d := self._row_day(r))}
        stress_by = {d: r for r in data.get("stress", []) if (d := self._row_day(r))}
        out: list[RawDailyHealth] = []
        d = start
        while d <= end:
            dk = d.isoformat()
            out.append(self._build_day_health(
                d, sleep_by.get(dk) or {}, hrv_by.get(dk) or {}, daily_by.get(dk) or {},
                rhr_by.get(dk) or {}, stress_by.get(dk) or {}, a, b))
            d += timedelta(days=1)
        return out

    @staticmethod
    def _row_day(row: dict) -> str | None:
        return _to_day(_ci(row, "calendarDate", "date", "day", "sleepDate", "dayDate",
                            "timestamp", "startTime", "recordDate"))

    @staticmethod
    def _build_day_health(d: date, sleep: dict, hrv: dict, daily: dict, rhr: dict,
                          stress: dict, a: str, b: str) -> RawDailyHealth:
        score = _ci(sleep, "sleepScore", "score", "overallScore", "sleepScores")
        if isinstance(score, dict):
            overall = _ci(score, "overall")
            score = overall.get("value") if isinstance(overall, dict) else _ci(score, "value")
        start_ts = _to_ts(_ci(sleep, "sleepStartTimestamp", "sleepStartTime", "startTime",
                              "startTimestamp"))
        end_ts = _to_ts(_ci(sleep, "sleepEndTimestamp", "sleepEndTime", "endTime", "endTimestamp"))
        hrv_val = _num(_ci(hrv, "avgHrv", "hrvAvg", "lastNightAvg", "avgHrvMs", "hrv", "value"))
        status = _ci(hrv, "assessment", "hrvStatus", "status", "level", "evaluation")
        if isinstance(status, dict):
            status = _ci(status, "level", "label", "status", "value")
        resting = _num(_ci(rhr, "restingHr", "restingHeartRate", "avgRestingHr", "rhr", "value"))
        if resting is None:
            resting = _num(_ci(daily, "restingHeartRate", "restingHr", "rhr"))
        steps_v = _num(_ci(daily, "steps", "stepCount", "totalSteps", "step"))
        return RawDailyHealth(
            date=d,
            sleep_start_ts=start_ts,
            sleep_end_ts=end_ts,
            sleep_duration_s=_sleep_stage_s(sleep, "totalSleep") if sleep else None,
            deep_s=_sleep_stage_s(sleep, "deepSleep") if sleep else None,
            light_s=_sleep_stage_s(sleep, "lightSleep") if sleep else None,
            rem_s=_sleep_stage_s(sleep, "remSleep") if sleep else None,
            awake_s=_sleep_stage_s(sleep, "awakeSleep") if sleep else None,
            sleep_score=_num(score),
            resting_hr=resting,
            avg_hr=_num(_ci(daily, "avgHr", "averageHeartRate", "avgHeartRate", "averageHr")),
            max_hr=_num(_ci(daily, "maxHr", "maxHeartRate", "maxHrValue")),
            hrv_avg_ms=hrv_val,
            hrv_status=str(status).lower() if status not in (None, "") else None,
            stress_avg=_num(_ci(stress, "avgStress", "stressAvg", "avgStressLevel", "stress",
                                "value")),
            body_battery_min=None,
            body_battery_max=None,
            steps=int(steps_v) if steps_v else None,
            raw={"source": "coros", "range": [a, b], "has_sleep": bool(sleep),
                 "has_hrv": bool(hrv), "has_daily": bool(daily)},
        )
