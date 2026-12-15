"""佳明官方 Personal API 适配器（2026-10-21 开放，个人自助 Key，只读）。

与旧的账号密码适配器（garminconnect 非官方库）相比：
- 不需要把 Garmin 账号密码交给应用；用户在 Garmin Connect 网页
  「设置 → Personal API」自助创建 Key（有效期 30/90/180/365 天），只读、可随时撤销；
- Key 用 ``Authorization: ApiKey <key>`` 换 24 小时有效的 Bearer Token（无 refresh token，
  过期重新换即可；本适配器在本地缓存 Token，剩余不足 1 小时自动换新）；
- 国际区 ``personal.connectapi.garmin.com`` / 中国区 ``personal.connectapi.garmin.cn``，
  两区 Key 不通用；
- 每次请求需 ``Authorization: Bearer <jwt>``。

端点映射（对齐官方 connect-personal-api-python 客户端）：
- 档案：GET /userprofile-service/userprofile/settings
- 活动列表：GET /activitylist-service/activities/search/activities?start=&limit=
- 活动详情：GET /activity-service/activity/{id}（概要/主观感受）+ GET /download-service/files/activity/{id}
  （原始 FIT 的 ZIP，解出采样与圈数据；官方 Personal API 没有逐点 JSON 端点）
- 健康：GET /usersummary-service/v2/dailysummaries（≤1 年）、
  GET /sleep-service/sleep/dailySleepSummariesByDate（≤31 天）、
  GET /hrv-service/hrv/daily/{start}/{end}

所有解析均为防御式（字段缺失 → None），失败统一抛 AdapterError 由上层降级处理。
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import time
from datetime import date, datetime, timedelta, timezone

import requests

from ..utils import dates
from .adapter import AdapterError, GarminAdapter, RawActivity, RawDailyHealth
from .garminconnect_adapter import _first, _norm_int, _num, _parse_laps

log = logging.getLogger(__name__)

BASE_URL_GLOBAL = "https://personal.connectapi.garmin.com"
BASE_URL_CN = "https://personal.connectapi.garmin.cn"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
TOKEN_REFRESH_WINDOW_S = 3600
REQUEST_TIMEOUT_S = 30
ACTIVITY_PAGE_SIZE = 30  # 官方文档提示单次结果过多会 500（约 50 条是分界）
SLEEP_RANGE_LIMIT_DAYS = 31
STRESS_RANGE_LIMIT_DAYS = 28
RUNNING_TYPE_KEYS = ("running", "treadmill_running", "track_running", "trail_running",
                     "indoor_running")
ZIP_ACCEPT = "application/zip, application/x-zip-compressed, application/octet-stream"


def _parse_local_dt(s) -> datetime | None:
    """'2026-10-21 11:31:20' / '2026-10-21T11:31:20.0'（设备本地时间，无时区）→ datetime。"""
    try:
        text = str(s).replace("T", " ")[:19]
        return datetime.strptime(text, "%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        return None


def _default_tokenstore(base_url: str, api_key: str) -> str:
    """每 (区域, Key) 一个令牌缓存文件：换 Key/换区不会误用旧令牌。"""
    from ..config import DATA_DIR
    fingerprint = hashlib.sha256(f"{base_url}\0{api_key}".encode("utf-8")).hexdigest()[:16]
    return str(DATA_DIR / "garmin_tokens" / f"personal_{fingerprint}.json")


def _jwt_exp(access_token: str) -> float | None:
    """读 JWT 的 exp 声明（不验签，只用于判断何时提前换新）。"""
    try:
        payload = access_token.split(".")[1]
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return float(data["exp"])
    except (IndexError, KeyError, TypeError, ValueError):
        return None


def _day_key(value) -> str | None:
    """各种日期表示（'2026-12-01' / '2026-12-01 00:00:00' / 毫秒时间戳）→ ISO 日期。"""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e11:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return None


_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _looks_like_uuid(value) -> bool:
    """佳明 Personal API 的某些字段返回内部 GUID（如 settings.displayName），不是人名。"""
    return isinstance(value, str) and bool(_UUID_RE.match(value.strip()))


def _rows_of(payload, *container_keys) -> list:
    """把接口返回统一成行列表：本身是 list，或 dict 里某个容器键下是 list。"""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for k in container_keys:
            v = payload.get(k)
            if isinstance(v, list):
                return v
        for v in payload.values():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return v
    return []


class GarminPersonalApiAdapter(GarminAdapter):
    """官方 Personal API：API Key → 24h Bearer Token → 只读 GET。"""

    name = "garmin"

    def __init__(self, api_key: str, is_cn: bool = True, tokenstore: str | None = None,
                 session: requests.Session | None = None, timeout: float = REQUEST_TIMEOUT_S):
        self._api_key = (api_key or "").strip()
        self._is_cn = bool(is_cn)
        self.base_url = BASE_URL_CN if self._is_cn else BASE_URL_GLOBAL
        self._tokenstore = tokenstore or _default_tokenstore(self.base_url, self._api_key)
        self._session = session or requests.Session()
        self._timeout = timeout
        self._token: str | None = None
        self._token_exp: float = 0.0
        self._fingerprint = hashlib.sha256(
            f"{self.base_url}\0{self._api_key}".encode("utf-8")).hexdigest()

    # ---- 认证 ----
    def login(self, username: str | None = None, password: str | None = None) -> None:
        self._ensure_token(force=False)

    def _ensure_token(self, force: bool = False) -> None:
        if not self._api_key:
            raise AdapterError("未填写 Garmin Personal API Key，请在设置页粘贴")
        if not force and self._token and self._token_exp - time.time() > TOKEN_REFRESH_WINDOW_S:
            return
        if not force:
            cached = self._read_cached_token()
            if cached and cached[1] - time.time() > TOKEN_REFRESH_WINDOW_S:
                self._token, self._token_exp = cached
                return
        url = f"{self.base_url}{TOKEN_PATH}"
        try:
            resp = self._session.post(
                url, headers={"Accept": "*/*", "Authorization": f"ApiKey {self._api_key}"},
                timeout=self._timeout)
        except requests.RequestException as e:
            raise AdapterError(f"Garmin Personal API 连接失败（网络问题）：{e}") from e
        if not resp.ok:
            raise AdapterError(self._token_error(resp.status_code, self._is_cn))
        token = (resp.text or "").strip()
        if not token:
            raise AdapterError("Garmin Personal API 令牌接口返回为空")
        exp = _jwt_exp(token) or (time.time() + 24 * 3600 - 60)
        self._token, self._token_exp = token, exp
        self._write_cached_token(token, exp)

    @staticmethod
    def _token_error(status: int, is_cn: bool) -> str:
        region = "中国区（connect.garmin.cn）" if is_cn else "国际区（connect.garmin.com）"
        if status in (401, 403):
            return (f"Garmin Personal API Key 无效、已过期或已被撤销（HTTP {status}）；"
                    f"请在「{region}」网页 设置 → Personal API 重新创建 Key 并粘贴")
        if status == 526:
            return ("Garmin Personal API 令牌服务暂不可用（HTTP 526）；"
                    "请确认 Key 与账号区域一致（中国区/国际区 Key 不通用），稍后重试")
        if status == 429:
            return "Garmin Personal API 请求过于频繁（HTTP 429），请稍后重试"
        return f"Garmin Personal API 令牌交换失败（HTTP {status}）"

    def _read_cached_token(self) -> tuple[str, float] | None:
        try:
            with open(self._tokenstore, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data.get("fingerprint") != self._fingerprint:
                return None
            token = data.get("access_token")
            exp = float(data.get("expires_at") or 0)
            if not token or exp <= time.time():
                return None
            return token, exp
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def _write_cached_token(self, token: str, expires_at: float) -> None:
        try:
            os.makedirs(os.path.dirname(self._tokenstore), exist_ok=True)
            with open(self._tokenstore, "w", encoding="utf-8") as f:
                json.dump({"fingerprint": self._fingerprint, "access_token": token,
                           "expires_at": expires_at}, f)
            try:
                os.chmod(self._tokenstore, 0o600)
            except OSError:
                pass
        except OSError as e:  # 缓存写失败只影响下次重换令牌，不影响本次使用
            log.debug("写入 Personal API 令牌缓存失败: %s", e)

    # ---- HTTP ----
    def _get(self, path: str, params: dict | None = None, accept: str = "application/json",
             raw: bool = False):
        """带 Bearer 的 GET；401 时强换一次令牌重试。204/空响应返回 None。"""
        last_err: Exception | None = None
        for attempt in range(2):
            self._ensure_token(force=attempt > 0)
            url = f"{self.base_url}{path}"
            try:
                resp = self._session.get(
                    url, params=params,
                    headers={"Accept": accept, "Authorization": f"Bearer {self._token}"},
                    timeout=self._timeout)
            except requests.RequestException as e:
                last_err = e
                if attempt == 0:
                    continue
                raise AdapterError(f"Garmin Personal API 请求失败（网络问题）：{e}") from e
            if resp.status_code == 401 and attempt == 0:
                last_err = AdapterError("HTTP 401")
                continue
            if not resp.ok:
                raise AdapterError(
                    f"Garmin Personal API 请求失败：{path} → HTTP {resp.status_code}")
            if resp.status_code == 204 or not resp.content:
                return None
            if raw:
                return resp.content
            try:
                return resp.json()
            except ValueError as e:
                raise AdapterError(f"Garmin Personal API 返回非 JSON：{path}") from e
        raise AdapterError(f"Garmin Personal API 认证失败：{last_err}")

    # ---- 档案 ----
    def fetch_profile(self) -> dict:
        """个人偏好设置里没有真实档案；昵称从最近一条活动的 ownerFullName 取。

        实测（2026-12 中国区）``/userprofile-service/userprofile/settings`` 只返回
        单位/语言/每周首日等偏好，``displayName`` 是内部账号 GUID（如
        6d441215-...），不是人名——此前误把它当昵称写进档案。真实姓名在活动
        列表项的 ``ownerFullName`` 字段里；``ownerDisplayName`` 同样是 GUID。
        拿不到就返回 None（同步层会保留档案里已有的值，不覆盖）。
        """
        try:
            p = self._get("/userprofile-service/userprofile/settings")
        except AdapterError as e:
            raise AdapterError(f"获取 Garmin 档案失败：{e}") from e
        p = p if isinstance(p, dict) else {}
        containers = [p]
        for k in ("userData", "profile", "userProfile", "userInfo", "settings"):
            v = p.get(k)
            if isinstance(v, dict):
                containers.append(v)

        def pick(*keys):
            for c in containers:
                v = _first(c, *keys)
                if v is not None:
                    return v
            return None

        birth = pick("birthDate", "birthday", "birth_year", "birthYear")
        year = None
        if isinstance(birth, str) and len(birth) >= 4 and birth[:4].isdigit():
            year = int(birth[:4])
        elif isinstance(birth, (int, float)) and 1900 <= int(birth) <= 2030:
            year = int(birth)
        gender = str(pick("gender", "sex") or "").upper()
        weight = _num(pick("weight", "weightKg", "weight_kg"))
        if weight is not None and weight > 300:  # 佳明接口以克为单位（61000）
            weight = weight / 1000.0
        height = _num(pick("height", "heightCm", "height_cm"))
        nickname = pick("fullName", "nickname", "userName", "displayName", "name")
        if _looks_like_uuid(nickname):
            nickname = None
        if not nickname:
            nickname = self._fetch_owner_full_name()
        return {
            "nickname": nickname,
            "sex": "male" if gender in ("MALE", "M") else ("female" if gender in ("FEMALE", "F") else None),
            "birth_year": year,
            "height_cm": height if height and height <= 260 else None,
            "weight_kg": round(weight, 1) if weight and 20 <= weight <= 300 else None,
            "vo2max": _num(pick("vo2MaxRunning", "vo2Max", "vo2MaxValue", "vo2max")),
            "max_hr": None,
            "rest_hr": None,
        }

    def _fetch_owner_full_name(self) -> str | None:
        """最近一条活动的 ownerFullName（真实显示名，区别于 GUID 型 ownerDisplayName）。"""
        try:
            items = self._get("/activitylist-service/activities/search/activities",
                              params={"start": 0, "limit": 1})
            if isinstance(items, list) and items and isinstance(items[0], dict):
                name = items[0].get("ownerFullName")
                if isinstance(name, str) and name.strip() and not _looks_like_uuid(name):
                    return name.strip()
        except AdapterError as e:
            log.debug("取 ownerFullName 失败（非致命）: %s", e)
        return None

    # ---- 活动 ----
    def fetch_activities(self, since: datetime, limit: int = 100) -> list[RawActivity]:
        """分页拉取 since 以来的跑步活动（按时间倒序翻页，直到翻过 since）。"""
        result: list[RawActivity] = []
        since_ts = int(since.timestamp())
        page_size = max(1, min(int(limit or ACTIVITY_PAGE_SIZE), ACTIVITY_PAGE_SIZE))
        offset = 0
        pages = 0
        while True:
            try:
                items = self._get(
                    "/activitylist-service/activities/search/activities",
                    params={"start": offset, "limit": page_size})
            except AdapterError as e:
                if result:  # 已翻到部分结果：保留，不因后续页失败作废
                    log.warning("活动列表第 %d 页失败（保留已拉取的 %d 条）: %s",
                                pages + 1, len(result), e)
                    break
                raise AdapterError(f"获取活动列表失败：{e}") from e
            items = items if isinstance(items, list) else []
            if not items:
                break
            pages += 1
            oldest_ts = None
            for it in items:
                if not isinstance(it, dict):
                    continue
                t = _first(it, "type", "activityType", "activityTypeDTO")
                type_key = _first(t, "typeKey") if isinstance(t, dict) else None
                if type_key not in RUNNING_TYPE_KEYS:
                    continue
                start_local = _parse_local_dt(_first(it, "startTimeLocal", "startTime"))
                if start_local is None:
                    continue
                start_ts = int(start_local.astimezone(dates.local_tz()).timestamp())
                if oldest_ts is None or start_ts < oldest_ts:
                    oldest_ts = start_ts
                if start_ts < since_ts:
                    continue
                dur = _num(_first(it, "duration", "totalTime", "movingDuration"))
                dist = _num(_first(it, "distance", "totalDistance"))
                result.append(RawActivity(
                    external_id=str(_first(it, "activityId", "activityUuid")),
                    name=str(_first(it, "activityName", "name") or f"{type_key} 活动"),
                    sport="running",
                    start_ts=start_ts,
                    tz_offset_min=int(
                        dates.local_tz().utcoffset(start_local).total_seconds() // 60),
                    duration_s=dur,
                    distance_m=dist,
                    avg_pace_s_km=(dur / (dist / 1000.0)) if dur and dist else None,
                    avg_hr=_num(_first(it, "averageHR", "avgHR", "averageHeartRate")),
                    max_hr=_num(_first(it, "maxHR", "maxHeartRate")),
                    avg_cadence=_num(_first(it, "averageRunningCadenceInStepsPerMinute",
                                            "avgRunningCadenceInStepsPerMinute")),
                    max_cadence=_num(_first(it, "maxRunningCadenceInStepsPerMinute")),
                    stride_length_m=_num(_first(it, "avgStrideLength", "averageStrideLength")),
                    aerobic_te=_num(_first(it, "aerobicTrainingEffect")),
                    anaerobic_te=_num(_first(it, "anaerobicTrainingEffect")),
                    exercise_load=_num(_first(it, "exerciseLoad")),
                    elevation_gain_m=_num(_first(it, "elevationGain")),
                    elevation_loss_m=_num(_first(it, "elevationLoss")),
                    calories=int(_first(it, "calories")) if _first(it, "calories") else None,
                    laps=_parse_laps(_first(it, "splitSummaries", default=[]) or []),
                ))
            if len(items) < page_size:
                break
            if oldest_ts is not None and oldest_ts < since_ts:
                break
            offset += page_size
            if pages >= 200:
                log.warning("活动翻页达到 200 页上限，停止")
                break
        return result

    def fetch_activity_detail(self, external_id: str) -> RawActivity:
        summary = None
        try:
            summary = self._get(f"/activity-service/activity/{external_id}")
        except AdapterError as e:
            log.warning("活动 %s 概要拉取失败（继续尝试 FIT）: %s", external_id, e)
        fit = self._download_fit_activity(external_id)
        if summary is None and fit is None:
            raise AdapterError(f"获取活动详情失败：活动 {external_id}（概要接口与 FIT 下载均失败）")
        if not isinstance(summary, dict):
            summary = {}
        s = _first(summary, "summaryDTO") or {}
        if not isinstance(s, dict):
            s = {}

        def _sf(*keys):
            return _first(s, *keys) if s else _first(summary, *keys)

        def _either(skey_fn, fit_fn):
            v = skey_fn() if summary else None
            return v if v is not None else (fit_fn() if fit else None)

        dur = _either(lambda: _num(_sf("duration", "movingDuration")),
                      lambda: fit.duration_s)
        dist = _either(lambda: _num(_sf("distance")), lambda: fit.distance_m)
        avg_hr = _either(lambda: _num(_sf("averageHR")), lambda: fit.avg_hr)
        if avg_hr is None and fit and fit.samples:
            hrs = [x["hr"] for x in fit.samples if x.get("hr")]
            if hrs:
                avg_hr = round(sum(hrs) / len(hrs), 1)
        laps = _parse_laps(_first(summary, "splitSummaries", default=[]) or [])
        if not laps and fit:
            laps = self._norm_fit_laps(fit.laps)
        feel = _norm_int(_first(s, "workoutFeel", "directWorkoutFeel")
                         or _first(summary, "workoutFeel", "directWorkoutFeel"))
        rpe = _norm_int(_first(s, "workoutRpe", "directWorkoutRpe")
                        or _first(summary, "workoutRpe", "directWorkoutRpe"))
        name = _first(summary, "activityName") or (fit.name if fit else None) or "活动"
        return RawActivity(
            external_id=external_id,
            name=str(name),
            sport="running",
            start_ts=fit.start_ts if fit else int(dates.date_to_ts(date.today())),
            tz_offset_min=fit.tz_offset_min if fit else 480,
            duration_s=dur,
            distance_m=dist,
            avg_pace_s_km=(dur / (dist / 1000.0)) if dur and dist else None,
            avg_hr=avg_hr,
            max_hr=_either(lambda: _num(_sf("maxHR")), lambda: fit.max_hr),
            avg_cadence=_either(lambda: _num(_sf("averageRunningCadenceInStepsPerMinute")),
                                lambda: fit.avg_cadence),
            max_cadence=_either(lambda: _num(_sf("maxRunningCadenceInStepsPerMinute")),
                                lambda: fit.max_cadence),
            stride_length_m=_num(_sf("avgStrideLength", "averageStrideLength")) if summary else None,
            aerobic_te=_num(_sf("aerobicTrainingEffect")) if summary else None,
            anaerobic_te=_num(_sf("anaerobicTrainingEffect")) if summary else None,
            exercise_load=_num(_sf("exerciseLoad")) if summary else None,
            elevation_gain_m=_either(lambda: _num(_sf("elevationGain")),
                                     lambda: fit.elevation_gain_m),
            elevation_loss_m=_num(_sf("elevationLoss")) if summary else None,
            calories=int(_sf("calories")) if summary and _sf("calories") else (
                fit.calories if fit else None),
            feel=feel,
            rpe=rpe,
            laps=laps,
            samples=fit.samples if fit else [],
        )

    @staticmethod
    def _norm_fit_laps(laps: list[dict]) -> list[dict]:
        """FIT 圈补齐 pace_s_km（analyze_structure 圈级识别需要）。"""
        out = []
        for l in laps or []:
            dist, dur = l.get("distance_m"), l.get("elapsed_s")
            pace = l.get("pace_s_km") or (dur / (dist / 1000.0) if dist and dur else None)
            out.append({"distance_m": dist, "elapsed_s": dur, "avg_hr": l.get("avg_hr"),
                        "pace_s_km": round(pace, 1) if pace else None,
                        "split_type": l.get("split_type")})
        return out

    def _download_fit_activity(self, external_id: str) -> RawActivity | None:
        """下载原始 FIT 的 ZIP 并解析采样/圈。失败返回 None（不阻断详情回填）。"""
        from .fit_blob import parse_fit_blob
        try:
            blob = self._get(f"/download-service/files/activity/{external_id}",
                             accept=ZIP_ACCEPT, raw=True)
        except AdapterError as e:
            log.debug("活动 %s FIT 下载失败: %s", external_id, e)
            return None
        act = parse_fit_blob(blob) if blob else None
        if act is not None:
            act.external_id = external_id
        return act

    # ---- 每日健康 ----
    def fetch_daily_health(self, start: date, end: date) -> list[RawDailyHealth]:
        """按天汇总健康数据：日汇总 v2 + 睡眠摘要 + HRV 摘要，范围端点按上限分块。"""
        out: list[RawDailyHealth] = []
        chunk_start = start
        while chunk_start <= end:
            chunk_end = min(end, chunk_start + timedelta(days=STRESS_RANGE_LIMIT_DAYS - 1))
            out.extend(self._fetch_health_chunk(chunk_start, chunk_end))
            chunk_start = chunk_end + timedelta(days=1)
        return out

    def _fetch_health_chunk(self, start: date, end: date) -> list[RawDailyHealth]:
        a, b = start.isoformat(), end.isoformat()
        errors: list[str] = []
        summaries = self._safe_get("/usersummary-service/v2/dailysummaries",
                                   {"startDate": a, "endDate": b}, errors)
        sleep = self._safe_get("/sleep-service/sleep/dailySleepSummariesByDate",
                               {"startDate": a, "endDate": b}, errors)
        hrv = self._safe_get(f"/hrv-service/hrv/daily/{a}/{b}", None, errors)
        if len(errors) == 3:
            raise AdapterError(f"健康数据拉取失败（{a}~{b}）：{errors[0]}")
        sum_by_day = {_day_key(_first(it, "calendarDate", "date")): it
                      for it in _rows_of(summaries, "data", "dailySummaries", "summaries")
                      if isinstance(it, dict) and _day_key(_first(it, "calendarDate", "date"))}
        sleep_by_day: dict[str, dict] = {}
        for it in _rows_of(sleep, "sleepSummaries", "data", "dailySleepSummaryList"):
            if not isinstance(it, dict):
                continue
            dk = _day_key(_first(it, "calendarDate", "date"))
            if dk:  # 官方已知：窗口里个别行 calendarDate 为 null，跳过
                sleep_by_day[dk] = it
        hrv_by_day = {_day_key(_first(it, "calendarDate", "date")): it
                      for it in _rows_of(hrv, "hrvSummaries", "data", "summaries")
                      if isinstance(it, dict) and _day_key(_first(it, "calendarDate", "date"))}
        result: list[RawDailyHealth] = []
        d = start
        while d <= end:
            dk = d.isoformat()
            result.append(self._build_day_health(
                d, sum_by_day.get(dk) or {}, sleep_by_day.get(dk) or {},
                hrv_by_day.get(dk) or {}, a, b))
            d += timedelta(days=1)
        return result

    def _safe_get(self, path: str, params: dict | None, errors: list[str]):
        try:
            return self._get(path, params=params)
        except AdapterError as e:
            errors.append(str(e))
            log.debug("Personal API 健康端点失败 %s: %s", path, e)
            return None

    @staticmethod
    def _build_day_health(d: date, summary: dict, sleep_item: dict, hrv_item: dict,
                          a: str, b: str) -> RawDailyHealth:
        dto = sleep_item.get("dailySleepDTO") if isinstance(
            sleep_item.get("dailySleepDTO"), dict) else sleep_item
        if not isinstance(dto, dict):
            dto = {}
        score = _first(dto, "sleepScore", "sleepScoreValue", "overallScore")
        if score is None and isinstance(dto.get("sleepScores"), dict):
            overall = dto["sleepScores"].get("overall")
            score = overall.get("value") if isinstance(overall, dict) else overall
        if isinstance(score, dict):
            score = _first(score, "value", "optionalSleepScoreValue")
        sleep_dur = _num(_first(dto, "sleepTimeSeconds", "totalSleepSeconds"))
        hr = _first(summary, "heartRate") if isinstance(summary.get("heartRate"), dict) else {}
        stress = _first(summary, "stress") if isinstance(summary.get("stress"), dict) else {}
        bb = (_first(summary, "bodyBattery")
              if isinstance(summary.get("bodyBattery"), dict) else {})
        movement = (_first(summary, "movement")
                    if isinstance(summary.get("movement"), dict) else {})
        hrv_sum = hrv_item.get("hrvSummary") if isinstance(
            hrv_item.get("hrvSummary"), dict) else hrv_item
        if not isinstance(hrv_sum, dict):
            hrv_sum = {}
        hrv_last = _num(_first(hrv_sum, "lastNightAvg"))
        hrv_weekly = _num(_first(hrv_sum, "weeklyAvg"))
        status = _first(hrv_sum, "status", "statusKey")
        raw = {"endpoint_range": [a, b],
               "summaries": bool(summary), "sleep": bool(sleep_item), "hrv": bool(hrv_item),
               "hrv_weekly_avg": hrv_weekly}
        return RawDailyHealth(
            date=d,
            sleep_start_ts=_num(_first(dto, "sleepStartTimestampGMT", "sleepStartTimestampLocal",
                                       "sleepStartTimestamp")),
            sleep_end_ts=_num(_first(dto, "sleepEndTimestampGMT", "sleepEndTimestampLocal",
                                     "sleepEndTimestamp")),
            sleep_duration_s=sleep_dur,
            deep_s=_num(_first(dto, "deepSleepSeconds")),
            light_s=_num(_first(dto, "lightSleepSeconds")),
            rem_s=_num(_first(dto, "remSleepSeconds")),
            awake_s=_num(_first(dto, "awakeSleepSeconds", "awakeSeconds")),
            sleep_score=_num(score),
            resting_hr=_num(_first(summary, "restingHeartRate", "restingHeartRateValue")
                            or _first(hr, "restingValue", "restingHeartRate")),
            avg_hr=_num(_first(summary, "averageHeartRate", "avgHeartRate")
                        or _first(hr, "avgValue", "averageValue")),
            max_hr=_num(_first(summary, "maxHeartRate") or _first(hr, "maxValue")),
            hrv_avg_ms=hrv_last,
            hrv_status=str(status).lower() if status else None,
            stress_avg=_num(_first(summary, "averageStressLevel", "avgStressLevel")
                            or _first(stress, "avgLevel", "averageLevel")),
            body_battery_min=_num(_first(summary, "bodyBatteryLowestValue")
                                  or _first(bb, "lowestValue", "minValue")),
            body_battery_max=_num(_first(summary, "bodyBatteryHighestValue")
                                  or _first(bb, "highestValue", "maxValue")),
            steps=int(_num(_first(summary, "totalSteps", "steps")
                           or _first(movement, "steps")) or 0) or None,
            raw=raw,
        )
