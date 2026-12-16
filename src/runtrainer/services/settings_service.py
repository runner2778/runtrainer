"""设置服务：敏感凭据存 Windows 凭据管理器（keyring），非敏感配置存 SQLite。"""
from __future__ import annotations

import json
import logging
import os
import secrets

import keyring

from ..ai.deepseek_client import PROVIDERS
from ..db.repos import kv_repo

log = logging.getLogger(__name__)

KEYRING_SERVICE = "runtrainer"
K_GARMIN_USERNAME = "garmin_username"
K_GARMIN_PASSWORD = "garmin_password"
K_GARMIN_API_KEY = "garmin_personal_api_key"  # 佳明官方 Personal API Key（只读）
K_DEEPSEEK_KEY = "deepseek_api_key"     # 旧版 DeepSeek Key 位置（保留兼容）
K_AI_KEY_PREFIX = "ai_key_"             # 新版按服务商隔离：ai_key_{provider}

# 非敏感 KV 键
S_THEME = "theme"
S_THEME_SKINS = "theme_skins"  # 自定义主题皮肤列表（JSON 数组，含背景图 base64）
S_ACTIVE_SKIN = "active_skin"  # 当前激活皮肤：""=跟随基础 theme，内置名或自定义皮肤 id
S_AI_MODEL = "ai_model"
S_AI_PROVIDER = "ai_provider"
S_AI_CUSTOM_BASE_URL = "ai_custom_base_url"  # 自定义（OpenAI 兼容）服务商 Base URL
S_MOCK_MODE = "mock_mode"
S_GARMIN_CN = "garmin_cn"
S_DATA_SOURCE = "data_source"  # 运动数据源：garmin_account / garmin_personal / coros
S_AUTO_SYNC = "auto_sync_enabled"  # 应用开着时每 5 分钟自动拉取 Garmin 数据
S_AI_WEB_SEARCH = "ai_web_search"  # 教练知识类问题联网检索开关（智谱 search_std 约 0.01 元/次）
S_GARMIN_USERNAME_VISIBLE = "garmin_username_visible"  # 账号名非敏感，明文存便于回显

DATA_SOURCES = ("garmin_account", "garmin_personal", "coros")
DATA_SOURCE_LABELS = {
    "garmin_account": "佳明账号密码（兼容旧方式）",
    "garmin_personal": "佳明官方 Personal API（只读 Key，推荐）",
    "coros": "高驰 COROS（官方 MCP 授权）",
}


def _get(entry: str) -> str | None:
    try:
        return keyring.get_password(KEYRING_SERVICE, entry)
    except Exception as e:  # keyring 后端异常时降级为空
        log.warning("keyring 读取失败 %s: %s", entry, e)
        return None


def _set(entry: str, value: str) -> None:
    keyring.set_password(KEYRING_SERVICE, entry, value)


def _delete(entry: str) -> None:
    try:
        keyring.delete_password(KEYRING_SERVICE, entry)
    except keyring.errors.PasswordDeleteError:
        pass


# ---- Garmin ----
def get_garmin_credentials() -> tuple[str | None, str | None]:
    username = kv_repo.get_setting(S_GARMIN_USERNAME_VISIBLE) or _get(K_GARMIN_USERNAME)
    return username, _get(K_GARMIN_PASSWORD)


def set_garmin_credentials(username: str, password: str) -> None:
    kv_repo.set_setting(S_GARMIN_USERNAME_VISIBLE, username)
    _set(K_GARMIN_USERNAME, username)
    _set(K_GARMIN_PASSWORD, password)


def clear_garmin_credentials() -> None:
    kv_repo.set_setting(S_GARMIN_USERNAME_VISIBLE, "")
    _delete(K_GARMIN_USERNAME)
    _delete(K_GARMIN_PASSWORD)


# ---- Garmin 官方 Personal API Key（2026-10-21 开放，只读）----
def get_garmin_api_key() -> str | None:
    return _get(K_GARMIN_API_KEY)


def set_garmin_api_key(api_key: str) -> None:
    _set(K_GARMIN_API_KEY, api_key.strip())


def clear_garmin_api_key() -> None:
    _delete(K_GARMIN_API_KEY)


# ---- 数据源选择 ----
def get_data_source() -> str:
    val = kv_repo.get_setting(S_DATA_SOURCE, "garmin_account")
    return val if val in DATA_SOURCES else "garmin_account"


def set_data_source(source: str) -> None:
    if source not in DATA_SOURCES:
        raise ValueError(f"未知数据源 {source}")
    kv_repo.set_setting(S_DATA_SOURCE, source)


# ---- 高驰 COROS 授权令牌（存数据目录令牌文件，与 garminconnect 令牌同级）----
def _coros_token_path():
    from .. import config
    return config.DATA_DIR / "garmin_tokens" / "coros_oauth.json"


def get_coros_tokens() -> dict | None:
    try:
        with open(_coros_token_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) and data.get("access_token") else None
    except (OSError, ValueError):
        return None


def set_coros_tokens(tokens: dict) -> None:
    path = _coros_token_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(tokens, f, ensure_ascii=False)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def clear_coros_tokens() -> None:
    try:
        _coros_token_path().unlink()
    except OSError:
        pass


# ---- AI 服务商 Key（DeepSeek 兼容旧键位，其余按服务商隔离）----
def _ai_key_entry(provider: str) -> str:
    return K_DEEPSEEK_KEY if provider == "deepseek" else f"{K_AI_KEY_PREFIX}{provider}"


def get_ai_key(provider: str) -> str | None:
    entry = _ai_key_entry(provider)
    val = _get(entry)
    if val is None and provider == "deepseek":   # 新版键位兜底
        val = _get(f"{K_AI_KEY_PREFIX}deepseek")
    return val


