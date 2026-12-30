"""工作区数据包：标签数据随工作区保存，打开时自动读取

每个工作区的标签、文件标记、媒体库、片名、封面与照片存在它自己根目录的一个隐藏文件里：
``<工作区>/.taghive.thepack``，格式见 pack_format。

数据库仍是浏览与搜索用的那一份，数据包是它的随身副本：本机改动停下一秒后写进数据包；
打开工作区时发现数据包被别的机器改过，就先扫描文件，再把两边合并。

工作区读不到（移动硬盘没接、网络盘断开）时什么都不做，其他工作区照常。扫描与监听都
忽略这个文件。后台线程是守护线程，可以被强杀：没写完的不生效，那些改动还在数据库里，
下次打开时补写。
"""

from __future__ import annotations

import errno
import json
import logging
import threading
import time
import uuid
import zlib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterable

from sqlalchemy import bindparam, delete, insert, select, text, update
from sqlalchemy.orm import Session

from ..core.query_cache import tag_data_generation
from ..db import get_session
from ..db.models import DeletedTag, Tag, WorkspacePack, WorkspacePackLost, WorkspacePackMove, WorkspacePackPending
from ..db.repo import Repo
from ..utils.ignore import PACK_FILE, PACK_SUFFIX
from . import pack_format, pack_images
from .pack_apply import adopt_global_tags, apply_merge, attach_pending
from .pack_state import (
    LocalState, MergeResult, State, build_state, clean_state, dump, empty_state, file_record, has_data, is_empty,
    merge_states, read_gone, relabel, same_content, tag_aliases, with_known_names,
)

logger = logging.getLogger(__name__)

# 记住的历史版本数：据此认出「数据包是旧备份」与「另一台机器在本机的基础上改过」。
# 超出后退回两边取并集，不丢数据，只是对方删掉的会留下
HISTORY_LIMIT = 2000
# 改动停下这么久才写；一直有改动（批量整理）时最多攒这么久
_QUIET_SECONDS = 1.0
_MAX_WAIT_SECONDS = 10.0
_POLL_SECONDS = 0.5


@dataclass(frozen=True)
class _Pack:
    """从磁盘读到的数据包

    Attributes:
        revision: 版本标识，每次保存都换
        history: 更早的版本标识，新的在前
        saved_at: 保存时间（时间戳）
        state: 清洗后的工作区数据
    """

    revision: str
    history: tuple[str, ...]
    saved_at: float
    state: State


def workspace_key(path: str | Path) -> str:
    """工作区路径在数据库里的写法，与 Tag.workspace 一致。

    Args:
        path: 前端给出的工作区路径

    Returns:
        POSIX 形式的路径
    """
    return Path(path).as_posix()


def read_pack(path: Path) -> _Pack:
    """读取一个数据包。

    Args:
        path: 数据包路径

    Returns:
        数据包内容

    Raises:
        OSError: 读不到文件
        PackDamagedError: 内容损坏
        PackVersionError: 由更新版本的应用保存
    """
    raw = pack_format.read_data(path)
    try:
        body = json.loads(zlib.decompress(raw))
        history = tuple(item for item in body["history"] if isinstance(item, str))
        return _Pack(str(body["revision"]), history, float(body["saved_at"]), clean_state(body["state"]))
    except (KeyError, TypeError, ValueError, AttributeError, zlib.error) as exc:
        raise pack_format.PackDamagedError("内容不正确") from exc


