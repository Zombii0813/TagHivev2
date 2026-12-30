"""外部粘贴/拖入：按磁盘路径复制或移动 API

从资源管理器复制或剪切文件后在应用里按 Ctrl+V，Tauri 端从系统剪贴板读出的是磁盘路径
（不是文件内容），所以这里直接按路径处理，不必像拖入那样由前端读内容再上传：

- POST /api/files/import/plan  把待粘贴的路径展开成目录与文件清单（只读）
- POST /api/files/import/copy  把一个文件复制进目标目录并入库（前端先用
  /api/files/upload/folders 按清单建好目录，再逐个文件调用）
- POST /api/files/import/move  把一个顶层项目（文件或目录）移进目标目录；已入库的文件与
  工作区里的目录走应用内移动的同一套逻辑，保留文件 id 与标签

复制同样先写到同目录下的临时文件（*.taghive-part），完整后再改名入库，失败不留半个文件。
"""

from __future__ import annotations

import asyncio
import errno
import os
import shutil
import threading
import uuid
from collections.abc import Iterable
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

from ..core.indexer import build_file_meta
from ..core.query_cache import get_query_cache
from ..db import Repo
from ..services.file_operations import filesystem_transaction
from ..utils.ignore import PACK_SUFFIX, UPLOAD_PART_SUFFIX
from ..utils.paths import is_within, normalized_path
from .file_upload import (
    CLIENT_CLOSED_REQUEST,
    _commit_upload,
    _discard,
    _notify_tree_changed_soon,
    _resolve_target_dir,
)
from .models import (
    FileSummaryDTO,
    ImportMoveResultDTO,
    ImportPlanDTO,
    ImportPlanFileDTO,
    ImportPlanItemDTO,
    ImportPlanRequestDTO,
    ImportSourceRequestDTO,
)
from .routes import (
    _build_unique_target_path,
    _is_same_or_subpath,
    get_repo,
    move_files_to_dir,
    move_folder_into,
)
from .threaded import threaded
from .websocket import schedule_folder_tree_changed

router = APIRouter(prefix="/api/files/import", tags=["import"])

# 复制时每次读写的块大小
COPY_CHUNK_BYTES = 4 * 1024 * 1024
# 复制期间检查客户端是否已断开（前端取消）的间隔（秒）
DISCONNECT_POLL_SECONDS = 0.2


class _SourceReadError(Exception):
    """读源文件失败（区别于写目标失败：前者按 400 报，后者看是否磁盘已满）。"""


class _CopyCancelled(Exception):
    """客户端已断开（前端取消），复制中止；不继承 OSError，免得被当成写盘失败。"""


def _registered_workspaces(extra: Iterable[str] = ()) -> list[Path]:
    """当前已登记的工作区根目录。

    后端不单独保存工作区清单：一份是请求里前端带来的工作区清单，另一份是前端连上
    WebSocket 后用 subscribe_workspace 订阅、各连接正在监听的目录。只靠监听不可靠
    （重新订阅的间隙、断线重连、订阅时不在线的移动硬盘都会缺项），所以两份合并。

    Args:
        extra: 前端带来的工作区根目录；空串与相对路径忽略

    Returns:
        工作区根目录，去重；两份都为空时为空
    """
    from .websocket import active_watches

    roots: dict[str, Path] = {}
    for raw in extra:
        if not raw:
            continue
        path = Path(raw)
        if path.is_absolute():
            roots.setdefault(normalized_path(path), path)
    for service in list(active_watches.values()):
        observer = service.observer
        if observer is None:
            continue
        try:
            emitters = list(observer.emitters)
        except RuntimeError:
            # 监听集合正被别的线程改动，这一轮取不到就当没有
            continue
        for emitter in emitters:
            path = Path(emitter.watch.path)
            roots.setdefault(normalized_path(path), path)
    return list(roots.values())


def _workspace_of(path: Path, workspaces: list[Path]) -> str | None:
    """找出路径所在的工作区（有嵌套时取最深的一个）。

    Args:
        path: 文件或目录
        workspaces: 已登记的工作区根目录

    Returns:
        工作区根目录（POSIX）；不在任何工作区内时为 None
    """
    containing = [root for root in workspaces if is_within(path, root)]
    if not containing:
        return None
    return max(containing, key=lambda root: len(normalized_path(root))).as_posix()


