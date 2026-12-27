"""按当前浏览范围查看时长覆盖率及主动补探测。"""

import threading
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select

from .models import SearchQueryDTO
from .routes import _to_search_query, get_repo
from .threaded import threaded
from ..db import Repo, get_session
from ..db.models import File
from ..utils.media_info import extract_media_info, is_readable

router = APIRouter(prefix="/api/media")
_lock = threading.Lock()
_cancel = threading.Event()
_state = {"running": False, "processed": 0, "total": 0, "failed": 0, "cancelled": False}


class MediaScope(SearchQueryDTO):
    """媒体范围，支持仅查看当前层级。"""
    direct_root: str | None = None


def _statement(repo: Repo, payload: MediaScope):
    """复用搜索条件，限制为媒体文件。"""
    # 与文件搜索走同一个转换，媒体库的条件（tag_groups 等）在这里同样生效
    statement = repo._search_statement(_to_search_query(payload)).where(File.type.in_(("video", "audio")))
    if payload.direct_root:
        # 盘符根（E:/）与共享根的 as_posix 带尾斜杠，入库的 parent_dir 不带
        statement = statement.where(File.parent_dir == Path(payload.direct_root).as_posix().rstrip("/"))
    return statement


def _root_reachable(anchor: str) -> bool:
    """检查盘符根或网络共享根是否可达。"""
    try:
        return Path(anchor).is_dir()
    except OSError:
        return False


@router.post("/coverage")
@threaded
def coverage(payload: MediaScope, repo: Repo = Depends(get_repo)):
    """返回当前范围内总媒体数、已探测数和有效时长数。"""
    rows = _statement(repo, payload).subquery()
    total, probed, known = repo.session.execute(select(
        func.count(), func.count().filter(rows.c.media_probed == 1),
        func.count().filter(rows.c.duration.is_not(None)),
    ).select_from(rows)).one()
    return {"total": total, "probed": probed, "known": known}


@router.get("/probe")
def probe_status():
    """读取单个全局补探测任务的进度。"""
    with _lock:
        return dict(_state)


@router.delete("/probe")
def cancel_probe():
    """在当前文件探测结束后取消任务。"""
    _cancel.set()
    return {"success": True}


@router.post("/probe")
@threaded
def start_probe(payload: MediaScope, repo: Repo = Depends(get_repo)):
    """固定当前范围内全部未处理媒体的快照，以单个守护线程补探测。

    不限制单批数量：磁盘不可达的文件不标记已处理，若只取前若干项，
    它们会一直占着名额，排在后面的文件永远轮不到。
    """
    # 只取比对签名要用的列，十万级范围也不必构造 ORM 对象
    targets = [tuple(row) for row in repo.session.execute(
        _statement(repo, payload).where(func.coalesce(File.media_probed, 0) == 0)
        .with_only_columns(File.id, File.path, File.size, File.modified_at).order_by(File.id))]
    with _lock:
        if _state["running"]:
            raise HTTPException(409, "已有补探测任务正在运行")
        _cancel.clear()
        _state.update(running=True, task_id=uuid.uuid4().hex, processed=0, total=len(targets), failed=0, cancelled=False)

    def worker():
        """逐项检查签名并写入，取消或进程退出时停止。"""
        # 本次任务中不可达的盘或共享根：其余文件直接跳过，否则离线的网络盘
        # 每个文件都要等一次超时，排在后面的本地文件迟迟轮不到
        offline: set[str] = set()
        try:
            for file_id, path, size, modified in targets:
                if _cancel.is_set():
                    break
                try:
                    source = Path(path)
                    skip = source.anchor in offline
                    info = None if skip or not is_readable(source) else extract_media_info(source)
                    # 读不了（磁盘断开、被其他程序独占，也可能发生在读取途中）：不写库，
                    # 否则会被记成已处理，恢复以后也不再读取
                    if info is None or (info.is_empty and not is_readable(source)):
                        if not skip and not _root_reachable(source.anchor):
                            offline.add(source.anchor)
                        with _lock:
                            _state["failed"] += 1
                        continue
                    with get_session() as session:
                        current = session.get(File, file_id)
                        if current and (current.path, current.size, current.modified_at) == (path, size, modified):
                            Repo(session).update_media_info(file_id, info.duration, info.width, info.height, info.bitrate)
                            session.commit()
                    with _lock:
                        _state["failed"] += int(info.duration is None)
                except Exception:
                    with _lock:
                        _state["failed"] += 1
                finally:
                    with _lock:
                        _state["processed"] += 1
        finally:
            with _lock:
                _state.update(running=False, cancelled=_cancel.is_set())

    threading.Thread(target=worker, name="media-probe", daemon=True).start()
    return probe_status()