class WorkspacePackService:
    """读写各工作区的数据包，并在后台跟随本机的改动保存。

    Attributes:
        on_loaded: 读入别处的改动后调用，参数是工作区路径
        on_attached: 先前没找到的文件出现、把标签还给它之后调用，参数是工作区路径
        on_error: 数据包读不了或写不进去时调用，参数是工作区路径与原因；同一原因只报一次
    """

    def __init__(self) -> None:
        """初始化，不启动线程。"""
        self.on_loaded: Callable[[str], None] | None = None
        self.on_attached: Callable[[str], None] | None = None
        self.on_error: Callable[[str, str], None] | None = None
        # 读写数据包可能要很久（大库、图片多），登记工作区不能等它，所以分成两把锁
        self._lock = threading.Lock()
        self._sync_lock = threading.Lock()
        self._opened: dict[str, set[str]] = {}
        self._ready: set[str] = set()
        self._seen: dict[str, tuple[int, int]] = {}
        self._reported: dict[str, str] = {}
        self._images = pack_images.ImageReferences()
        # 还没读入的数据包，见 pack_state.with_known_names
        self._unread: dict[str, State] = {}
        # 这一轮把标签还给了文件的工作区
        self._attached: set[str] = set()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---------- 打开与关闭 ----------

    def open(self, owner: str, workspaces: Iterable[str]) -> list[str]:
        """登记一个客户端打开的全部工作区，并看哪些有别处改过的数据要读。

        Args:
            owner: 客户端标识；重复登记时替换它原来的那些
            workspaces: 工作区路径

        Returns:
            需要先扫描再读取数据包的工作区，最近保存过的在前：几个工作区共用的维度
            以先读到的为准
        """
        keys = list(dict.fromkeys(workspace_key(path) for path in workspaces))
        unread = {key: self._needs_load(key) for key in keys}
        saved = {key: pack.saved_at if pack is not None else None for key, pack in unread.items()}
        waiting = sorted(((saved_at, key) for key, saved_at in saved.items() if saved_at is not None), reverse=True)
        with self._lock:
            self._opened[owner] = set(keys)
            for key, pack in unread.items():
                self._unread.pop(key, None)
                if pack is not None:
                    self._unread[key] = pack.state
            self._ready -= saved.keys()
            self._ready.update(key for key, saved_at in saved.items() if saved_at is None)
        self._wake.set()
        return [key for _, key in waiting]

    def close(self, owner: str) -> None:
        """客户端断开后不再跟随它的工作区。

        Args:
            owner: 客户端标识
        """
        with self._lock:
            self._opened.pop(owner, None)

    def _needs_load(self, workspace: str) -> _Pack | None:
        """数据包里有没有本机还没读过的内容。

        Args:
            workspace: 工作区根

        Returns:
            需要读取的数据包，不需要时为 None
        """
        with get_session() as session:
            known = session.get(WorkspacePack, workspace)
            pack = self._read(workspace)
            if pack is None:
                return None
            if known is not None and pack.revision in (known.revision, *json.loads(known.history)):
                return None
            return pack

    # ---------- 后台保存 ----------

    def start(self) -> None:
        """启动后台线程。"""
        if self._thread is None:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="workspace-pack", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """停止后台线程，等正在进行的写入结束。"""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=30)
            self._thread = None

    def _run(self) -> None:
        """数据库有改动时，等它停下来再逐个工作区核对、保存。"""
        seen = tag_data_generation()
        first_change: float | None = None
        last_change = 0.0
        while not self._stop.wait(_POLL_SECONDS):
            now = time.monotonic()
            current = tag_data_generation()
            if current != seen or self._wake.is_set():
                self._wake.clear()
                seen, last_change = current, now
                first_change = first_change if first_change is not None else now
            if first_change is None:
                continue
            if now - last_change < _QUIET_SECONDS and now - first_change < _MAX_WAIT_SECONDS:
                continue
            first_change = None
            self.sync_opened()

    def sync_opened(self) -> None:
        """核对全部已打开、且可以读写数据包的工作区。"""
        with self._lock:
            workspaces = sorted(set().union(*self._opened.values()) & self._ready) if self._opened else []
        for workspace in workspaces:
            if self._stop.is_set():
                return
            self.sync(workspace)

    # ---------- 读取与保存 ----------

    def sync(self, workspace: str) -> bool:
        """让一个工作区的数据库与数据包一致：先读入别处的改动，再写出本机的改动。

        首次读取前要先扫描工作区，文件入了库才找得到标签该加给谁；没找到的先留着，
        文件出现后再加。

        Args:
            workspace: 工作区路径

        Returns:
            读入了别处的改动时为 True
        """
        workspace = workspace_key(workspace)
        loaded = False
        with self._sync_lock:
            try:
                if not Path(workspace).is_dir():
                    return False
            except OSError as exc:
                # 网络盘断开时系统报的错五花八门，都按「不在」处理
                logger.info("[pack] workspace not available %s: %s", workspace, exc)
                return False
            try:
                loaded = self._sync(workspace)
                with self._lock:
                    self._ready.add(workspace)
                self._reported.pop(workspace, None)
            except pack_format.PackVersionError:
                self._report(workspace, "标签数据由更新版本的 TagHive 保存。请升级后再打开；在此之前，本机的改动不会存进这个工作区。")
            except OSError as exc:
                self._report(workspace, f"标签数据没能存进工作区：{_reason(exc)}。标签仍保存在本机。")
            except Exception:
                logger.exception("[pack] sync failed: %s", workspace)
                self._report(workspace, "标签数据没能存进工作区，详情见日志。标签仍保存在本机。")
            attached = workspace in self._attached
            self._attached.discard(workspace)
        if loaded and self.on_loaded is not None:
            self.on_loaded(workspace)
        elif attached and self.on_attached is not None:
            self.on_attached(workspace)
        return loaded

    def _report(self, workspace: str, message: str) -> None:
        """报告一次问题，同一工作区同样的问题不重复报。

        Args:
            workspace: 工作区根
            message: 给用户看的说明
        """
        logger.warning("[pack] %s: %s", workspace, message)
        if self._reported.get(workspace) != message:
            self._reported[workspace] = message
            if self.on_error is not None:
                self.on_error(workspace, message)

    def _read(self, workspace: str) -> _Pack | None:
        """读取工作区的数据包，读不了时报告。

        Args:
            workspace: 工作区根

        Returns:
            数据包；没有、损坏或读不了时为 None
        """
        try:
            return read_pack(Path(workspace) / PACK_FILE)
        except (OSError, pack_format.PackError):
            # 同步时会再读一次并报告原因
            return None

    def _sync(self, workspace: str) -> bool:
        """sync 的主体，调用方已持有锁。

        Args:
            workspace: 工作区根

        Returns:
            读入了别处的改动时为 True

        Raises:
            OSError: 数据包读不了或写不进去
            PackVersionError: 数据包由更新版本的应用保存
        """
        target = Path(workspace) / PACK_FILE
        with get_session() as session:
            repo = Repo(session)
            _keep_lost(session, workspace, self._images)
            self._images.prepare(session, workspace)
            loaded = saved = False
            while not saved:
                changed, outdated = self._read_changes(repo, workspace, target)
                loaded = loaded or changed
                saved = self._save(repo, workspace, target, outdated)
        return loaded

    def _read_changes(self, repo: Repo, workspace: str, target: Path) -> tuple[bool, bool]:
        """数据包被别处改过时读进来。

        Args:
            repo: 数据访问层
            workspace: 工作区根
            target: 数据包路径

        Returns:
            (读入了别处的改动, 数据包不在或比本机旧)

        Raises:
            OSError: 数据包读不了
            PackVersionError: 数据包由更新版本的应用保存
        """
        stamp = pack_format.file_stamp(target)
        if stamp is None:
            self._seen.pop(workspace, None)
            return False, True
        known = repo.session.get(WorkspacePack, workspace)
        if known is not None and self._seen.get(workspace) == stamp:
            return False, False
        try:
            pack = read_pack(target)
        except pack_format.PackDamagedError as exc:
            # 改名留着，不直接覆盖：也许还能从备份或另一台机器补回来
            aside = target.with_name(f".taghive.damaged-{int(time.time())}{PACK_SUFFIX}")
            target.rename(aside)
            self._seen.pop(workspace, None)
            self._report(workspace, f"标签数据文件已损坏（{exc}），已改名为 {aside.name}，改用本机的标签数据。")
            return False, True
        changed = outdated = False
        if known is None or pack.revision not in (known.revision, *json.loads(known.history)):
            self._load(repo, workspace, target, known, pack)
            changed = True
        elif pack.revision != known.revision:
            # 旧备份被放了回来：本机的更新，补上本机没有的文件记录后重写一份
            self._recover(repo, workspace, target, known, pack)
            outdated = True
        self._seen[workspace] = stamp
        return changed, outdated

    def _load(self, repo: Repo, workspace: str, target: Path, known: WorkspacePack | None, pack: _Pack) -> None:
        """把数据包里别处的改动合并进数据库。

        Args:
            repo: 数据访问层
            workspace: 工作区根
            target: 数据包路径
            known: 上次一致时的状态，第一次读取时为 None
            pack: 数据包
        """
        started = time.monotonic()
        # 先取图片：图多时要几分钟，不能一直占着写锁
        missing = pack_images.restore_images(target, pack_images.collect_references(pack.state))
        session = repo.session
        base: State | None = None
        history = list(pack.history)
        if known is not None:
            if known.revision in pack.history:
                base, _ = _base_of(session, known)
            history += [known.revision, *json.loads(known.history)]

        with self._lock:
            self._unread.pop(workspace, None)
            news = list(self._unread.values())
        incoming, started_at = pack.state, time.time()
        since = known.at if known is not None and base is not None else 0.0

        def merge() -> tuple[LocalState, MergeResult]:
            """读出本机现状，算出合并结果。"""
            local = build_state(session, workspace, self._images, base, full=True, known=incoming)
            named = replace(local, state=with_known_names(local.state, news))
            return local, merge_states(base, named, incoming, pack.saved_at)

        try:
            adopted, ignored = adopt_global_tags(session, workspace, pack.state)
            if adopted:
                session.commit()
            if ignored:
                incoming = {**incoming, "tags": {uid: tag for uid, tag in incoming["tags"].items() if uid not in ignored}}
            # 大库算一遍要好几秒：先算好再占写锁，占到以后数据库没被别人动过就直接写
            version = _data_version(session)
            local, merged = merge()
            _lock_for_write(session)
            if _data_version(session) != version:
                session.expire_all()
                local, merged = merge()
            apply_merge(repo, workspace, local, merged, since)
            _keep_gone(session, workspace, pack.state["gone"])
            _remember(session, workspace, pack.revision, history, pack.state, started_at)
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            repo.clear_all_caches()
        logger.info(
            "[pack] loaded %s: %d tags, %d files, %d libraries, %d images missing, %.1fs",
            workspace, len(pack.state["tags"]), len(pack.state["files"]), len(pack.state["libraries"]),
            missing, time.monotonic() - started,
        )

    def _recover(self, repo: Repo, workspace: str, target: Path, known: WorkspacePack, pack: _Pack) -> None:
        """从旧数据包里找回本机没有任何记载的文件记录。

        同一个盘符先后接过两块盘时，换回来的那块看上去也像「旧备份」，而本机早已没有它的记录。

        Args:
            repo: 数据访问层
            workspace: 工作区根
            target: 数据包路径
            known: 上次一致时的状态
            pack: 旧数据包
        """
        session = repo.session
        base, _ = _base_of(session, known)
        local = build_state(session, workspace, self._images, base)
        found = {
            path: {"missing": time.time(), **record} for path, record in pack.state["files"].items()
            if path not in local.state["files"] and path not in base["files"] and has_data(record)
        }
        if not found:
            return
        pack_images.restore_images(target, pack_images.collect_references({**pack.state, "files": found}))
        rest = {path: record for path, record in pack.state["files"].items() if path not in found}
        try:
            _lock_for_write(session)
            local = build_state(session, workspace, self._images, base, full=True)
            # 其余部分以旧数据包自己为基准：等于它什么都没改过，全部以本机为准
            merged = merge_states({**pack.state, "files": rest}, local, {**pack.state, "files": {**rest, **found}})
            apply_merge(repo, workspace, local, merged, 0.0)
            session.commit()
        except BaseException:
            session.rollback()
            raise
        finally:
            repo.clear_all_caches()

    def _save(self, repo: Repo, workspace: str, target: Path, outdated: bool) -> bool:
        """本机的数据与上次一致时不同就写进数据包。

        Args:
            repo: 数据访问层
            workspace: 工作区根
            target: 数据包路径
            outdated: 数据包不在或比本机旧，内容没变也要写

        Returns:
            已经一致时为 True；准备写的时候数据包又被别的机器改过为 False，要先读入再来

        Raises:
            OSError: 写入失败
        """
        session = repo.session
        known = session.get(WorkspacePack, workspace)
        base, outdated_tags = _base_of(session, known) if known is not None else (None, False)
        started_at = time.time()
        moves = _read_moves(session, workspace)
        local = build_state(session, workspace, self._images, base)
        if local.pending and self._attach_pending(repo, workspace, local, base, known.at if known is not None else 0.0):
            moves = _read_moves(session, workspace)
            local = build_state(session, workspace, self._images, base)
        state = local.state
        if known is None and is_empty(state):
            return True  # 没有标签数据的工作区不建数据包
        # 只是标签换了标识也要重写，别的机器才跟得上
        if not outdated and base is not None and not outdated_tags and same_content(state, base):
            _forget_moves(session, workspace, moves)
            return True

        state["gone"] = read_gone(session, workspace)
        images = pack_images.by_digest(pack_images.collect_references(state))
        revision = uuid.uuid4().hex[:16]
        history = [known.revision, *json.loads(known.history)][:HISTORY_LIMIT] if known is not None else []
        body = zlib.compress(dump({
            "revision": revision, "history": history, "saved_at": time.time(), "state": state,
        }), 6)
        if not pack_format.save(
            target, body, images, lambda digest: self._images.content(images[digest]), self._seen.get(workspace),
        ):
            return False
        _remember(session, workspace, revision, history, state, started_at)
        _forget_moves(session, workspace, moves)
        session.commit()
        stamp = pack_format.file_stamp(target)
        if stamp is not None:
            self._seen[workspace] = stamp
        logger.info("[pack] saved %s: %d tags, %d files", workspace, len(state["tags"]), len(state["files"]))
        return True

    def _attach_pending(
        self, repo: Repo, workspace: str, local: LocalState, base: State | None, since: float
    ) -> bool:
        """给先前没找到文件的记录再找一次文件。

        Args:
            repo: 数据访问层
            workspace: 工作区根
            local: 本机的工作区数据
            base: 上次一致时的内容
            since: 上次核对的时间

        Returns:
            有记录找到了文件、写进了数据库时为 True
        """
        session = repo.session

        def lock() -> LocalState:
            """准备写入：补上图片，占住写锁，重新读出现状。"""
            # 这些记录还没写进数据库时，它们的图片在本机没有被引用，可能已被启动清扫删掉
            pack_images.restore_images(Path(workspace) / PACK_FILE, pack_images.collect_references(local.state))
            _lock_for_write(session)
            return build_state(session, workspace, self._images, base)

        try:
            if not attach_pending(repo, workspace, local, since, lock):
                session.rollback()
                return False
            session.commit()
        except BaseException:
            session.rollback()
            raise
        repo.clear_all_caches()
        self._attached.add(workspace)
        return True