def _is_link(entry: os.DirEntry | Path) -> bool:
    """是否为符号链接或目录联接（junction）；展开与移动都不跟随它们。

    Args:
        entry: 目录项或路径

    Returns:
        是链接时为 True
    """
    try:
        return entry.is_symlink() or entry.is_junction()
    except OSError:
        return False


def _is_drive_root(path: Path) -> bool:
    """是否为盘符根目录或 UNC 共享根（整个磁盘/共享），这类源不支持粘贴。

    Args:
        path: 绝对路径

    Returns:
        是盘符根或共享根时为 True
    """
    return not path.name or path.parent == path


def _contains_link(root: Path) -> bool:
    """递归检查目录里是否有符号链接或目录联接（不跟随链接）。

    跨盘移动目录走 copytree，会把链接当成普通目录内容处理；与 plan 把链接计为读不了的
    语义保持一致，含链接的目录一律不移动。

    Args:
        root: 要检查的目录

    Returns:
        任一层有链接时为 True；读不了的子目录跳过（真正移动时自会报错）
    """
    stack: list[str] = [str(root)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as iterator:
                for entry in iterator:
                    if _is_link(entry):
                        return True
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue
    return False


def _is_skipped_file(name: str) -> bool:
    """是否不算用户的文件：拖入复制还没收完整的临时文件、原工作区自己的标签数据。

    Args:
        name: 文件名

    Returns:
        要跳过时为 True
    """
    return name.lower().endswith((UPLOAD_PART_SUFFIX, PACK_SUFFIX))


def _modified_ms(stat: os.stat_result) -> int:
    """把 stat 的修改时间换成毫秒时间戳。

    Args:
        stat: 文件状态

    Returns:
        毫秒时间戳
    """
    return stat.st_mtime_ns // 1_000_000


def _unique_folder_names(sources: Iterable[str]) -> dict[str, str]:
    """给同名的顶层源分配互不相同的名字：第一个用原名，其余依次试「名称 (1)」「名称 (2)」…

    只决定清单里的相对路径；落到目标目录时与已有项目重名，建目录时还会再改名。

    Args:
        sources: 待粘贴的源路径（含不存在或会被跳过的，按原名占位不影响结果）

    Returns:
        源路径 → 在清单里使用的名字；与原名相同的也列出
    """
    unique = list(dict.fromkeys(source for source in sources if source))
    taken = {Path(source).name.casefold() for source in unique}
    used: set[str] = set()
    names: dict[str, str] = {}
    for source in unique:
        name = Path(source).name
        if name.casefold() in used:
            index = 1
            while f"{name} ({index})".casefold() in taken:
                index += 1
            name = f"{name} ({index})"
            taken.add(name.casefold())
        used.add(name.casefold())
        names[source] = name
    return names


class _PlanBuilder:
    """把待粘贴的顶层目录逐级展开成目录与文件清单。"""

    def __init__(self) -> None:
        """建一个空清单。"""
        self.folders: list[str] = []
        self.files: list[ImportPlanFileDTO] = []
        self.unreadable = 0

    def add_file(self, path: Path, rel_dir: str) -> None:
        """把一个文件加进清单；读不了状态时记为跳过。

        Args:
            path: 文件路径
            rel_dir: 所在目录相对粘贴位置的路径，顶层文件为空串
        """
        try:
            stat = path.stat(follow_symlinks=False)
        except OSError:
            self.unreadable += 1
            return
        self.files.append(ImportPlanFileDTO(
            source=path.as_posix(),
            dir=rel_dir,
            name=path.name,
            size=stat.st_size,
            modified_ms=_modified_ms(stat),
        ))

    def add_folder(self, root: Path, rel_root: str) -> None:
        """把一个顶层目录及其下全部子目录、文件加进清单（不跟随链接，含空目录）。

        Args:
            root: 顶层目录
            rel_root: 它在清单里的相对路径（通常是目录名；同名的顶层目录已改成「名称 (1)」）
        """
        stack: list[tuple[Path, str]] = [(root, rel_root)]
        while stack:
            current, rel = stack.pop()
            self.folders.append(rel)
            try:
                with os.scandir(current) as iterator:
                    entries = sorted(iterator, key=lambda item: item.name)
            except OSError:
                self.unreadable += 1
                continue
            sub_dirs: list[tuple[Path, str]] = []
            for entry in entries:
                if _is_link(entry):
                    self.unreadable += 1
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    is_file = not is_dir and entry.is_file(follow_symlinks=False)
                except OSError:
                    self.unreadable += 1
                    continue
                if is_dir:
                    sub_dirs.append((Path(entry.path), f"{rel}/{entry.name}"))
                elif is_file:
                    if not _is_skipped_file(entry.name):
                        self.add_file(Path(entry.path), rel)
                else:
                    # 设备文件、管道等无法复制的项目
                    self.unreadable += 1
            # 逆序压栈，出栈时按名称先后处理
            stack.extend(reversed(sub_dirs))


@router.post("/plan", response_model=ImportPlanDTO)
@threaded
def plan_import(payload: ImportPlanRequestDTO, repo: Repo = Depends(get_repo)):
    """把待粘贴的磁盘路径展开成顶层项目、目录与文件清单，只读不改任何东西。

    目录逐级展开（含空目录），不跟随符号链接与目录联接，跳过还没收完整的临时文件与工作区的标签数据；
    读不了的项目计入 unreadable；其中顶层源本身读不了、是链接或是整个磁盘（盘符根、
    UNC 共享根）而跳过的另计入 top_unreadable。不存在的路径列进 missing。
    """
    workspaces = _registered_workspaces(payload.workspaces)
    builder = _PlanBuilder()
    # 来自不同位置的同名顶层目录各占一个前缀，否则展开后会混进同一个目录
    folder_names = _unique_folder_names(payload.sources)
    items: list[ImportPlanItemDTO] = []
    missing: list[str] = []
    top_files: list[Path] = []
    top_unreadable = 0

    for raw in dict.fromkeys(source for source in payload.sources if source):
        path = Path(raw)
        if not path.is_absolute() or not os.path.lexists(path):
            missing.append(path.as_posix())
            continue
        if _is_link(path) or _is_drive_root(path):
            builder.unreadable += 1
            top_unreadable += 1
            continue
        try:
            is_dir = path.is_dir()
            is_file = not is_dir and path.is_file()
        except OSError:
            builder.unreadable += 1
            top_unreadable += 1
            continue
        if is_dir:
            builder.add_folder(path, folder_names.get(raw, path.name))
            kind = "folder"
        elif is_file:
            if _is_skipped_file(path.name):
                continue
            count = len(builder.files)
            builder.add_file(path, "")
            if len(builder.files) == count:
                # add_file 读不了状态，已计入 unreadable
                top_unreadable += 1
                continue
            top_files.append(path)
            kind = "file"
        else:
            builder.unreadable += 1
            top_unreadable += 1
            continue
        items.append(ImportPlanItemDTO(
            source=path.as_posix(),
            name=path.name,
            kind=kind,
            workspace=_workspace_of(path, workspaces),
        ))

    # 已入库文件带上 id：前端据此判断剪切时能否保留标签
    file_ids = {row.path: row.id for row in repo.get_files_by_paths(path.as_posix() for path in top_files)}
    for item in items:
        if item.kind == "file":
            item.file_id = file_ids.get(item.source)

    return ImportPlanDTO(
        items=items,
        folders=builder.folders,
        files=builder.files,
        unreadable=builder.unreadable,
        top_unreadable=top_unreadable,
        missing=missing,
    )


def _resolve_source_file(raw: str) -> Path:
    """确认要复制的源是磁盘上的普通文件。

    Args:
        raw: 源文件绝对路径

    Returns:
        源文件

    Raises:
        HTTPException: 不是绝对路径、不存在、不是文件或是链接（400）
    """
    source = Path(raw) if raw else None
    if source is None or not source.is_absolute() or _is_link(source) or not source.is_file():
        raise HTTPException(status_code=400, detail=f"源文件不存在：{raw}")
    return source


def _copy_to_temp(source: Path, temp_path: Path, cancelled: threading.Event | None = None) -> int:
    """把源文件内容分块复制到临时文件，返回源文件的修改时间。

    写入阶段的任何失败或取消都会删掉本函数建出的临时文件，不留半个文件。

    Args:
        source: 源文件
        temp_path: 要新建的临时文件；已存在时报错，不覆盖
        cancelled: 取消标记；每复制一块前检查，已设置时中止

    Returns:
        源文件的修改时间（毫秒时间戳）

    Raises:
        _SourceReadError: 打开或读取源文件失败
        _CopyCancelled: 取消标记已设置
        OSError: 建临时文件或写盘失败（磁盘已满、没有权限等）
    """
    try:
        reader = open(source, "rb")
        modified_ms = _modified_ms(os.fstat(reader.fileno()))
    except OSError as exc:
        raise _SourceReadError(str(exc)) from exc
    with reader:
        # 以 "xb" 新建；新建失败时那个文件不是这里建的，不能删
        writer = open(temp_path, "xb")
        try:
            with writer:
                while True:
                    if cancelled is not None and cancelled.is_set():
                        raise _CopyCancelled()
                    try:
                        chunk = reader.read(COPY_CHUNK_BYTES)
                    except OSError as exc:
                        raise _SourceReadError(str(exc)) from exc
                    if not chunk:
                        break
                    writer.write(chunk)
        except BaseException:
            _discard(temp_path)
            raise
    return modified_ms


async def _watch_disconnect(request: Request, cancelled: threading.Event) -> None:
    """定期检查客户端是否已断开（前端取消），断开时设置取消标记。

    Args:
        request: 当前请求
        cancelled: 取消标记；断开时设置，复制线程据此中止
    """
    while not cancelled.is_set():
        if await request.is_disconnected():
            cancelled.set()
            return
        await asyncio.sleep(DISCONNECT_POLL_SECONDS)


def _commit_unless_cancelled(
    temp_path: Path,
    target: Path,
    name: str,
    modified_ms: int,
    cancelled: threading.Event,
) -> FileSummaryDTO:
    """取消标记没设置时才把临时文件改名入库。

    Args:
        temp_path: 已写完的临时文件
        target: 目标目录
        name: 文件名；重名时自动改名
        modified_ms: 原文件的修改时间（毫秒时间戳）
        cancelled: 取消标记

    Returns:
        新文件的摘要（不带标签）

    Raises:
        _CopyCancelled: 取消标记已设置
    """
    if cancelled.is_set():
        raise _CopyCancelled()
    return _commit_upload(temp_path, target, name, modified_ms)


def _write_error(exc: OSError) -> HTTPException:
    """把写盘失败换成对应的 HTTP 错误。

    Args:
        exc: 写盘时的异常

    Returns:
        磁盘已满时 507，其余 500
    """
    if exc.errno == errno.ENOSPC:
        return HTTPException(status_code=507, detail="磁盘空间不足")
    return HTTPException(status_code=500, detail=f"写入文件失败：{exc}")


@router.post("/copy", response_model=FileSummaryDTO)
async def copy_import(request: Request, payload: ImportSourceRequestDTO):
    """把磁盘上的一个文件复制进目标目录并入库。

    目标目录必须已存在且在 root_path 之内；目标目录里已有同名项目时改为「名称 (1).扩展名」，
    不覆盖，副本保留原文件的修改时间。目标目录或工作区不存在返回 404，源文件不存在或读不了
    返回 400，磁盘已满返回 507，其余写盘失败返回 500；失败不留临时文件。

    客户端中途断开（前端取消）时停止复制，不改名、不入库、不广播，清理临时文件并返回 499。
    """
    target = await run_in_threadpool(_resolve_target_dir, payload.root_path, payload.target_dir)
    source = await run_in_threadpool(_resolve_source_file, payload.source)

    temp_path = target / f"{uuid.uuid4().hex}{UPLOAD_PART_SUFFIX}"
    cancelled = threading.Event()
    watcher = asyncio.create_task(_watch_disconnect(request, cancelled))
    try:
        modified_ms = await run_in_threadpool(_copy_to_temp, source, temp_path, cancelled)
        summary = await run_in_threadpool(
            _commit_unless_cancelled, temp_path, target, source.name, modified_ms, cancelled
        )
    except _CopyCancelled:
        return Response(status_code=CLIENT_CLOSED_REQUEST)
    except _SourceReadError as exc:
        raise HTTPException(status_code=400, detail=f"读取源文件失败：{exc}") from exc
    except OSError as exc:
        raise _write_error(exc) from exc
    finally:
        watcher.cancel()
        # 正常完成时临时文件已经改名，这里只清理失败与取消留下的
        await run_in_threadpool(_discard, temp_path)
    _notify_tree_changed_soon()
    return summary


def _move_unindexed_file(repo: Repo, source: Path, target: Path) -> Path:
    """移动一个未入库的文件（工作区外的文件、工作区里还没扫描到的文件）并入库。

    Args:
        repo: 独占当前请求的数据库仓储
        source: 源文件
        target: 目标目录；已有同名项目时改为「名称 (1).扩展名」

    Returns:
        移动后的路径

    Raises:
        HTTPException: 磁盘已满（507）、其他移动失败（500）
    """
    try:
        with filesystem_transaction(repo) as changes:
            dest_path = _build_unique_target_path(target, source.name)
            changes.append((source, dest_path))
            shutil.move(str(source), str(dest_path))
            repo.upsert_file(build_file_meta(dest_path))
    except OSError as exc:
        raise _write_error(exc) from exc
    get_query_cache().invalidate_pattern("folder:tree:")
    schedule_folder_tree_changed()
    return dest_path


def _reraise_move_error(exc: HTTPException) -> HTTPException:
    """应用内移动把写盘异常包成 500；磁盘已满时改报 507。

    Args:
        exc: 移动逻辑抛出的错误

    Returns:
        要抛给前端的错误
    """
    cause = exc.__cause__
    if exc.status_code == 500 and isinstance(cause, OSError) and cause.errno == errno.ENOSPC:
        return HTTPException(status_code=507, detail="磁盘空间不足")
    return exc


@router.post("/move", response_model=ImportMoveResultDTO)
@threaded
def move_import(payload: ImportSourceRequestDTO, repo: Repo = Depends(get_repo)):
    """把磁盘上的一个顶层项目（文件或目录）移进目标目录。

    已入库的文件与目录按应用内移动处理（/api/files/move、/api/folders/move 的同一套逻辑）：
    保留文件 id 与标签，跨工作区时剥离旧工作区的标签，改写媒体库范围目录；目录里原来没入库的
    文件与未入库的单个文件移动后作为新记录入库。目标目录里已有同名项目时自动改名。

    源本来就在目标目录里时跳过（skipped）。目标目录或工作区不存在返回 404；源不存在、
    是链接、是整个磁盘、目录移进自身或子孙目录、目录里含已登记的工作区或含链接返回 400；
    磁盘已满返回 507。
    """
    target = _resolve_target_dir(payload.root_path, payload.target_dir)
    root = Path(payload.root_path)
    source = Path(payload.source) if payload.source else None
    if source is None or not source.is_absolute() or not os.path.lexists(source):
        raise HTTPException(status_code=400, detail=f"源不存在：{payload.source}")
    if _is_link(source):
        raise HTTPException(status_code=400, detail=f"不支持移动链接：{payload.source}")
    if _is_drive_root(source):
        raise HTTPException(status_code=400, detail="不支持移动整个磁盘")

    if normalized_path(source.parent) == normalized_path(target):
        return ImportMoveResultDTO(moved_files=0, target_path=source.as_posix(), skipped=True)

    try:
        if source.is_dir():
            if _is_same_or_subpath(target, source):
                raise HTTPException(status_code=400, detail="不能移进自身或子目录")
            if any(is_within(workspace, source) for workspace in _registered_workspaces(payload.workspaces)):
                raise HTTPException(status_code=400, detail="不能移动含工作区的目录")
            if _contains_link(source):
                # 跨盘移动走 copytree 会处理到链接本身；同盘也拒绝，与 plan 计为读不了的语义一致
                raise HTTPException(status_code=400, detail="目录内含链接，不支持移动")
            dest_path, moved = move_folder_into(repo, source, target, payload.root_path, index_root=root)
            return ImportMoveResultDTO(moved_files=len(moved), target_path=dest_path.as_posix())

        if not source.is_file():
            raise HTTPException(status_code=400, detail=f"源不存在：{payload.source}")
        existing = repo.get_file_by_path(source.as_posix())
        if existing is not None:
            moved = move_files_to_dir(repo, [existing.id], target, payload.root_path)
            if not moved:
                return ImportMoveResultDTO(moved_files=0, target_path=source.as_posix(), skipped=True)
            return ImportMoveResultDTO(moved_files=1, target_path=moved[0].path)
        dest_path = _move_unindexed_file(repo, source, target)
        return ImportMoveResultDTO(moved_files=1, target_path=dest_path.as_posix())
    except HTTPException as exc:
        raise _reraise_move_error(exc) from exc.__cause__
