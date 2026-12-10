"""外部文件拖入复制 API

从系统文件管理器把文件或目录拖进文件浏览区时，WebView 只把文件内容交给页面，不给磁盘路径
（主窗口关掉了 Tauri 原生拖放，页面里的标签与文件拖放才能用），所以复制由前端读内容、
这里按流写盘完成：

- POST /api/files/upload/folders  按拖入的目录结构建好目录，顶层目录重名时自动改名
- POST /api/files/upload          请求体是一个文件的原始字节，写进目标目录并入库

文件先写到同目录下的临时文件（*.taghive-part，扫描与监听都忽略它），收完整后再改成正式
名字：中途取消、断开或写盘失败都不会留下半个文件，也不会被索引。写盘期间不占文件系统锁，
只有改名与入库那一小段与其他磁盘操作串行。
"""

from __future__ import annotations

import asyncio
import errno
import os
import shutil
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from ..core.indexer import build_file_meta
from ..core.query_cache import get_query_cache
from ..db import Repo, get_session
from ..services.file_operations import filesystem_transaction, serialized_filesystem
from ..utils.file_names import validate_name
from ..utils.ignore import UPLOAD_PART_SUFFIX
from .models import FileSummaryDTO, UploadFoldersRequestDTO, UploadFoldersResultDTO
from .routes import (
    _build_unique_target_dir,
    _build_unique_target_path,
    _ensure_path_within_root,
    _to_file_summary,
)
from .threaded import threaded
from .websocket import broadcast_folder_tree_changed, schedule_folder_tree_changed

router = APIRouter(prefix="/api/files/upload", tags=["upload"])

# 攒够这么多字节才落一次盘：请求体按几十 KB 一块到达，逐块切线程写盘太碎
FLUSH_BYTES = 4 * 1024 * 1024
# 一批文件陆续写完时，目录树变更合并成一次广播的等待时间（秒）
TREE_NOTICE_DELAY = 0.5
# 客户端在请求体传完之前断开（Nginx 约定的状态码；对方已断开，实际不会收到）
CLIENT_CLOSED_REQUEST = 499

_tree_notice: asyncio.TimerHandle | None = None


def _resolve_target_dir(root_path: str, target_dir: str) -> Path:
    """确认目标目录存在且在工作区内。

    Args:
        root_path: 工作区根目录
        target_dir: 要写入的目录

    Returns:
        目标目录

    Raises:
        HTTPException: 工作区或目标目录不存在（404）、目标目录不在工作区内（400）
    """
    root = Path(root_path)
    target = Path(target_dir)
    if not root_path or not root.is_dir():
        raise HTTPException(status_code=404, detail="工作区不存在")
    if not target_dir or not target.is_dir():
        raise HTTPException(status_code=404, detail="目标目录不存在")
    _ensure_path_within_root(target, root)
    return target


def _split_folder_path(raw: str) -> list[str]:
    """把相对目录路径拆成逐级目录名并校验。

    Args:
        raw: 相对目标目录的路径，用 / 分隔

    Returns:
        逐级目录名

    Raises:
        HTTPException: 某一级不是合法的目录名（400）
    """
    parts = raw.split("/")
    try:
        return [validate_name(part) for part in parts]
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"目录名无效：{raw}") from exc


@router.post("/folders", response_model=UploadFoldersResultDTO)
@threaded
@serialized_filesystem
def create_upload_folders(payload: UploadFoldersRequestDTO):
    """按拖入的目录结构在目标目录下建目录（含空目录）。

    顶层目录与目标目录里已有的项目重名时改名为「名称 (1)」，与应用内复制文件夹一致；
    响应的 roots 给出每个顶层目录实际用的名字，前端据此决定各文件写到哪里。
    中途失败时把本次新建的顶层目录整棵删掉。
    """
    target = _resolve_target_dir(payload.root_path, payload.target_dir)
    # 浅的在前：先定下顶层目录的名字，再建它下面的各级
    folders = sorted((_split_folder_path(raw) for raw in dict.fromkeys(payload.folders)), key=len)

    roots: dict[str, str] = {}
    created: list[Path] = []
    try:
        for parts in folders:
            top = parts[0]
            if top not in roots:
                top_path = _build_unique_target_dir(target, top)
                top_path.mkdir()
                created.append(top_path)
                roots[top] = top_path.name
            if len(parts) > 1:
                target.joinpath(roots[top], *parts[1:]).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        for top_path in created:
            shutil.rmtree(top_path, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"创建目录失败：{exc}") from exc

    if created:
        get_query_cache().invalidate_pattern("folder:tree:")
        schedule_folder_tree_changed(Path(payload.root_path).as_posix())
    return UploadFoldersResultDTO(roots=roots)