def _reason(exc: OSError) -> str:
    """磁盘错误给用户看的说法。

    Args:
        exc: 读写数据包时的异常

    Returns:
        一句话原因
    """
    if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS, errno.EDEADLK):
        return "没有写入权限，或文件正被其他程序占用"
    if exc.errno == errno.ENOSPC:
        return "磁盘空间不足"
    return exc.strerror or str(exc)


def _lock_for_write(session: Session) -> None:
    """先占住写锁再读：合并要读出现状、算出结果、再写回，中间不能被别的写入插进来。

    Args:
        session: 数据库会话
    """
    session.execute(update(WorkspacePack).where(WorkspacePack.workspace == "").values(revision=""))


def _data_version(session: Session) -> int:
    """数据库的版本，别的连接提交过改动就会变。只能与同一个会话里先前读到的比。

    Args:
        session: 数据库会话

    Returns:
        版本号
    """
    return session.execute(text("PRAGMA data_version")).scalar_one()


def _base_of(session: Session, known: WorkspacePack) -> tuple[State, bool]:
    """上次一致时的内容，其中已并进别的标签的换成现在的标识。

    Args:
        session: 数据库会话
        known: 同步状态

    Returns:
        (内容, 有没有换过标识)
    """
    base = json.loads(zlib.decompress(known.base))
    aliases = tag_aliases(session, str(known.workspace))
    return relabel(base, aliases), not aliases.keys().isdisjoint(base["tags"])