def set_ai_key(provider: str, api_key: str) -> None:
    _set(_ai_key_entry(provider), api_key)


def clear_ai_key(provider: str) -> None:
    _delete(_ai_key_entry(provider))
    if provider == "deepseek":
        _delete(f"{K_AI_KEY_PREFIX}deepseek")


def get_deepseek_key() -> str | None:
    return get_ai_key("deepseek")


def set_deepseek_key(api_key: str) -> None:
    set_ai_key("deepseek", api_key)


def clear_deepseek_key() -> None:
    clear_ai_key("deepseek")


# ---- 非敏感设置 ----
def get_ai_provider() -> str:
    val = kv_repo.get_setting(S_AI_PROVIDER, "deepseek")
    return val if val in PROVIDERS else "deepseek"


def set_ai_provider(provider: str) -> None:
    if provider not in PROVIDERS:
        raise ValueError(f"未知 AI 服务商 {provider}")
    kv_repo.set_setting(S_AI_PROVIDER, provider)


# 下线模型名的就地改名：老设置值不迁移也能对上设置页的候选列表
# （deepseek-v4-flash 已下线，API 侧重定向到同一个 deepseek-flash 模型）
_LEGACY_MODEL_NAMES = {
    "deepseek-v4-flash": "deepseek-flash",
    "deepseek-v4-flash-vision-exp": "deepseek-flash",
}


def get_ai_model() -> str:
    # 速度优先：新用户默认快档 deepseek-flash；历史存量设置保持原值，可在设置页切回 v4-pro
    model = kv_repo.get_setting(S_AI_MODEL, "deepseek-flash")
    return _LEGACY_MODEL_NAMES.get(model, model)


def set_ai_model(model: str) -> None:
    kv_repo.set_setting(S_AI_MODEL, model)


def get_ai_custom_base_url() -> str:
    return (kv_repo.get_setting(S_AI_CUSTOM_BASE_URL, "") or "").strip()


def set_ai_custom_base_url(url: str) -> None:
    kv_repo.set_setting(S_AI_CUSTOM_BASE_URL, (url or "").strip())


def get_theme() -> str:
    return kv_repo.get_setting(S_THEME, "system")


def set_theme(theme: str) -> None:
    kv_repo.set_setting(S_THEME, theme)


def get_theme_skins() -> list:
    """自定义主题皮肤列表（含背景图 base64 的 JSON 数组）。"""
    from ..utils import jsonutil
    skins = jsonutil.loads(kv_repo.get_setting(S_THEME_SKINS)) or []
    return skins if isinstance(skins, list) else []


def set_theme_skins(skins: list) -> None:
    from ..utils import jsonutil
    kv_repo.set_setting(S_THEME_SKINS, jsonutil.dumps(skins))


def get_active_skin() -> str:
    """当前激活皮肤："" = 跟随基础 theme（system/light/dark）。"""
    return kv_repo.get_setting(S_ACTIVE_SKIN, "") or ""


def set_active_skin(skin_id: str) -> None:
    kv_repo.set_setting(S_ACTIVE_SKIN, skin_id or "")


def is_mock_mode() -> bool:
    return kv_repo.get_setting(S_MOCK_MODE, "1") == "1"


def set_mock_mode(enabled: bool) -> None:
    kv_repo.set_setting(S_MOCK_MODE, "1" if enabled else "0")


def get_ai_web_search() -> bool:
    """知识类问题联网检索开关（智谱 web_search search_std ≈0.01 元/次，默认关）。"""
    return kv_repo.get_setting(S_AI_WEB_SEARCH, "0") == "1"


def set_ai_web_search(enabled: bool) -> None:
    kv_repo.set_setting(S_AI_WEB_SEARCH, "1" if enabled else "0")


def is_garmin_cn() -> bool:
    """Garmin 中国区账号（使用独立服务器）。默认开启。"""
    return kv_repo.get_setting(S_GARMIN_CN, "1") == "1"


def set_garmin_cn(enabled: bool) -> None:
    kv_repo.set_setting(S_GARMIN_CN, "1" if enabled else "0")


def is_auto_sync_enabled() -> bool:
    """应用运行期间每 5 分钟自动同步 Garmin 的开关（默认开）。"""
    return kv_repo.get_setting(S_AUTO_SYNC, "1") == "1"


def set_auto_sync_enabled(enabled: bool) -> None:
    kv_repo.set_setting(S_AUTO_SYNC, "1" if enabled else "0")


# ---- 手机伴侣屏（同 Wi-Fi 手机访问）----
S_COMPANION_ENABLED = "companion_enabled"
K_COMPANION_PIN = "companion_pin"


def get_companion_enabled() -> bool:
    """LAN 手机伴侣服务开关（默认关，安全起见）。"""
    return kv_repo.get_setting(S_COMPANION_ENABLED, "0") == "1"


def set_companion_enabled(enabled: bool) -> None:
    kv_repo.set_setting(S_COMPANION_ENABLED, "1" if enabled else "0")


def get_companion_pin() -> str | None:
    """6 位配对 PIN（keyring，凭据层）。"""
    return _get(K_COMPANION_PIN)


def generate_companion_pin() -> str:
    """生成新的 6 位 PIN 并覆盖落库，返回明文（只此一次）。"""
    pin = f"{secrets.randbelow(1_000_000):06d}"
    _set(K_COMPANION_PIN, pin)
    return pin


def get_or_create_companion_pin() -> str:
    """取现有 PIN，没有则生成。关开关不删 PIN，重开免重新配对。"""
    pin = get_companion_pin()
    return pin if pin else generate_companion_pin()


def reset_companion_pin() -> str:
    """强制重置 PIN（覆盖生成）。handler 每请求读最新，即时生效。"""
    return generate_companion_pin()
