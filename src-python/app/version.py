"""应用版本号的单一来源。

发布版本号以 src-tauri/Cargo.toml 为准：Rust 端启动 sidecar 时通过环境变量
TAGHIVE_APP_VERSION 传入（取自编译期的 CARGO_PKG_VERSION）。独立运行 sidecar
（开发调试）时没有这个变量，退回读取 src-python/pyproject.toml 的 version。
"""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path

_PYPROJECT = Path(__file__).resolve().parent.parent / "pyproject.toml"
_VERSION_LINE = re.compile(r'^version\s*=\s*"([^"]+)"', re.MULTILINE)


@lru_cache(maxsize=1)
def _pyproject_version() -> str | None:
    """从 pyproject.toml 读取 [project] 的 version；文件不存在（打包后）时返回 None。"""
    try:
        text = _PYPROJECT.read_text(encoding="utf-8")
    except OSError:
        return None
    match = _VERSION_LINE.search(text)
    return match.group(1) if match else None


def get_app_version() -> str:
    """返回当前应用版本号。

    Returns:
        优先取环境变量 TAGHIVE_APP_VERSION，其次取 pyproject.toml 的版本，都没有时为 "dev"。
    """
    return os.environ.get("TAGHIVE_APP_VERSION") or _pyproject_version() or "dev"
