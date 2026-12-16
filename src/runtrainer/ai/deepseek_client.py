"""AI 客户端（OpenAI 兼容协议多提供商）与 Mock 客户端。

可插拔服务商：DeepSeek（付费）/ 智谱 GLM-4.7-Flash（免费）/ 本地 Ollama（免费离线）。
接口约定：chat_json(system, user, data) → dict
- data 为机器可读的课表快照（真实 AI 从 user 文本读同一份信息；Mock 直接用它构造回应）。
- 返回 dict 需能通过 contracts.CoachOutput 校验。
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time

from openai import (
    APIConnectionError,
    APITimeoutError,
    InternalServerError,
    OpenAI,
    RateLimitError,
)

log = logging.getLogger(__name__)

# 传输层抖动才重试：断链/超时/限流/服务端 5xx。参数错误、鉴权失败、
# 额度用尽等重试也不会变好，直接抛给上层提示用户。
TRANSIENT_ERRORS = (APIConnectionError, APITimeoutError, RateLimitError, InternalServerError)
RETRY_BACKOFF_S = (1.5, 4.0)

BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"   # 默认快档（聊天/建议优先速度；v4-pro 可选）
FALLBACK_MODEL = "deepseek-flash"
MAX_TOKENS = 4096
TEMPERATURE = 0.3
TIMEOUT_S = 120

# 教练 AI 服务商注册表（全部 OpenAI 兼容）。models 含 free_text 标记时允许用户自定义。
# max_tokens 按各模型输出上限设置（超过会被 API 拒绝）：教练回复要求详细，
# 输出越长越能展开分析（DeepSeek/Ollama/GLM 输出上限高，给 8K）。
# extra_body：随请求附带的厂商扩展参数（GLM-4.7 系列默认强制深度思考——
# 先输出 reasoning_content 再给正文，单条回复耗时 1~2 分钟；显式关掉思考后秒级返回）。
# extra_body_by_model：按模型覆盖（GLM-5.x 起「始终思考」，不允许关闭（error 1210，
# 提示用 low/high/max）——4.7-flash 必须带 thinking.type=disabled、5.3-flash 不能带，
# 故按模型区分，默认走 resolve_extra_body()）。
PROVIDERS: dict[str, dict] = {
    "deepseek": {
        "label": "DeepSeek（按量付费）",
        "base_url": BASE_URL,
        # 速度优先：默认快档 deepseek-flash（现役 V4.1 Flash，带视觉），
        # deepseek-v4-pro 推理更强但单条常 15–100 秒，仍可在设置页手动切换。
        # deepseek-v4-flash 已于 2026-09-10 下线（旧名仅被 API 重定向到 flash）。
        "models": ["deepseek-flash", "deepseek-v4-pro"],
        # DeepSeek V4 默认开启深度思考（thinking=high）：deepseek-flash 单条实测也会先花
        # ~1500 reasoning tokens、耗时 10–50 秒且可能把 JSON 截断。教练聊天要的是秒回：
        # 对 flash 显式关闭思考（官方 OpenAI 兼容写法 thinking.type=disabled）。
        # v4-pro 保留默认思考（用户手动切换即是为了更强推理）。
        "extra_body_by_model": {"deepseek-flash": {"thinking": {"type": "disabled"}}},
        # 8192 是各模型输出上限：deepseek-flash 含隐藏 reasoning tokens（实测 ~1500），
        # 上限过小会把最终 JSON 截断；聊天调用在 coach_service 里另压到 4096。
        "max_tokens": 8192,
        "needs_key": True,
        "hint": "Key 在 platform.deepseek.com 注册后获取，按 token 计费。默认 deepseek-flash（已关闭深度思考，秒级回复）；需要更强推理可在模型里切换 v4-pro（较慢）。",
    },
    "zhipu": {
        "label": "智谱 GLM（免费）",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        # models[0] 为默认快档：4.7-flash 显式关闭思考后秒级返回（教练聊天首选）；
        # 5.3-flash 始终思考、单条回复明显更慢，仅当用户在意「更聪明」时手动切换
        "models": ["glm-4.7-flash", "glm-5.3-flash"],
        "max_tokens": 8192,
        "needs_key": True,
        "extra_body_by_model": {"glm-4.7-flash": {"thinking": {"type": "disabled"}}},
        "hint": "在 open.bigmodel.cn 注册即送 Key。glm-4.7-flash：关思考、回复快（默认）；glm-5.3-flash：思考常开、回复更聪明但明显更慢。",
    },
    "ollama": {
        "label": "Ollama 本地模型（免费离线）",
        "base_url": "http://127.0.0.1:11434/v1",
        "models": ["qwen2.5:7b", "qwen2.5:14b", "deepseek-r1:8b", "llama3.2"],
        "max_tokens": 8192,
        "needs_key": False,
        "free_text": True,
        "hint": "安装 ollama.com 后运行 `ollama pull qwen2.5:7b`；全程本地运行无需联网与 Key。",
    },
    "custom": {
        "label": "自定义 OpenAI 兼容接口（自填 API）",
        "base_url": "",  # 运行时取设置页填写的 ai_custom_base_url
        "models": [],
        "max_tokens": 8192,
        "needs_key": True,
        "free_text": True,
        "custom_base_url": True,
        "hint": "可接任意 OpenAI 兼容服务（通义千问 / 豆包 / Kimi / 硅基流动 / 自建网关等）："
                "填 Base URL（如 https://api.xxx.com/v1）、模型名与自己的 API Key；"
                "Key 只存本机 Windows 凭据管理器。",
    },
}

DEFAULT_MODELS = {p: (info["models"][0] if info.get("models") else DEFAULT_MODEL)
                  for p, info in PROVIDERS.items()}


def resolve_extra_body(provider: str, model: str) -> dict | None:
    """该 (服务商, 模型) 的扩展请求参数：按模型覆盖优先，其次服务商默认。

    GLM-4.7-flash 需 thinking.type=disabled（否则深度思考 1~2 分钟）；
    GLM-5.x 系列始终思考、传 disabled 会报 1210——因此 4.7 的关闭思考只能
    挂在 extra_body_by_model 下（默认快档，回复秒级）；5.3-flash 手动切换
    时不带任何 extra_body。
    """
    info = PROVIDERS.get(provider) or {}
    by_model = info.get("extra_body_by_model") or {}
    if model in by_model:
        return by_model[model]
    return info.get("extra_body")


def _clean_json_text(text: str) -> str:
    """容忍模型输出带 ```json 围栏/首尾空白（真实调用曾出现）。"""
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.strip("`").strip()
        if t.lower().startswith("json"):
            t = t[4:].strip()
    return t


