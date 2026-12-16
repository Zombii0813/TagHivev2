"""原媒体只读访问。Windows 上预览、取帧、探测期间允许同卷改名。"""

from __future__ import annotations

import os
from pathlib import Path
from typing import BinaryIO


def _open_shared(path: str, flags: int) -> int:
    """为 open 提供允许改名的 Windows 只读文件描述符。

    Args:
        path: 要读取的现有文件。
        flags: Python 为二进制只读模式生成的标志。
    """
    import _winapi
    import msvcrt

    # FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE。最后一项允许其他
    # 句柄改名，不给当前读者删除权限。改名后已有句柄仍指向同一文件。
    handle = _winapi.CreateFile(path, _winapi.GENERIC_READ, 1 | 2 | 4, 0, _winapi.OPEN_EXISTING, 0, 0)
    try:
        return msvcrt.open_osfhandle(handle, flags)
    except BaseException:
        _winapi.CloseHandle(handle)
        raise


def open_media(path: str | Path) -> BinaryIO:
    """以二进制方式打开媒体源，调用方负责关闭。

    Args:
        path: 原视频、音频或封面路径。
    """
    return open(path, "rb", opener=_open_shared if os.name == "nt" else None)
