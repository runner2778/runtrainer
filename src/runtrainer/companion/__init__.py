"""手机伴侣屏门面：开关开启时在局域网提供手机访问（HTTP + 6 位 PIN）。

- 默认关闭；app 启动时按设置热启用，启动失败仅日志不阻断主程序
- bind 0.0.0.0:8088（LAN 可见），PIN 存 keyring，威胁模型见 README
- 进程内单例（模块级 _server），stop 后再次 ensure_started 可重启
- 包内/引用方一律相对导入：Python 3.14 stdlib 有顶层 companion 包，
  绝对导入会撞名
"""
from __future__ import annotations

import logging
import socket
import threading

from .server import DEFAULT_PORT, CompanionServer  # noqa: F401

log = logging.getLogger(__name__)

_server: CompanionServer | None = None
_lock = threading.Lock()
_last_error: str | None = None


def _usable(ip: str) -> bool:
    """手机能连上的地址才算数。

    127.* 是回环，169.254.* 是网卡没连上时系统自赋的地址（APIPA），
    0.0.0.0 是通配——这三种出现在地址列表里只能让人白试一遍。
    """
    return not (ip == "0.0.0.0" or ip.startswith("127.")
                or ip.startswith("169.254."))


def lan_ips() -> list[str]:
    """本机可用的局域网 IPv4 列表（手机访问地址）。

    默认出接口的源地址，且通常就只给这一个：手机和电脑连同一个 Wi-Fi 时，
    能连上的必然是本机走默认路由的那张网卡。UDP connect 到 8.8.8.8:80 只向
    路由表要源地址（不真正发包）。列多个地址只会让人白试——2026-10-11 用户
    反馈「伴侣屏有两个网址、都连不上」，就是 getaddrinfo 把虚拟网卡/APIPA
    地址也算成了候选。

    取不到默认出接口（例如全隔离局域网、无默认路由）时才回退用
    getaddrinfo 枚举本机 IPv4，剔掉 127.*/169.254.*/0.0.0.0，再失败返回空。
    """
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if _usable(ip):
                return [ip]
        finally:
            s.close()
    except OSError:
        pass
    ips: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None,
                                       socket.AF_INET):
            ip = info[4][0]
            if _usable(ip) and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


def ensure_started(port: int = DEFAULT_PORT) -> bool:
    """开启服务（幂等）。bind 失败（端口占用）→ 记 _last_error 返回 False。"""
    global _server, _last_error
    with _lock:
        if _server is not None and _server.is_alive():
            return True
        try:
            _server = CompanionServer.start(port)
            _last_error = None
            log.info("手机伴侣服务已启动 0.0.0.0:%d", _server.bound_port)
            return True
        except OSError as e:
            _last_error = str(e)
            log.warning("手机伴侣服务启动失败：%s", e)
            return False


def stop() -> None:
    global _server
    with _lock:
        if _server is not None:
            try:
                _server.stop()
            except Exception:  # noqa: BLE001
                pass
            _server = None


def is_running() -> bool:
    with _lock:
        return _server is not None and _server.is_alive()


def status() -> dict:
    with _lock:
        running = _server is not None and _server.is_alive()
        return {"running": running,
                "port": _server.bound_port if running else None,
                "error": _last_error}