def _create_with_retry(client: OpenAI, kwargs: dict):
    """建请求；仅对传输层抖动退避重试，其余异常原样抛出。"""
    for i in range(len(RETRY_BACKOFF_S) + 1):
        try:
            return client.chat.completions.create(**kwargs)
        except TRANSIENT_ERRORS as e:
            if i == len(RETRY_BACKOFF_S):
                raise
            wait = RETRY_BACKOFF_S[i]
            log.warning("AI 请求暂时失败（第 %d 次，%.1fs 后重试）：%s", i + 1, wait, e)
            time.sleep(wait)


_OPENAI_CACHE: dict[str, OpenAI] = {}
_OPENAI_CACHE_LOCK = threading.Lock()


def shared_openai_client(api_key: str, base_url: str, timeout: float = TIMEOUT_S) -> OpenAI:
    """复用同一个 OpenAI SDK 客户端（按 base_url + key 指纹缓存）。

    每条聊天消息都新建 httpx 客户端会重走 DNS/TCP/TLS 握手——网络抖动时一次
    握手可能卡数十秒（实测同参请求首次 43.9s、紧接着复用连接 0.66s）。复用客户
    端后底层 httpx 连接池 keep-alive，后续消息直接走已建好的连接。
    """
    fingerprint = hashlib.sha256(f"{base_url}\0{api_key or 'none'}".encode("utf-8")).hexdigest()
    with _OPENAI_CACHE_LOCK:
        client = _OPENAI_CACHE.get(fingerprint)
        if client is None:
            client = OpenAI(api_key=api_key or "none", base_url=base_url, timeout=timeout)
            _OPENAI_CACHE[fingerprint] = client
        return client


