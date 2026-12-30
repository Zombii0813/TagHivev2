"""把合并后的工作区数据写进数据库

只改与本机不同的部分。不提交事务，由调用方负责；中途出错整体回滚。
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timezone
from itertools import takewhile
from typing import Any, Callable, Container, Iterable, Mapping

from sqlalchemy import delete, insert, select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from ..db.models import (
    File, FileTag, FolderCover, MediaLibrary, MediaLibraryFacet, MediaMeta, MediaStill, Tag, TagOrder,
    WorkspacePackMove, WorkspacePackPending,
)
from ..db.repo import COVER_MODE_FILE_TYPES, COVER_MODE_THUMBNAIL, Repo
from ..utils.paths import is_within, outermost_roots, path_prefix
from . import pack_images
from .pack_state import (
    LocalState, MergeResult, State, exclusive_values, has_data, merge_order, read_order, relabel, same_identity,
    settle_exclusive,
)

logger = logging.getLogger(__name__)

_BATCH = 500
# 文件被挪走时，新位置入库可能比旧位置消失早一点登记；入库时间也比写进数据库早一点
_CLOCK_SLACK_SECONDS = 30
_EMPTY_FILE: dict[str, Any] = {"size": 0, "mtime": None, "tags": []}


def cover_path(cover: Mapping[str, str] | None, workspace: str) -> str | None:
    """封面记录在本机的路径。

    图片暂时不在也照样返回：路径由内容哈希决定，图片补齐后就能显示。

    Args:
        cover: 封面记录
        workspace: 工作区根（POSIX 形式）

    Returns:
        POSIX 路径；没有封面，或是「用视频自身截图」时为 None
    """
    if not cover:
        return None
    if "image" in cover:
        return pack_images.local_path(cover["image"]).as_posix()
    return f"{workspace.rstrip('/')}/{cover['file']}" if "file" in cover else None


class _FileIndex:
    """工作区里已入库的文件，用来给数据包里的记录找到本机的文件。"""

    def __init__(self, repo: Repo, workspace: str, since: float) -> None:
        """读出工作区的全部文件。

        Args:
            repo: 数据访问层
            workspace: 工作区根
            since: 上次核对的时间；没有可比的基准时为 0
        """
        self._since = since - _CLOCK_SLACK_SECONDS
        skip = len(workspace.rstrip("/")) + 1
        self.types: dict[int, str] = {}
        self.paths: dict[int, str] = {}
        self._by_path: dict[str, int] = {}
        self._by_folded: dict[str, int] = {}
        self._details: dict[int, tuple[int, float | None, float]] = {}
        self._by_name: dict[tuple[str, int], list[int]] = defaultdict(list)
        for file_id, path, name, size, mtime, kind, added_at in repo.session.execute(
            select(File.id, File.path, File.name, File.size, File.modified_at, File.type, File.created_at)
            .where(path_prefix(File.path, workspace))
        ):
            self.types[file_id] = kind
            self.paths[file_id] = path[skip:]
            self._by_path[path[skip:]] = file_id
            self._by_folded[path[skip:].casefold()] = file_id
            self._by_name[(name, int(size or 0))].append(file_id)
            added = added_at.replace(tzinfo=timezone.utc).timestamp() if added_at is not None else 0.0
            self._details[file_id] = (int(size or 0), mtime, added)

    def at(self, rel_path: str) -> int | None:
        """按路径找文件。

        Args:
            rel_path: 相对工作区根的路径

        Returns:
            文件 ID；没有时为 None
        """
        return self._by_path.get(rel_path) or self._by_folded.get(rel_path.casefold())

    def _is_same(self, file_id: int, record: Mapping[str, Any]) -> bool:
        """大小与修改时间是否都对得上。

        Args:
            file_id: 本机的文件
            record: 文件记录

        Returns:
            对得上时为 True
        """
        size, mtime, _ = self._details[file_id]
        return same_identity(record, size, mtime)

    def locate(
        self, records: Mapping[str, Mapping[str, Any]], movable: Container[str], taken: Container[int]
    ) -> dict[str, int]:
        """给一批记录找本机的文件：先看原路径，再找文件名、大小、修改时间都相同的那个。

        别处可能本来就有一份相同的文件，所以到别处去认时，只认上次核对以后（或记录里的文件消失
        前后）才入库的。文件已经不在了的记录（带 missing）更严：原路径上可能是后来的另一个同名
        文件，要大小、时间都对得上；只有从本机的应用外消失的才到别处去认。

        Args:
            records: 相对路径 → 文件记录
            movable: 其中从本机的应用外消失的，见 LocalState.movable
            taken: 已经有自己的记录的文件。只有从本机消失的可以并过去：挪过去以后可能马上又加了标签

        Returns:
            相对路径 → 文件 ID，按原路径找到的在前；找不到的不在结果里
        """
        found: dict[str, int] = {}
        for path, record in records.items():
            file_id = self.at(path)
            if file_id is not None and ("missing" not in record or self._is_same(file_id, record)):
                found[path] = file_id
        claimed = set(found.values())
        elsewhere: dict[int, list[str]] = defaultdict(list)
        for path, record in records.items():
            missing = record.get("missing")
            if path in found or not has_data(record) or (missing is not None and path not in movable):
                continue
            after = self._since if missing is None else min(self._since, missing - _CLOCK_SLACK_SECONDS)
            candidates = [
                file_id for file_id in self._by_name.get((path.rsplit("/", 1)[-1], record["size"]), ())
                if self._is_same(file_id, record) and self._details[file_id][2] >= after
                and (missing is not None or (file_id not in claimed and file_id not in taken))
            ]
            chosen = self._closest(path, candidates)
            if chosen is not None:
                elsewhere[chosen].append(path)
        found.update({paths[0]: file_id for file_id, paths in elsewhere.items() if len(paths) == 1})
        return found

    def _closest(self, path: str, candidates: list[int]) -> int | None:
        """有几个候选时，取路径末尾几层目录相同得最多的：上层目录改名后，里面的相对位置不变。

        Args:
            path: 原路径
            candidates: 候选文件

        Returns:
            文件 ID；没有候选，或分不出时为 None
        """
        def shared(file_id: int) -> int:
            """末尾有几段相同。"""
            pairs = zip(reversed(path.split("/")), reversed(self.paths[file_id].split("/")))
            return sum(1 for _ in takewhile(lambda pair: pair[0] == pair[1], pairs))

        ranked = sorted(candidates, key=shared, reverse=True)
        if len(ranked) > 1 and shared(ranked[0]) == shared(ranked[1]):
            return None
        return ranked[0] if ranked else None


@dataclass
class _FileChange:
    """一个文件要写入的改动

    Attributes:
        before: 本机现在的记录
        after: 写入后应有的记录
    """

    before: Mapping[str, Any]
    after: Mapping[str, Any]


@dataclass
class _Writer:
    """一次写入共用的东西

    Attributes:
        repo: 数据访问层
        workspace: 工作区根
        tags: uid → 标签行
        files: 工作区的文件
        changes: 文件 ID → 改动
    """

    repo: Repo
    workspace: str
    tags: dict[str, Tag]
    files: _FileIndex
    changes: dict[int, _FileChange] = field(default_factory=dict)

    def write_files(self) -> None:
        """写入全部文件改动：标签、片名、年份、封面、照片。"""
        self._write_tags()
        session = self.repo.session
        existing_meta: set[int] = set()
        ids = list(self.changes)
        for start in range(0, len(ids), _BATCH):
            existing_meta.update(session.execute(
                select(MediaMeta.file_id).where(MediaMeta.file_id.in_(ids[start:start + _BATCH]))
            ).scalars())
        new_rows: list[dict[str, Any]] = []
        still_rows: list[dict[str, Any]] = []
        for file_id, change in self.changes.items():
            fields = self._meta_fields(file_id, change)
            if fields and file_id in existing_meta:
                self.repo.set_media_meta(file_id, fields)
            elif any(value is not None for value in fields.values()):
                # 大批新文件逐个写要几分钟；封面记录只有一种写法，两列天然互斥
                row = {"title": None, "year": None, "cover_path": None, "cover_mode": None}
                new_rows.append({"file_id": file_id, **row, **fields})
            stills = change.after.get("stills", [])
            if stills != change.before.get("stills", []):
                session.execute(delete(MediaStill).where(MediaStill.file_id == file_id))
                still_rows.extend(
                    {"file_id": file_id, "path": pack_images.local_path(still).as_posix(), "position": position}
                    for position, still in enumerate(stills)
                )
        if new_rows:
            session.execute(insert(MediaMeta), new_rows)
        if still_rows:
            session.execute(insert(MediaStill), still_rows)

    def _meta_fields(self, file_id: int, change: _FileChange) -> dict[str, Any]:
        """这个文件要改的媒体信息。

        Args:
            file_id: 文件 ID
            change: 改动

        Returns:
            要写的字段，没有变化时为空
        """
        before, after = change.before, change.after
        fields = {key: after.get(key) for key in ("title", "year") if after.get(key) != before.get(key)}
        cover = after.get("cover")
        if cover != before.get("cover"):
            if cover and "mode" in cover and self.files.types.get(file_id) in COVER_MODE_FILE_TYPES:
                fields.update(cover_path=None, cover_mode=COVER_MODE_THUMBNAIL)
            else:
                fields.update(cover_path=cover_path(cover, self.workspace), cover_mode=None)
        return fields

    def _write_tags(self) -> None:
        """写入文件与标签的关联。"""
        added: list[tuple[int, int]] = []
        removed: dict[str, list[int]] = defaultdict(list)
        for file_id, change in self.changes.items():
            before, after = set(change.before["tags"]), set(change.after["tags"])
            added.extend((file_id, int(self.tags[uid].id)) for uid in after - before if uid in self.tags)
            for uid in before - after:
                removed[uid].append(file_id)
        for uid, file_ids in removed.items():
            if uid not in self.tags:
                continue
            for start in range(0, len(file_ids), _BATCH):
                self.repo.detach_tag_from_files(file_ids[start:start + _BATCH], int(self.tags[uid].id))
        self.repo.attach_tag_pairs(added)


def apply_merge(repo: Repo, workspace: str, local: LocalState, merged: MergeResult, since: float) -> None:
    """把合并结果写进数据库。

    Args:
        repo: 数据访问层
        workspace: 工作区根（POSIX 形式）
        local: 合并时用的本机数据（build_state 以 full 读出的）
        merged: 合并结果
        since: 上次核对的时间；没有可比的基准时为 0
    """
    session, state = repo.session, merged.state
    tags = _tag_rows(repo, local)
    _relabel_tags(repo, workspace, tags, merged.tag_uids)
    before = relabel(local.state, merged.tag_uids)
    _write_tag_rows(repo, workspace, tags, before["tags"], state["tags"])

    writer = _Writer(repo, workspace, tags, _FileIndex(repo, workspace, since))
    _collect_file_changes(writer, local, before["files"], state["files"], local.movable - merged.stay)
    writer.write_files()
    session.flush()

    _write_libraries(repo, workspace, local, merged, tags)
    _write_folder_covers(repo, workspace, before["folders"], state["folders"])
    _delete_tags(repo, tags, set(state["tags"]))
    if before["order"] != state["order"]:
        _write_order(repo, workspace, state)
    session.flush()


def adopt_global_tags(session: Session, workspace: str, pack: State) -> tuple[bool, set[str]]:
    """数据包里的全局标签，本机却归在某个工作区时，先对上。不提交事务。

    归在正在读的工作区、又另有一个同标识的全局标签的，合成一个。只归在别的工作区的，要么是另一台
    机器把它改成了全局的、只是那个工作区的数据包还没读到，要么是本机刚把它挪了进去、这份数据包
    还是旧的：数据包里改得更晚，或这里确实用着它时才改成全局的，否则以本机为准。

    Args:
        session: 数据库会话
        workspace: 正在读入的工作区
        pack: 数据包里的内容

    Returns:
        (有没有改动, 数据包里不必理会的标签)
    """
    records = {uid: tag for uid, tag in pack["tags"].items() if tag.get("global")}
    rows = session.execute(select(Tag).order_by(Tag.id)).scalars().all()
    owners: dict[str, dict[str | None, Tag]] = defaultdict(dict)
    for tag in rows:
        if tag.uid in records:
            owners[tag.uid].setdefault(tag.workspace, tag)
    joined = [(group[workspace], group[None]) for group in owners.values() if workspace in group and None in group]
    # 从工作区复制出来的副本里也会有同标识的标签，只取最早的那个
    strays = {
        uid: next(iter(group.values())) for uid, group in owners.items() if workspace not in group and None not in group
    }
    wanted = _wanted_tags(pack, records, strays) if strays else set()
    chosen = {int(tag.id): tag for tag in (*(own for own, _ in joined), *(strays[uid] for uid in strays.keys() & wanted))}
    ignored = {uid for uid in strays if uid not in wanted}
    for uid in records:
        if uid not in owners and ignored.intersection(_lineage(records, uid)):
            ignored.add(uid)
    if not chosen:
        return False, ignored
    # 子标签与父标签同属一个作用域，跟着改
    children: dict[int | None, list[Tag]] = defaultdict(list)
    for tag in rows:
        children[tag.parent_id].append(tag)
    level = list(chosen)
    while level:
        level = [
            int(tag.id) for parent in level for tag in children[parent]
            if tag.workspace is not None and chosen.setdefault(int(tag.id), tag) is tag
        ]
    for tag in chosen.values():
        if tag.parent_id is not None and tag.parent_id not in chosen and tag.parent.workspace is not None:
            tag.parent_id = None
    for tag in chosen.values():
        tag.workspace = None
        flag_modified(tag, "changed_at")
    session.flush()
    for own, shared in joined:
        _join_rows(session, own, shared)
    session.expire_all()
    return True, ignored


def _lineage(records: Mapping[str, Any], uid: str) -> list[str]:
    """一个标签连同它的全部祖先，从自己到顶级。

    Args:
        records: 标签记录
        uid: 标签

    Returns:
        只含 records 里有的 uid
    """
    trail: list[str] = []
    current: str | None = uid
    while current in records and current not in trail:
        trail.append(current)
        current = records[current].get("parent")
    return trail


def _wanted_tags(pack: State, records: Mapping[str, Any], strays: Mapping[str, Tag]) -> set[str]:
    """数据包里用着的、或改得比本机晚的标签，连同祖先。

    Args:
        pack: 数据包里的内容
        records: 其中的全局标签
        strays: 本机归在别的工作区的那些：uid → 标签行

    Returns:
        标签 uid
    """
    used = {uid for item in pack["files"].values() for uid in item["tags"]}
    used.update(uid for library in pack["libraries"].values() for uid in library["facets"])
    wanted: set[str] = set()
    for uid, record in records.items():
        trail = _lineage(records, uid)
        # 本机没有的子标签，与它上面最近的那个比先后
        nearest = next((strays[item] for item in trail if item in strays), None)
        if uid in used or (nearest is not None and record["at"] > nearest.changed_at):
            wanted.update(trail)
    return wanted


def _join_rows(session: Session, source: Tag, target: Tag) -> None:
    """把一个标签的文件关联、子标签、媒体库维度转给另一个，然后删掉它。

    Args:
        session: 数据库会话
        source: 要去掉的标签
        target: 留下的标签
    """
    for table, owner in ((FileTag, FileTag.file_id), (MediaLibraryFacet, MediaLibraryFacet.library_id)):
        present = select(owner).where(table.tag_id == target.id)
        session.execute(
            update(table).where(table.tag_id == source.id, owner.not_in(present))
            .values(tag_id=target.id).execution_options(synchronize_session=False)
        )
    session.execute(
        update(Tag).where(Tag.parent_id == source.id).values(parent_id=target.id, changed_at=Tag.changed_at)
        .execution_options(synchronize_session=False)
    )
    session.execute(delete(FileTag).where(FileTag.tag_id == source.id).execution_options(synchronize_session=False))
    session.execute(delete(Tag).where(Tag.id == source.id).execution_options(synchronize_session=False))


def _tag_rows(repo: Repo, local: LocalState) -> dict[str, Tag]:
    """取出一份工作区数据里各标签对应的行。

    Args:
        repo: 数据访问层
        local: 本机的工作区数据

    Returns:
        uid → 标签行
    """
    rows = {int(tag.id): tag for tag in repo.session.execute(select(Tag)).scalars()}
    return {uid: rows[tag_id] for uid, tag_id in local.tag_ids.items()}


def _relabel_tags(repo: Repo, workspace: str, tags: dict[str, Tag], renamed: Mapping[str, str]) -> None:
    """给合并时换了标识的标签改 uid；换成的那个本机也有时把两行合成一行。

    Args:
        repo: 数据访问层
        workspace: 工作区根
        tags: uid → 标签行，就地修改
        renamed: 原 uid → 新 uid
    """
    session = repo.session
    shared: dict[str, str] = {}
    for old, new in renamed.items():
        source = tags.pop(old, None)
        if source is None:
            continue
        scope = source.workspace
        if scope is None:
            shared[old] = new
        if new not in tags:
            source.uid = new
            flag_modified(source, "changed_at")
            tags[new] = source
            repo.note_merged_tag(old, new, scope)
            continue
        target = tags[new]
        session.flush()
        linked = select(FileTag.file_id).where(FileTag.tag_id == target.id)
        session.execute(
            update(FileTag).where(FileTag.tag_id == source.id, FileTag.file_id.not_in(linked))
            .values(tag_id=target.id).execution_options(synchronize_session=False)
        )
        session.execute(
            update(Tag).where(Tag.parent_id == source.id).values(parent_id=target.id, changed_at=Tag.changed_at)
            .execution_options(synchronize_session="fetch")
        )
        repo.delete_tag(int(source.id))
        repo.note_merged_tag(old, new, scope)
    if renamed:
        for row in session.execute(select(TagOrder)).scalars():
            changes = renamed if row.workspace == workspace else shared
            row.tag_uids = json.dumps(list(dict.fromkeys(changes.get(uid, uid) for uid in json.loads(row.tag_uids))))
    session.flush()


def _write_tag_rows(
    repo: Repo, workspace: str, tags: dict[str, Tag], before: Mapping[str, Any], after: Mapping[str, Any]
) -> None:
    """新建或修改标签。

    Args:
        repo: 数据访问层
        workspace: 工作区根
        tags: uid → 标签行，新建的就地加进去
        before: 本机的标签记录
        after: 合并后的标签记录，父标签在前
    """
    session = repo.session
    fresh: list[str] = []

    def fill(uid: str) -> None:
        """按记录设置一个标签的各列；父标签必须已有 ID。"""
        tag, record, old = tags[uid], after[uid], before.get(uid, {})
        parent = record.get("parent")
        tag.name = record["name"]
        tag.color, tag.icon, tag.description = (record.get(key) for key in ("color", "icon", "description"))
        tag.parent_id = int(tags[parent].id) if parent is not None else None
        tag.workspace = None if record.get("global") else workspace
        tag.facet_kind = record.get("facet_kind")
        tag.facet_multi = record.get("facet_multi") is not False
        if record.get("cover") != old.get("cover"):
            tag.cover_path = cover_path(record.get("cover"), workspace)
        tag.changed_at = record["at"]
        flag_modified(tag, "changed_at")

    def flush_fresh() -> None:
        """写入攒着的一批新标签，拿到它们的 ID。"""
        session.add_all([tags[uid] for uid in fresh])
        session.flush()
        fresh.clear()

    for uid, record in after.items():
        if uid in tags and record == before.get(uid):
            continue
        if record.get("parent") in fresh:
            flush_fresh()
        is_new = uid not in tags
        if is_new:
            tags[uid] = Tag(uid=uid)
        fill(uid)
        if is_new:
            fresh.append(uid)
    flush_fresh()
    repo.clear_search_cache()


def _collect_file_changes(
    writer: _Writer, local: LocalState, before: Mapping[str, Any], after: Mapping[str, Any], movable: set[str]
) -> None:
    """找出有变化的文件记录各对应本机哪个文件；还没有对应文件的先留着。

    Args:
        writer: 写入上下文，改动记进它的 changes
        local: 合并时用的本机数据
        before: 本机的文件记录
        after: 合并后的文件记录
        movable: 文件是从本机的应用外消失、可以到别处去认的那些
    """
    session = writer.repo.session
    changed = {path: record for path, record in after.items() if record != before.get(path) or path in local.pending}
    path_of = {file_id: path for path, file_id in local.file_ids.items()}
    taken = {
        file_id for path, record in after.items()
        if has_data(record) and (file_id := local.file_ids.get(path) or writer.files.at(path)) is not None
    }
    found = writer.files.locate(changed, movable, taken)
    waiting = {path: record for path, record in changed.items() if path not in found and has_data(record)}
    places = exclusive_values(_records_of(writer.tags))
    for path, file_id in found.items():
        record, own_path = changed[path], path_of.get(file_id)
        if file_id in writer.changes or own_path not in (None, path):
            # 文件挪了位置，新位置上另有标签：两边都留
            change = writer.changes.get(file_id)
            current = change.after if change is not None else after.get(own_path, _EMPTY_FILE)
            record = _combine(current, record, places)
        writer.changes[file_id] = _FileChange(before[own_path] if own_path is not None else _EMPTY_FILE, record)
        _note_move(session, writer, path, file_id)
    _replace_pending(session, writer.workspace, waiting, movable)


def _note_move(session: Session, writer: _Writer, path: str, file_id: int) -> None:
    """记录在别的位置找到了文件：记下挪到了哪里，写进数据包。

    Args:
        session: 数据库会话
        writer: 写入上下文
        path: 记录里的路径
        file_id: 找到的文件
    """
    current = writer.files.paths[file_id]
    if current.casefold() != path.casefold():
        session.merge(WorkspacePackMove(workspace=writer.workspace, old_path=path, new_path=current))


def _records_of(tags: Mapping[str, Tag]) -> dict[str, Any]:
    """只取判断「不可交叉」需要的标签字段，父标签在前。

    Args:
        tags: uid → 标签行

    Returns:
        uid → 标签记录
    """
    uid_of = {int(tag.id): uid for uid, tag in tags.items()}
    result: dict[str, Any] = {}

    def add(uid: str, trail: tuple[str, ...] = ()) -> None:
        """先放父标签，再放自己。"""
        if uid in result or uid in trail:
            return
        parent = uid_of.get(tags[uid].parent_id) if tags[uid].parent_id is not None else None
        if parent is not None:
            add(parent, (*trail, uid))
        result[uid] = {"parent": parent if parent in result else None, "facet_multi": tags[uid].facet_multi}

    for uid in tags:
        add(uid)
    return result


def _combine(current: Mapping[str, Any], record: Mapping[str, Any], places: Mapping[str, tuple[str, str]]) -> dict[str, Any]:
    """给已经有标签的文件补上另一条记录：标签与照片取并集，其余只填空着的。

    Args:
        current: 文件现在的记录
        record: 要补上的记录
        places: exclusive_values 的结果

    Returns:
        合并后的记录
    """
    combined = {**record, **current}
    union = {*current["tags"], *record["tags"]}
    combined["tags"] = settle_exclusive(union, current["tags"], record["tags"], places)
    stills = list(dict.fromkeys([*current.get("stills", ()), *record.get("stills", ())]))
    if stills:
        combined["stills"] = stills
    return combined


def _replace_pending(
    session: Session, workspace: str, records: Mapping[str, Any], movable: Container[str]
) -> None:
    """整体替换一个工作区里还没找到文件的记录。

    Args:
        session: 数据库会话
        workspace: 工作区根
        records: 相对路径 → 文件记录
        movable: 其中从本机的应用外消失的
    """
    session.execute(delete(WorkspacePackPending).where(WorkspacePackPending.workspace == workspace))
    if records:
        session.execute(insert(WorkspacePackPending), [
            {
                "workspace": workspace, "rel_path": path, "record": json.dumps(record, ensure_ascii=False),
                "movable": "missing" in record and path in movable,
            }
            for path, record in records.items()
        ])


def attach_pending(repo: Repo, workspace: str, local: LocalState, since: float, lock: Callable[[], LocalState]) -> bool:
    """给先前没找到文件的记录再找一次，找到的写到文件上。不提交事务。

    Args:
        repo: 数据访问层
        workspace: 工作区根
        local: 本机的工作区数据（build_state 的结果）
        since: 上次核对的时间
        lock: 有记录找到了文件时调用：占住写锁，重新读出工作区数据

    Returns:
        有记录找到了文件时为 True
    """
    if not _find_pending(_FileIndex(repo, workspace, since), local):
        return False
    local = lock()
    index = _FileIndex(repo, workspace, since)
    waiting = dict(local.pending)
    found = _find_pending(index, local)
    writer = _Writer(repo, workspace, _tag_rows(repo, local), index)
    path_of = {file_id: path for path, file_id in local.file_ids.items()}
    places = exclusive_values(local.state["tags"])
    for path, file_id in found.items():
        own = path_of.get(file_id)
        before = local.state["files"][own] if own is not None else _EMPTY_FILE
        change = writer.changes.get(file_id)
        current = change.after if change is not None else before
        writer.changes[file_id] = _FileChange(before, _combine(current, waiting.pop(path), places))
        _note_move(repo.session, writer, path, file_id)
    writer.write_files()
    _replace_pending(repo.session, workspace, waiting, local.movable)
    repo.session.flush()
    return bool(found)


def _find_pending(index: _FileIndex, local: LocalState) -> dict[str, int]:
    """等着文件的记录里，哪些现在有对应的文件了。

    Args:
        index: 工作区的文件
        local: 本机的工作区数据

    Returns:
        相对路径 → 文件 ID
    """
    taken = {file_id for path, file_id in local.file_ids.items() if has_data(local.state["files"][path])}
    return index.locate(local.pending, local.movable, taken)


def _write_libraries(
    repo: Repo, workspace: str, local: LocalState, merged: MergeResult, tags: Mapping[str, Tag]
) -> None:
    """新建、修改媒体库。范围只动落在这个工作区里的目录，其他工作区的原样保留。

    Args:
        repo: 数据访问层
        workspace: 工作区根
        local: 合并时用的本机数据
        merged: 合并结果
        tags: uid → 标签行
    """
    session = repo.session
    renamed = merged.library_uids
    groups: dict[str, list[str]] = defaultdict(list)
    for uid in sorted(local.library_ids, key=lambda uid: uid in renamed):
        groups[renamed.get(uid, uid)].append(uid)
    # 本机的两个库合成一个时，留下的那行带上其余几行的范围
    ids = {keep: local.library_ids[uids[0]] for keep, uids in groups.items()}
    before = {keep: local.state["libraries"][uids[0]] for keep, uids in groups.items()}
    roots_map = repo.get_library_roots_map(local.library_ids.values())
    joined: set[str] = set()
    for keep, uids in groups.items():
        for uid in uids[1:]:
            joined.add(keep)
            roots_map[ids[keep]] = [*roots_map[ids[keep]], *roots_map[local.library_ids[uid]]]
            session.execute(delete(MediaLibrary).where(MediaLibrary.id == local.library_ids[uid]))

    def all_roots(uid: str, rels: Iterable[str]) -> list[str]:
        """拼出库的全部范围：这个工作区里的换成新的，其余不动。"""
        inside = [f"{workspace.rstrip('/')}/{rel}" if rel else workspace for rel in rels]
        current = roots_map[ids[uid]] if uid in ids else []
        return outermost_roots([*(root for root in current if not is_within(root, workspace)), *inside])

    for uid, record in merged.state["libraries"].items():
        old = before.get(uid)
        facet_ids = [int(tags[facet].id) for facet in record["facets"]]
        if old is None:
            library = repo.create_media_library(
                record["name"], all_roots(uid, record["roots"]), record["card_style"], record["media_types"],
                record.get("icon"), facet_ids,
            )
            library.uid, library.position, library.changed_at = uid, record["position"], record["at"]
            continue
        if record != old or uid in joined:
            fields = {key: record.get(key) for key in ("name", "card_style", "media_types", "icon", "position")}
            roots = all_roots(uid, record["roots"]) if record["roots"] != old["roots"] or uid in joined else None
            repo.update_media_library(ids[uid], fields, facet_ids, roots)
        library = session.get(MediaLibrary, ids[uid])
        library.uid, library.changed_at = uid, record["at"]
        if session.is_modified(library):
            flag_modified(library, "changed_at")
        session.flush()

    # 另一台机器上移除了的库：先去掉这个工作区的范围，别处也没有范围了才删
    for uid, library_id in ids.items():
        if uid in merged.state["libraries"]:
            continue
        roots = all_roots(uid, ())
        if roots:
            repo.update_media_library(library_id, {}, roots=roots)
        else:
            session.execute(delete(MediaLibrary).where(MediaLibrary.id == library_id))


def _write_folder_covers(repo: Repo, workspace: str, before: Mapping[str, Any], after: Mapping[str, Any]) -> None:
    """写入目录封面。

    Args:
        repo: 数据访问层
        workspace: 工作区根
        before: 本机的目录封面
        after: 合并后的目录封面
    """
    root = workspace.rstrip("/")
    for rel in {*before, *after}:
        if before.get(rel) == after.get(rel):
            continue
        folder = f"{root}/{rel}" if rel else root
        if rel in after:
            repo.session.merge(FolderCover(
                folder_path=folder, cover_path=cover_path(after[rel], workspace), workspace=workspace,
            ))
        else:
            repo.session.execute(delete(FolderCover).where(FolderCover.folder_path == folder))


def _delete_tags(repo: Repo, tags: Mapping[str, Tag], kept: set[str]) -> None:
    """删掉合并后没有了的标签。别的工作区还用着的，合并时已经留下。

    Args:
        repo: 数据访问层
        tags: uid → 标签行
        kept: 合并后仍在的 uid
    """
    session = repo.session
    doomed = [int(tag.id) for uid, tag in tags.items() if uid not in kept]
    for start in range(0, len(doomed), _BATCH):
        batch = doomed[start:start + _BATCH]
        session.execute(delete(FileTag).where(FileTag.tag_id.in_(batch)))
        session.execute(delete(Tag).where(Tag.id.in_(batch)).execution_options(synchronize_session=False))
    repo.clear_search_cache()


def _write_order(repo: Repo, workspace: str, state: State) -> None:
    """写入标签顺序：普通标签记在工作区那份，维度与取值记在媒体库共用的那份。

    Args:
        repo: 数据访问层
        workspace: 工作区根
        state: 合并后的数据
    """
    facet_tree: set[str] = set()
    for uid, record in state["tags"].items():
        if record.get("facet_kind") or record.get("parent") in facet_tree:
            facet_tree.add(uid)
    plain = [uid for uid in state["order"] if uid not in facet_tree]
    facets = [uid for uid in state["order"] if uid in facet_tree]
    # 共用的那份里还有别的标签：只调换维度与取值之间的先后，新的插在它的前一个之后
    shared = read_order(repo.session, "")
    present = set(facets)
    combined = merge_order([uid for uid in shared if uid in present], shared, facets)
    for scope, uids in ((workspace, plain), ("", combined)):
        if uids != read_order(repo.session, scope):
            repo.session.merge(TagOrder(workspace=scope, tag_uids=json.dumps(uids)))