async def _receive_to_file(request: Request, path: Path) -> None:
    """把请求体按流写进文件，内存里最多攒 FLUSH_BYTES。

    Args:
        request: 原始请求
        path: 要新建的文件；已存在时报错，不覆盖

    Raises:
        ClientDisconnect: 请求体没传完客户端就断开
        OSError: 建文件或写盘失败（磁盘已满、没有权限等）
    """
    handle = await run_in_threadpool(open, path, "xb")
    try:
        buffer = bytearray()
        async for chunk in request.stream():
            buffer += chunk
            if len(buffer) >= FLUSH_BYTES:
                await run_in_threadpool(handle.write, buffer)
                buffer = bytearray()
        if buffer:
            await run_in_threadpool(handle.write, buffer)
    finally:
        await run_in_threadpool(handle.close)


def _restore_modified_time(path: Path, modified_ms: int | None) -> None:
    """把文件的修改时间设回原文件的修改时间；时间无效或系统不接受时保持写入时间。

    Args:
        path: 已写好的文件
        modified_ms: 原文件的修改时间（毫秒时间戳），没有时不处理
    """
    if not modified_ms or modified_ms <= 0:
        return
    seconds = modified_ms / 1000
    try:
        os.utime(path, (seconds, seconds))
    except (OSError, OverflowError, ValueError):
        pass


def _commit_upload(temp_path: Path, target: Path, name: str, modified_ms: int | None) -> FileSummaryDTO:
    """把收完整的临时文件改成正式名字并入库。

    Args:
        temp_path: 已写完的临时文件
        target: 目标目录
        name: 文件名；目标目录里已有同名项目时改为「名称 (1).扩展名」
        modified_ms: 原文件的修改时间（毫秒时间戳）

    Returns:
        新文件的摘要（不带标签）
    """
    session = get_session()
    try:
        repo = Repo(session)
        with filesystem_transaction(repo) as changes:
            final_path = _build_unique_target_path(target, name)
            changes.append((None, final_path))
            temp_path.rename(final_path)
            _restore_modified_time(final_path, modified_ms)
            row = repo.upsert_file(build_file_meta(final_path))
            summary = _to_file_summary(row, tag_ids=[])
        get_query_cache().invalidate_pattern("folder:tree:")
        return summary
    finally:
        session.close()


def _discard(path: Path) -> None:
    """删掉临时文件；已经改名或删不掉时不报错（扫描与监听都忽略这个后缀）。

    Args:
        path: 临时文件
    """
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _notify_tree_changed_soon() -> None:
    """稍后广播一次目录树变更；一批文件陆续写完时只发最后一次。"""
    global _tree_notice
    if _tree_notice is not None:
        _tree_notice.cancel()
    loop = asyncio.get_running_loop()
    _tree_notice = loop.call_later(
        TREE_NOTICE_DELAY, lambda: loop.create_task(broadcast_folder_tree_changed())
    )


@router.post("", response_model=FileSummaryDTO)
async def upload_file(
    request: Request,
    root_path: str,
    target_dir: str,
    name: str,
    modified_ms: int | None = None,
):
    """把请求体里的一个文件写进目标目录并入库。

    请求体是文件的原始字节（不用 multipart），可以是空文件。目标目录必须已存在且在
    root_path 之内；目标目录里已有同名项目时自动改名，不覆盖。modified_ms 是原文件的
    修改时间（毫秒时间戳），写完后设回去，按修改时间排序时与原文件一致。

    磁盘已满返回 507，其余写盘失败返回 500；失败或中途断开都不留下文件。
    """
    target = await run_in_threadpool(_resolve_target_dir, root_path, target_dir)
    try:
        file_name = validate_name(name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"文件名无效：{name}") from exc

    temp_path = target / f"{uuid.uuid4().hex}{UPLOAD_PART_SUFFIX}"
    try:
        await _receive_to_file(request, temp_path)
        summary = await run_in_threadpool(_commit_upload, temp_path, target, file_name, modified_ms)
    except ClientDisconnect:
        return Response(status_code=CLIENT_CLOSED_REQUEST)
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise HTTPException(status_code=507, detail="磁盘空间不足") from exc
        raise HTTPException(status_code=500, detail=f"写入文件失败：{exc}") from exc
    finally:
        # 正常完成时临时文件已经改名，这里只清理失败与中断留下的
        await run_in_threadpool(_discard, temp_path)
    _notify_tree_changed_soon()
    return summary