class DeepSeekClient:
    """任意 OpenAI 兼容端点客户端（DeepSeek/智谱/Ollama 通用）。"""

    def __init__(self, api_key: str, model: str | None = None, base_url: str | None = None,
                 max_tokens: int = MAX_TOKENS, extra_body: dict | None = None):
        self.model = model or DEFAULT_MODEL
        self.max_tokens = max_tokens
        self.extra_body = extra_body
        self._client = shared_openai_client(api_key, base_url or BASE_URL)

    def chat_json(self, system: str, user: str, data: dict | None = None) -> dict:
        kwargs = dict(
            model=self.model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=TEMPERATURE,
            max_tokens=self.max_tokens,
            response_format={"type": "json_object"},
        )
        if self.extra_body:
            kwargs["extra_body"] = self.extra_body
        last: Exception | None = None
        for attempt in range(2):  # 偶发截断/围栏：重试一次再放弃
            resp = _create_with_retry(self._client, kwargs)
            choice = resp.choices[0] if getattr(resp, "choices", None) else None
            text = _clean_json_text((choice.message.content if choice is not None else "") or "")
            try:
                obj = json.loads(text)
            except json.JSONDecodeError as e:
                last = e
                # 输出被 max_tokens 截断（finish_reason=length）：同参重试只会再截断，
                # 自动把上限加倍（封顶 8192）再试一次（deepseek-flash 的隐藏 reasoning
                # tokens 也计入 max_tokens，上限过小会切在 JSON 字符串中间）。
                if choice is not None and getattr(choice, "finish_reason", None) == "length":
                    mt = int(kwargs.get("max_tokens") or 0)
                    if 0 < mt < 8192:
                        kwargs = {**kwargs, "max_tokens": min(8192, mt * 2)}
                        log.warning("AI 输出被 max_tokens 截断（finish_reason=length），"
                                    "上限 %d → %d 后重试", mt, kwargs["max_tokens"])
                log.warning("AI 返回非法 JSON（第 %d 次）：%s…", attempt + 1, text[:120])
                continue
            if isinstance(obj, dict):
                return obj
            last = ValueError("JSON 根节点不是对象")
        raise RuntimeError(f"AI 返回内容无法解析为 JSON（已重试一次仍失败）：{last}")


class MockClient:
    """按场景返回预设建议：normal / low_hrv / overload / add_extra。

    从 data 快照中取真实课表 id/日期，保证输出能通过护栏与落库流程。
    """

    def __init__(self, scenario: str = "normal"):
        self.scenario = scenario
        self.calls: list[dict] = []

    def chat_json(self, system: str, user: str, data: dict | None = None) -> dict:
        self.calls.append({"system": system, "user": user, "data": data})
        data = data or {}
        workouts = data.get("workouts") or []
        by_date = {w["date"]: w for w in workouts}
        dates = sorted(by_date)
        today_w = by_date.get(data.get("today"), {})
        today = data.get("today", dates[0] if dates else "")
        builder = _ScenarioBuilder(today, by_date, dates)
        return {
            "normal": builder.normal,
            "low_hrv": builder.low_hrv,
            "overload": builder.overload,
            "add_extra": builder.add_extra,
        }[self.scenario]()