def _read_moves(session: Session, workspace: str) -> list[tuple[str, str]]:
    """还没写进数据包的文件挪动。

    Args:
        session: 数据库会话
        workspace: 工作区根

    Returns:
        (原路径, 新路径)
    """
    return [tuple(row) for row in session.execute(
        select(WorkspacePackMove.old_path, WorkspacePackMove.new_path).where(WorkspacePackMove.workspace == workspace)
    )]


def _forget_moves(session: Session, workspace: str, moves: list[tuple[str, str]]) -> None:
    """去掉已经写进数据包、或与标签数据无关的挪动记录。会提交事务。

    Args:
        session: 数据库会话
        workspace: 工作区根
        moves: 刚才读到的那些；期间又挪过的不动
    """
    if moves:
        session.connection().execute(
            delete(WorkspacePackMove).where(
                WorkspacePackMove.workspace == workspace, WorkspacePackMove.old_path == bindparam("old"),
                WorkspacePackMove.new_path == bindparam("new"),
            ), [{"old": old, "new": new} for old, new in moves],
        )
        session.commit()


def _keep_gone(session: Session, workspace: str, gone: dict[str, dict[str, Any]]) -> None:
    """记下别的机器删掉、合并标签的时间与去向。不提交事务。

    Args:
        session: 数据库会话
        workspace: 正在读入的工作区
        gone: 数据包里的记录
    """
    session.flush()
    live = set(session.execute(select(Tag.uid, Tag.workspace)).tuples())
    live_anywhere = {uid for uid, _ in live}
    known = {(uid, scope): into for uid, scope, into in session.execute(
        select(DeletedTag.uid, DeletedTag.workspace, DeletedTag.into)
    )}
    rows = []
    for uid, item in gone.items():
        scope = "" if item.get("global") else workspace
        if uid not in live_anywhere if not scope else (uid, workspace) not in live and (uid, None) not in live:
            rows.append({"uid": uid, "workspace": scope, "at": item["at"], "into": item.get("into") or known.get((uid, scope))})
    if rows:
        session.execute(insert(DeletedTag).prefix_with("OR REPLACE"), rows)


