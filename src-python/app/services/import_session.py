"""导入预览的内存级 token 缓存

用于在 /api/tags/import/preview → relocate → commit 三步之间保留
解析后的 ExportPayload 和正在演进的 MatchResult，避免反复解析标签包。图片不进内存，
只记下标签包文件，提交时再从里面取。

线程安全：使用 threading.Lock；TTL 默认 5 分钟。
"""

from __future__ import annotations

import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from .pack_images import PackFile
from .tag_transfer import ExportPayload, MatchResult


DEFAULT_TTL_SECONDS = 300  # 5 分钟


@dataclass
class _CacheEntry:
    """单条缓存项"""
    payload: ExportPayload
    match: MatchResult
    pack: PackFile
    target_workspace: str
    expires_at: float
    committing: bool = False


class ImportSessionStore:
    """导入会话的内存缓存（按 token 索引）"""

    def __init__(self, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._entries: dict[str, _CacheEntry] = {}

    def _gc(self) -> None:
        """惰性清理过期条目"""
        now = time.time()
        # 正在提交的会话不回收：提交可能比 TTL 还长
        expired = [k for k, v in self._entries.items() if v.expires_at < now and not v.committing]
        for k in expired:
            self._entries.pop(k, None)

    def create(
        self,
        payload: ExportPayload,
        match: MatchResult,
        pack: PackFile,
        target_workspace: str,
    ) -> str:
        """新建会话。

        Args:
            payload: 解析后的标签包
            match: 文件匹配结果
            pack: 标签包文件，提交时从里面取图片
            target_workspace: 目标工作区路径

        Returns:
            会话令牌
        """
        with self._lock:
            self._gc()
            token = secrets.token_urlsafe(16)
            self._entries[token] = _CacheEntry(
                payload=payload,
                match=match,
                pack=pack,
                target_workspace=target_workspace,
                expires_at=time.time() + self._ttl,
            )
            return token

    def get(self, token: str) -> Optional[_CacheEntry]:
        """按 token 获取并续期，过期返回 None"""
        with self._lock:
            entry = self._entries.get(token)
            if entry is None:
                return None
            if entry.expires_at < time.time():
                self._entries.pop(token, None)
                return None
            entry.expires_at = time.time() + self._ttl
            return entry

    def claim(self, token: str) -> tuple[Optional[_CacheEntry], str]:
        """为提交占用会话，同一会话同时只能有一个提交在执行。

        前端请求超时后会重发，两个提交并发执行会把整棵标签树建两份；
        占用标记在锁内设置，第二个请求直接得到 busy。

        Args:
            token: 预览时签发的令牌。

        Returns:
            (会话, 状态)。状态为 "ok" 时会话已被占用；"busy" 表示已有提交在执行；
            "missing" 表示会话不存在或已过期（此时会话为 None）。
        """
        with self._lock:
            entry = self._entries.get(token)
            if entry is None:
                return None, "missing"
            if entry.committing:
                return None, "busy"
            if entry.expires_at < time.time():
                self._entries.pop(token, None)
                return None, "missing"
            entry.committing = True
            entry.expires_at = time.time() + self._ttl
            return entry, "ok"

    def release(self, token: str) -> None:
        """提交失败时解除占用并续期，允许用户改正裁决后重试。"""
        with self._lock:
            entry = self._entries.get(token)
            if entry is None:
                return
            entry.committing = False
            entry.expires_at = time.time() + self._ttl

    def update_match(self, token: str, match: MatchResult) -> None:
        """更新某 token 的匹配状态"""
        with self._lock:
            entry = self._entries.get(token)
            if entry is None:
                return
            entry.match = match
            entry.expires_at = time.time() + self._ttl

    def discard(self, token: str) -> None:
        """主动删除会话"""
        with self._lock:
            self._entries.pop(token, None)


_store: ImportSessionStore | None = None


def get_import_store() -> ImportSessionStore:
    """获取全局会话存储（单例）"""
    global _store
    if _store is None:
        _store = ImportSessionStore()
    return _store