class _ScenarioBuilder:
    def __init__(self, today: str, by_date: dict, dates: list[str]):
        self.today = today
        self.by_date = by_date
        self.dates = dates

    def _ref(self, date: str) -> dict:
        w = self.by_date[date]
        return {"date": date, "planned_workout_id": w.get("id")}

    def normal(self) -> dict:
        adj = []
        if self.today in self.by_date:
            adj.append({**self._ref(self.today), "action": "keep",
                        "reason": "睡眠与 HRV 正常，按计划执行即可"})
        return {"summary": "今日状态良好，按计划执行。", "readiness": "good",
                "key_signals": ["HRV 处于正常区间", "睡眠充足"], "adjustments": adj,
                "weekly_notes": "保持节奏，注意恢复。"}

    def low_hrv(self) -> dict:
        adj = []
        if self.today in self.by_date:
            w = self.by_date[self.today]
            if w.get("kind") in ("T", "T1", "I", "R", "TUNEUP") or \
                    (w.get("kind") == "LR" and w.get("pace_zone") == "M"):
                adj.append({**self._ref(self.today), "action": "modify",
                            "changes": {"kind": "E", "pace_zone": "E",
                                        "duration_min": 40,
                                        "distance_km": round(40 * 6.5 / 60, 1)},
                            "reason": "HRV 连续偏低，改轻松跑促进恢复"})
            else:
                adj.append({**self._ref(self.today), "action": "keep",
                            "reason": "今日本就轻松，HRV 偏低照常完成"})
        return {"summary": "HRV 偏低，今天降强度。", "readiness": "low",
                "key_signals": ["HRV 连续 3 天低于基线", "睡眠时长不足"],
                "adjustments": adj,
                "weekly_notes": "本周减少一次强度课，观察恢复。"}

    def overload(self) -> dict:
        # 找到未来 7 天内最近的强度课，改休息/降量
        target = None
        for d in self.dates:
            w = self.by_date[d]
            if w.get("kind") in ("T", "T1", "I", "R", "TUNEUP") or \
                    (w.get("kind") == "LR" and w.get("pace_zone") == "M"):
                target = w
                break
        adj = []
        if target:
            adj.append({"date": target["date"], "planned_workout_id": target.get("id"),
                        "action": "rest",
                        "reason": "ACWR 超限且单调性偏高，休息一日降低受伤风险"})
        if self.today in self.by_date:
            adj.append({**self._ref(self.today), "action": "keep",
                        "reason": "今日课保持不变"})
        return {"summary": "负荷偏高，需要主动减量。", "readiness": "low",
                "key_signals": ["ACWR > 1.3", "近 7 天训练单调性高"],
                "adjustments": adj,
                "weekly_notes": "本周总跑量建议下调。"}

    def add_extra(self) -> dict:
        from datetime import date as _date, timedelta
        slot = None
        if self.today:
            d = _date.fromisoformat(self.today)
            hi = _date.fromisoformat(max(self.dates))
            while d <= hi:
                if d.isoformat() not in self.by_date:
                    slot = d.isoformat()
                    break
                d += timedelta(days=1)
        adj = []
        if self.today in self.by_date:
            adj.append({**self._ref(self.today), "action": "keep",
                        "reason": "按计划执行"})
        if slot:
            adj.append({"date": slot, "planned_workout_id": None, "action": "add_easy",
                        "reason": "用户请求加练，安排轻松有氧跑"})
        return {"summary": "状态允许加练一次轻松跑。", "readiness": "good",
                "key_signals": ["恢复良好，可以加练"],
                "adjustments": adj,
                "add_extra_advice": {
                    "allowed": True,
                    "suggestion": {"kind": "E", "duration_min": 30,
                                   "max_duration_min": 45, "pace_zone": "E",
                                   "reason": "以轻松配速促进有氧耐力，不影响后续强度课"},
                },
                "weekly_notes": "加练后注意补足睡眠。"}