def _keep_lost(session: Session, workspace: str, images: pack_images.ImageReferences) -> None:
    """文件从索引里消失后，把它当时的标签与媒体信息留下来，等文件回来。

    Args:
        session: 数据库会话
        workspace: 工作区根
        images: 图片引用的换算
    """
    lost = session.execute(
        select(WorkspacePackLost).where(WorkspacePackLost.workspace == workspace)
        .execution_options(populate_existing=True)
    ).scalars().all()
    if not lost:
        return
    known = session.get(WorkspacePack, workspace)
    base = _base_of(session, known)[0] if known is not None else empty_state()
    files = base["files"]
    aliases = tag_aliases(session, workspace)
    kept = []
    for row in lost:
        details = json.loads(row.details)
        tags = {aliases.get(uid, uid) for uid in details["tags"]}
        record = file_record(workspace, images, files.get(row.rel_path), row.size, row.mtime, tags, details)
        if has_data(record):
            kept.append({
                "workspace": workspace, "rel_path": row.rel_path,
                "record": json.dumps({**record, "missing": row.at}, ensure_ascii=False),
                "movable": not row.by_user,
            })
    if kept:
        session.execute(insert(WorkspacePackPending).prefix_with("OR REPLACE"), kept)
    # 处理期间可能又有文件消失，只删刚才读到的那些
    session.connection().execute(
        delete(WorkspacePackLost).where(
            WorkspacePackLost.workspace == workspace, WorkspacePackLost.rel_path == bindparam("path"),
            WorkspacePackLost.details == bindparam("seen"),
        ), [{"path": row.rel_path, "seen": row.details} for row in lost],
    )
    session.commit()


def _remember(
    session: Session, workspace: str, revision: str, history: Iterable[str], state: dict[str, Any], at: float
) -> None:
    """记下本机与数据包一致时的内容。不提交事务。

    Args:
        session: 数据库会话
        workspace: 工作区根
        revision: 数据包的版本标识
        history: 更早的版本标识，新的在前
        state: 数据包里的内容
        at: 核对的时间，取开始读数据库之前的
    """
    session.merge(WorkspacePack(
        workspace=workspace,
        revision=revision,
        history=json.dumps(list(dict.fromkeys(history))[:HISTORY_LIMIT]),
        base=zlib.compress(dump(state), 6),
        at=at,
    ))


_service: WorkspacePackService | None = None


def get_pack_service() -> WorkspacePackService:
    """取全局的数据包服务。

    Returns:
        进程内唯一的实例
    """
    global _service
    if _service is None:
        _service = WorkspacePackService()
    return _service
