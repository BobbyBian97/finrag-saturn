"""登录态持久化：浏览器只持有不透明会话句柄（SID），API 令牌只在服务端。

Streamlit 的 ``st.session_state`` 绑定 websocket 会话，浏览器刷新即清空。
为了让刷新后保留原页面，登录成功时服务端生成随机 SID 并登记 token；
浏览器仅保存 SID（会话 Cookie，随浏览器关闭失效）。刷新时用 SID 换回
token，并经 ``GET /api/v1/auth/me`` 复核有效性——退出、会话失效、角色
不符都会吊销句柄并清除 Cookie。

安全边界：SID 由 JS 写入，无法设置 HttpOnly；它等价于本应用的会话凭证，
但**不是 API 令牌**——泄露 SID 只能在对应 Streamlit 进程内冒用登录态，
不能直接调用 API；进程重启后全部句柄失效。API 令牌仍只驻留服务端内存。
"""
from __future__ import annotations

import secrets
import threading
import time

from finrag_saturn.config import Settings

DEFAULT_TTL_SECONDS = 8 * 3600


def ttl_seconds_from_settings(settings: Settings) -> int:
    """会话句柄 TTL：与 API 会话绝对有效期（auth_session_hours）对齐。"""
    try:
        hours = int(getattr(settings, "auth_session_hours", 8) or 8)
    except (TypeError, ValueError):
        hours = 8
    return max(1, hours) * 3600


_default_vault: SessionVault | None = None


def default_vault() -> SessionVault:
    """进程级默认句柄表（惰性单例）。

    必须放在本模块而非 Streamlit 入口脚本：Streamlit 每次 rerun 都会从
    头重执行入口脚本，入口脚本里的模块级变量会被重建——登录轮签发的
    SID 在下一轮（含浏览器刷新）就查不到了。本模块只导入一次，单例
    才能跨 rerun / 跨浏览器会话存活，直到进程退出。
    """
    global _default_vault
    if _default_vault is None:
        _default_vault = SessionVault()
    return _default_vault


class SessionVault:
    """线程安全的 SID→token 句柄表（进程内，过期即自动清理）。"""

    def __init__(self, ttl_seconds: float = DEFAULT_TTL_SECONDS) -> None:
        self._ttl = float(ttl_seconds)
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[str, float]] = {}

    def issue(self, token: str, *, ttl_seconds: float | None = None) -> str:
        """登记 token 并返回新 SID（调用方负责把 SID 写入浏览器 Cookie）。"""
        sid = secrets.token_urlsafe(32)
        ttl = self._ttl if ttl_seconds is None else float(ttl_seconds)
        now = time.time()
        with self._lock:
            self._prune(now)
            self._entries[sid] = (token, now + max(0.0, ttl))
        return sid

    def resolve(self, sid: str) -> str | None:
        """按 SID 取回 token；未知/过期返回 None（过期条目顺带清除）。"""
        if not sid:
            return None
        now = time.time()
        with self._lock:
            entry = self._entries.get(sid)
            if entry is None:
                return None
            token, expires = entry
            if expires <= now:
                self._entries.pop(sid, None)
                return None
            return token

    def revoke(self, sid: str) -> None:
        if not sid:
            return
        with self._lock:
            self._entries.pop(sid, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

    def active_count(self) -> int:
        now = time.time()
        with self._lock:
            self._prune(now)
            return len(self._entries)

    def _prune(self, now: float) -> None:
        expired = [
            key for key, (_token, expires) in self._entries.items() if expires <= now
        ]
        for key in expired:
            self._entries.pop(key, None)
