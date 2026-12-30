"""工作区数据：从数据库读出、清洗、三方合并

一份「工作区数据」是能直接存成 JSON 的字典，内容与机器无关：标签与媒体库用 uid 标识，
路径都相对工作区根::

    {
        "tags": {"<uid>": {"name", "color", "icon", "description", "parent": "<uid>", "global": true,
                           "facet_kind", "facet_multi", "cover", "at": <最后改动的时间>}},
        "files": {"电影/花样年华.mkv": {"size", "mtime", "tags": ["<uid>"], "title", "year",
                                       "cover", "stills": ["stills/<哈希>.jpg"], "missing", "to"}},
        "libraries": {"<uid>": {"name", "card_style", "media_types", "icon", "position",
                                "facets": ["<uid>"], "roots": ["电影"], "at"}},
        "folders": {"电影": <封面记录>},
        "order": ["<uid>"],
        "gone": {"<uid>": {"at": <删除时间>, "into": "<并进了哪个标签>", "global": true}}
    }

每个工作区只存与自己有关的部分：工作区自己的标签，挂在它的文件上的全局标签，范围落在
它里面的媒体库（范围只写这个工作区里的目录）和这些库的维度。还没有任何文件用到的全局
标签与取值不属于哪个工作区，每份里都写，不会因为少接一块盘就丢掉。

文件记录有几种：带标签或媒体信息的；都为空的，表示用户把它清空了；带 missing（发现文件不在
的时间）的，表示文件已经不在：还有内容的先留着等它回来，空的说明内容已经跟着文件挪走（to 是
挪到了哪里）或早就清空了。数据包里没有某个文件的记录，只说明写它的
那台机器没有这个文件，不能当成「标签被删掉」。标签则相反，没有就是删了；gone 另记下什么时候删的、
是不是并进了别的标签。

合并以上次一致时的内容为基准：只有一边改过的取改过的那边，两边都改过的各自保留。真正冲突时，
文件以本机为准，标签与媒体库以后改的为准：全局标签在几个工作区里各存一份，单看一个工作区的
基准分不清哪份新。没有基准（第一次读到这个数据包）时两边取并集，不删任何东西。
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..db.models import (
    DeletedTag, File, FileTag, FolderCover, MediaLibrary, MediaMeta, MediaStill, Tag, TagOrder, WorkspacePackLost,
    WorkspacePackMove, WorkspacePackPending,
)
from ..db.repo import COVER_MODE_THUMBNAIL, Repo, split_media_types
from ..utils.paths import MAX_LIBRARY_ROOTS, is_within, path_prefix
from .pack_images import ImageReferences, is_reference

State = dict[str, Any]

FACET_KINDS = ("person", "category")
CARD_STYLES = ("poster", "frame", "portrait", "landscape", "square")
LIBRARY_MEDIA_TYPES = ("video", "image", "audio")
_YEAR_MIN, _YEAR_MAX = 1800, 2200
_BLANK = (None, "", [])
_FILE_DATA = ("tags", "title", "year", "cover", "stills")
# 判断是不是同一个文件时，修改时间的容差：照顾 FAT/exFAT 这类精度低的盘
MTIME_TOLERANCE_SECONDS = 2.0
# 文件不在以后，它的记录留多久
_MISSING_KEEP_SECONDS = 90 * 24 * 3600
# 删掉的标签，在数据包里记多久
_GONE_KEEP_SECONDS = 90 * 24 * 3600


def empty_state() -> State:
    """一份空的工作区数据。

    Returns:
        各部分都为空的字典
    """
    return {"tags": {}, "files": {}, "libraries": {}, "folders": {}, "order": []}


def has_data(record: Mapping[str, Any]) -> bool:
    """文件记录里有没有标签或媒体信息。

    Args:
        record: 文件记录

    Returns:
        有时为 True；用户清空了的为 False
    """
    return any(record.get(key) not in _BLANK for key in _FILE_DATA)


def is_empty(state: State) -> bool:
    """这份数据里有没有东西。

    Args:
        state: 工作区数据

    Returns:
        各部分都为空时为 True
    """
    return not any(state[key] for key in ("tags", "files", "libraries", "folders"))


def same_content(state: State, other: State) -> bool:
    """两份数据的内容是否相同。

    文件的大小与修改时间只用来认文件，单是它们不同不算：两台机器扫描的时机不同，
    算的话会没完没了地互相重写。

    Args:
        state: 工作区数据
        other: 另一份

    Returns:
        相同时为 True
    """
    def same(key: str, ignored: tuple[str, ...]) -> bool:
        """逐条比较一个部分，不看给定的字段。"""
        mine, theirs = state[key], other[key]
        return mine.keys() == theirs.keys() and all(
            record == theirs[uid] or _without(record, ignored) == _without(theirs[uid], ignored)
            for uid, record in mine.items()
        )

    return (
        state["folders"] == other["folders"] and state["order"] == other["order"]
        and same("tags", ("at",)) and same("libraries", ("at",)) and same("files", ("size", "mtime"))
    )


def _without(record: Mapping[str, Any], ignored: tuple[str, ...]) -> dict[str, Any]:
    """去掉几个字段。

    Args:
        record: 一条记录
        ignored: 不要的字段

    Returns:
        其余字段
    """
    return {key: value for key, value in record.items() if key not in ignored}


def dump(state: Any) -> bytes:
    """转成写法固定的 JSON，内容相同则字节相同。

    Args:
        state: 能存成 JSON 的值

    Returns:
        UTF-8 编码的 JSON
    """
    return json.dumps(state, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


# ====================================================================
# 从数据库读出
# ====================================================================


@dataclass
class LocalState:
    """本机数据库里的一份工作区数据，连同它与数据库行的对应关系

    Attributes:
        state: 工作区数据
        tag_ids: uid → 标签 ID，只含 state 里的标签
        file_ids: 相对路径 → 文件 ID，只含 state 里已找到对应文件的
        library_ids: uid → 媒体库 ID，只含 state 里的库
        pending: 还没找到对应文件的记录：相对路径 → 记录。原路径上的文件已有自己的记录时，state 里是那一条
        movable: 其中文件是在本机的应用外消失的，可能是挪了位置，可以到别处去认
        elsewhere: 这个工作区以外也直接用着的全局标签的 uid（不含它们的祖先）；只在 full 时计算
        linked_elsewhere: 其中挂在工作区以外的文件上的，包括等着文件的记录里的
        waiting_elsewhere: 其中只有等着文件的记录在用的
        deleted: 本机删掉的全局标签：uid → 删除时间；只在 full 时读出
        aliases: 本机已并进别的标签的：原 uid → 留下的 uid
    """

    state: State
    tag_ids: dict[str, int] = field(default_factory=dict)
    file_ids: dict[str, int] = field(default_factory=dict)
    library_ids: dict[str, int] = field(default_factory=dict)
    pending: dict[str, dict[str, Any]] = field(default_factory=dict)
    movable: set[str] = field(default_factory=set)
    elsewhere: set[str] = field(default_factory=set)
    linked_elsewhere: set[str] = field(default_factory=set)
    waiting_elsewhere: set[str] = field(default_factory=set)
    deleted: dict[str, float] = field(default_factory=dict)
    aliases: dict[str, str] = field(default_factory=dict)


def resolve_aliases(links: Mapping[str, str]) -> dict[str, str]:
    """顺着「并进了谁」找到最终留下的标签。

    Args:
        links: 原 uid → 并进的 uid

    Returns:
        原 uid → 最终的 uid。两台机器各自往相反方向合并时会成环，取其中最小的
    """
    resolved: dict[str, str] = {}
    for uid in links:
        trail, current = [uid], links[uid]
        while current in links and current not in trail:
            trail.append(current)
            current = links[current]
        if current in trail:
            current = min(trail[trail.index(current):])
        if current != uid:
            resolved[uid] = current
    return resolved


def tag_aliases(session: Session, workspace: str) -> dict[str, str]:
    """本机已并进别的标签的那些标识。

    Args:
        session: 数据库会话
        workspace: 工作区根

    Returns:
        原 uid → 留下的 uid
    """
    links = dict(session.execute(
        select(DeletedTag.uid, DeletedTag.into)
        .where(DeletedTag.into.is_not(None), DeletedTag.workspace.in_(("", workspace)))
        .order_by(DeletedTag.workspace)
    ).all())
    if not links:
        return {}
    live = set(session.execute(
        select(Tag.uid).where(or_(Tag.workspace == workspace, Tag.workspace.is_(None)))
    ).scalars())
    return resolve_aliases({uid: into for uid, into in links.items() if uid not in live})


def read_gone(session: Session, workspace: str) -> dict[str, dict[str, Any]]:
    """近期删掉的全局标签与这个工作区的标签，写进数据包给别的机器看。

    Args:
        session: 数据库会话
        workspace: 工作区根

    Returns:
        uid → {"at": 删除时间, "into": 并进了哪个标签（单纯删掉的没有这一项）, "global": 是不是全局标签}
    """
    rows = session.execute(
        select(DeletedTag)
        .where(DeletedTag.at > time.time() - _GONE_KEEP_SECONDS, DeletedTag.workspace.in_(("", workspace)))
        .order_by(DeletedTag.workspace).execution_options(populate_existing=True)
    ).scalars()
    return {
        row.uid: {"at": row.at, **({"into": row.into} if row.into else {}), **({} if row.workspace else {"global": True})}
        for row in rows
    }


def _cover_record(
    path: str | None, workspace: str, images: ImageReferences, known: Mapping[str, Any] | None
) -> dict[str, str] | None:
    """封面路径对应的封面记录。

    Args:
        path: 本机的封面路径
        workspace: 工作区根
        images: 图片引用的换算
        known: 数据包里这一项现有的记录

    Returns:
        封面记录。设了封面、图片却暂时读不到时沿用数据包里原有的，不当成「封面被清除」
    """
    record = images.cover(path, workspace)
    if record is None and path:
        return (known or {}).get("cover")
    return record


def file_record(
    workspace: str, images: ImageReferences, known: Mapping[str, Any] | None, size: int | None, mtime: float | None,
    tags: Iterable[str], details: Mapping[str, Any],
) -> dict[str, Any]:
    """拼出一条文件记录。

    Args:
        workspace: 工作区根
        images: 图片引用的换算
        known: 上次一致时这个文件的记录
        size: 文件大小
        mtime: 修改时间
        tags: 标签 uid
        details: 媒体信息，键为 title、year、cover_path、cover_mode、stills，没有的可以不给

    Returns:
        文件记录
    """
    record: dict[str, Any] = {"size": int(size or 0), "mtime": mtime, "tags": sorted(tags)}
    if details.get("title"):
        record["title"] = details["title"]
    if details.get("year") is not None:
        record["year"] = int(details["year"])
    cover = (
        {"mode": COVER_MODE_THUMBNAIL} if details.get("cover_mode") == COVER_MODE_THUMBNAIL
        else _cover_record(details.get("cover_path"), workspace, images, known)
    )
    if cover is not None:
        record["cover"] = cover
    if details.get("stills"):
        record["stills"] = [images.still(path) for path in details["stills"]]
    return record


def _tag_roots(parents: Mapping[int, int | None]) -> Callable[[int], int]:
    """按父子关系求每个标签的顶级祖先。

    Args:
        parents: 标签 ID → 父标签 ID

    Returns:
        输入标签 ID、返回顶级祖先 ID 的函数
    """
    cache: dict[int, int] = {}

    def root_of(tag_id: int) -> int:
        """沿父标签上溯；历史数据有环时停在第一个重复的标签上。"""
        chain: list[int] = []
        current = tag_id
        while current not in cache:
            chain.append(current)
            parent = parents.get(current)
            if parent is None or parent not in parents or parent in chain:
                cache[current] = current
                break
            current = parent
        for item in chain:
            cache[item] = cache[current]
        return cache[tag_id]

    return root_of


def build_state(
    session: Session, workspace: str, images: ImageReferences, base: State | None = None, full: bool = False,
    known: State | None = None,
) -> LocalState:
    """从数据库读出一个工作区的数据。只读。

    直接挂在浏览维度上的文件关联是不合规则的历史数据，不写进数据包，读回时也不去动它。

    Args:
        session: 数据库会话
        workspace: 工作区根（POSIX 形式）
        images: 图片引用的换算
        base: 上次一致时的内容，读不到的封面沿用它
        full: 为 True 时带上全部全局标签与媒体库，合并时用它认出「别的工作区已经有的同一项」
        known: 没有 base 时，读不到的封面改为沿用它：第一次读一个数据包时给数据包的内容

    Returns:
        工作区数据与数据库行的对应关系
    """
    before = base["files"] if base is not None else {}
    base = base or known or empty_state()
    prefix = workspace.rstrip("/") + "/"
    in_workspace = path_prefix(File.path, workspace)

    # 工作区标签排在前面：文件夹复制出来的两个工作区里 uid 可能与全局标签相同，以工作区的为准
    tags: dict[int, Tag] = {}
    uid_of: dict[int, str] = {}
    taken: set[str] = set()
    rows = session.execute(
        select(Tag).where(or_(Tag.workspace == workspace, Tag.workspace.is_(None))).order_by(Tag.id)
    ).scalars()
    for tag in sorted(rows, key=lambda row: (row.workspace is None, row.id)):
        if tag.uid not in taken:
            taken.add(tag.uid)
            tags[int(tag.id)] = tag
            uid_of[int(tag.id)] = tag.uid
    facet_ids = {tag_id for tag_id, tag in tags.items() if tag.facet_kind and tag.parent_id is None}
    root_of = _tag_roots({tag_id: tag.parent_id for tag_id, tag in tags.items()})

    file_tags: dict[int, list[str]] = defaultdict(list)
    linked: set[int] = set()
    for file_id, tag_id in session.execute(
        select(FileTag.file_id, FileTag.tag_id).join(File, File.id == FileTag.file_id).where(in_workspace)
    ):
        if tag_id in tags and tag_id not in facet_ids:
            file_tags[file_id].append(uid_of[tag_id])
            linked.add(tag_id)
    linked_anywhere = set(session.execute(select(FileTag.tag_id).distinct()).scalars())
    aliases = tag_aliases(session, workspace)
    movable: set[str] = set()
    pending: dict[str, dict[str, Any]] = {}
    pending_uids: set[str] = set()
    other_pending_uids: set[str] = set()
    expired = time.time() - _MISSING_KEEP_SECONDS
    for owner, rel_path, record, can_move in session.execute(select(
        WorkspacePackPending.workspace, WorkspacePackPending.rel_path, WorkspacePackPending.record,
        WorkspacePackPending.movable,
    )):
        parsed = json.loads(record)
        if parsed.get("missing", expired) < expired:
            continue
        parsed["tags"] = sorted({aliases.get(uid, uid) for uid in parsed["tags"]})
        pending_uids.update(parsed["tags"])
        if owner == workspace:
            pending[rel_path] = parsed
            if can_move:
                movable.add(rel_path)
        else:
            other_pending_uids.update(parsed["tags"])
    waiting_uids = {uid for record in pending.values() for uid in record["tags"]}
    linked.update(tag_id for tag_id, uid in uid_of.items() if uid in waiting_uids)
    linked_anywhere.update(tag_id for tag_id, uid in uid_of.items() if uid in pending_uids)

    libraries, library_ids, related_facets = _build_libraries(session, workspace, uid_of, base, full)

    if full:
        included = set(tags)
    else:
        busy = _with_ancestors(linked_anywhere, tags)
        included = {
            tag_id for tag_id, tag in tags.items()
            if tag.workspace is not None or tag_id in linked or tag_id in related_facets.here
            # 写进来过的一直写：不写了，在别的机器看来就是被删掉了
            or uid_of[tag_id] in base["tags"]
            # 哪里都没有文件用到的：普通标签每份都写，维度下的只跟着用得到这个维度的库走
            or (tag_id not in busy and root_of(tag_id) not in related_facets.elsewhere)
        }
        included = _with_ancestors(included, tags)

    tag_records: dict[str, Any] = {}
    for tag_id in sorted(included):
        tag, uid = tags[tag_id], uid_of[tag_id]
        record: dict[str, Any] = {"name": tag.name, "at": tag.changed_at}
        optional = {
            "color": tag.color, "icon": tag.icon, "description": tag.description,
            "parent": uid_of.get(tag.parent_id) if tag.parent_id is not None else None,
            "facet_kind": tag.facet_kind if tag_id in facet_ids else None,
            "cover": _cover_record(tag.cover_path, workspace, images, base["tags"].get(uid)),
        }
        record.update({key: value for key, value in optional.items() if value not in _BLANK})
        if tag.workspace is None:
            record["global"] = True
        if tag_id in facet_ids and tag.facet_multi is False:
            record["facet_multi"] = False
        tag_records[uid] = record

    files, file_ids = _build_files(session, workspace, prefix, file_tags, images, base, before, set(pending))
    known_uids = {uid_of[tag_id] for tag_id in included if tag_id not in facet_ids}
    waiting: dict[str, dict[str, Any]] = {}
    for rel_path, record in pending.items():
        record["tags"] = [uid for uid in record["tags"] if uid in known_uids]
        if has_data(record):
            files.setdefault(rel_path, record)
            waiting[rel_path] = record
    files.update(_moved_away(session, workspace, before, files, expired))

    folders: dict[str, Any] = {}
    for folder_path, cover_path in session.execute(
        select(FolderCover.folder_path, FolderCover.cover_path)
        .where(path_prefix(FolderCover.folder_path, workspace, include_self=True))
    ):
        rel = folder_path[len(prefix):]
        cover = _cover_record(cover_path, workspace, images, {"cover": base["folders"].get(rel)})
        if cover is not None:
            folders[rel] = cover

    state = {
        "tags": tag_records, "files": files, "libraries": libraries, "folders": folders,
        "order": _build_order(session, workspace, included, uid_of, facet_ids, root_of),
    }
    elsewhere, linked_elsewhere, waiting_elsewhere = (
        _used_elsewhere(session, workspace, tags, uid_of, other_pending_uids, related_facets.other_libraries)
        if full else (set(), set(), set())
    )
    return LocalState(
        state=state,
        tag_ids={uid_of[tag_id]: tag_id for tag_id in included},
        file_ids=file_ids,
        library_ids=library_ids,
        pending=waiting,
        movable=movable,
        elsewhere=elsewhere,
        linked_elsewhere=linked_elsewhere,
        waiting_elsewhere=waiting_elsewhere,
        deleted=dict(session.execute(
            select(DeletedTag.uid, DeletedTag.at).where(DeletedTag.workspace == "")
        ).all()) if full else {},
        aliases=aliases,
    )


def _used_elsewhere(
    session: Session, workspace: str, tags: Mapping[int, Tag], uid_of: Mapping[int, str],
    pending_uids: set[str], facet_ids: set[int],
) -> tuple[set[str], set[str], set[str]]:
    """找出这个工作区以外也用着的全局标签：别处删掉或挪走它们时，这里要留下。

    Args:
        session: 数据库会话
        workspace: 工作区根
        tags: 标签 ID → 标签行
        uid_of: 标签 ID → uid
        pending_uids: 其他工作区里等着文件的记录用到的标签
        facet_ids: 范围不只在这个工作区里的媒体库用到的维度

    Returns:
        (用着的标签的 uid, 其中挂着文件的, 其中只有等着文件的记录在用的)
    """
    linked = set(session.execute(
        select(FileTag.tag_id).join(File, File.id == FileTag.file_id)
        .where(~path_prefix(File.path, workspace)).distinct()
    ).scalars())
    shared = {tag_id: uid for tag_id, uid in uid_of.items() if tags[tag_id].workspace is None}
    used = {uid for tag_id, uid in shared.items() if tag_id in linked}
    facets = {uid for tag_id, uid in shared.items() if tag_id in facet_ids}
    waiting = {uid for uid in shared.values() if uid in pending_uids} - used - facets
    return used | facets | waiting, used | {uid for uid in shared.values() if uid in pending_uids}, waiting


def _with_ancestors(tag_ids: Iterable[int], tags: Mapping[int, Tag]) -> set[int]:
    """补上一组标签的全部祖先。

    Args:
        tag_ids: 标签 ID
        tags: 全部标签

    Returns:
        连同祖先的标签 ID，只含 tags 里有的
    """
    result: set[int] = set()
    for tag_id in tag_ids:
        current: int | None = tag_id
        while current is not None and current in tags and current not in result:
            result.add(current)
            current = tags[current].parent_id
    return result


@dataclass
class _RelatedFacets:
    """维度与媒体库的关系

    Attributes:
        here: 范围落在这个工作区里的库用到的维度
        elsewhere: 只被其他库用到的维度
        other_libraries: 范围不只在这个工作区里的库用到的维度
    """

    here: set[int]
    elsewhere: set[int]
    other_libraries: set[int]


def _build_libraries(
    session: Session, workspace: str, uid_of: Mapping[int, str], base: State, full: bool
) -> tuple[dict[str, Any], dict[str, int], _RelatedFacets]:
    """读出范围落在这个工作区里的媒体库。

    Args:
        session: 数据库会话
        workspace: 工作区根
        uid_of: 标签 ID → uid
        base: 上次一致时的内容。范围目录全被删掉的库还在界面里，原来写在这里的继续写
        full: 为 True 时带上范围不在这个工作区里的库，范围写成空的

    Returns:
        (uid → 媒体库记录, uid → 媒体库 ID, 维度与这些库的关系)
    """
    repo = Repo(session)
    rows: list[MediaLibrary] = repo.list_media_libraries()
    roots_map = repo.get_library_roots_map(int(row.id) for row in rows)
    facets_map = repo.get_library_facets_map(int(row.id) for row in rows)
    records: dict[str, Any] = {}
    ids: dict[str, int] = {}
    here: set[int] = set()
    elsewhere: set[int] = set()
    other_libraries: set[int] = set()
    for row in rows:
        library_id = int(row.id)
        rels = [
            Path(root).as_posix()[len(workspace.rstrip("/")):].strip("/")
            for root in roots_map[library_id] if is_within(root, workspace)
        ]
        belongs = bool(rels) or (not roots_map[library_id] and row.uid in base["libraries"])
        (here if belongs else elsewhere).update(facets_map[library_id])
        if len(rels) < len(roots_map[library_id]) or not belongs:
            other_libraries.update(facets_map[library_id])
        if not belongs and not full:
            continue
        record: dict[str, Any] = {
            "name": row.name, "at": row.changed_at, "card_style": row.card_style, "position": int(row.position or 0),
            "media_types": list(split_media_types(row.media_types)),
            "facets": [uid_of[tag_id] for tag_id in facets_map[library_id] if tag_id in uid_of],
            "roots": rels,
        }
        if row.icon:
            record["icon"] = row.icon
        records[row.uid] = record
        ids[row.uid] = library_id
    return records, ids, _RelatedFacets(here, elsewhere - here, other_libraries)


def _build_files(
    session: Session, workspace: str, prefix: str, file_tags: Mapping[int, list[str]],
    images: ImageReferences, base: State, before: Mapping[str, Any], pending: set[str],
) -> tuple[dict[str, Any], dict[str, int]]:
    """读出带着标签、片名、封面或照片的文件，以及原来有、现在被清空了的文件。

    Args:
        session: 数据库会话
        workspace: 工作区根
        prefix: 工作区根加上斜杠
        file_tags: 文件 ID → 标签 uid
        images: 图片引用的换算
        base: 读不到的封面沿用它的
        before: 上次一致时的文件记录
        pending: 还没找到对应文件的记录的相对路径

    Returns:
        (相对路径 → 文件记录, 相对路径 → 文件 ID)
    """
    in_workspace = path_prefix(File.path, workspace)
    metas = {
        row.file_id: row for row in session.execute(
            select(MediaMeta.file_id, MediaMeta.title, MediaMeta.year, MediaMeta.cover_path, MediaMeta.cover_mode)
            .join(File, File.id == MediaMeta.file_id).where(in_workspace)
        )
    }
    stills: dict[int, list[str]] = defaultdict(list)
    for file_id, path in session.execute(
        select(MediaStill.file_id, MediaStill.path).join(File, File.id == MediaStill.file_id)
        .where(in_workspace).order_by(MediaStill.file_id, MediaStill.position, MediaStill.id)
    ):
        stills[file_id].append(path)

    records: dict[str, Any] = {}
    ids: dict[str, int] = {}
    marked = select(FileTag.file_id).union(select(MediaMeta.file_id), select(MediaStill.file_id))
    for file_id, path, size, modified_at in session.execute(
        select(File.id, File.path, File.size, File.modified_at).where(in_workspace, File.id.in_(marked))
    ):
        rel_path = path[len(prefix):]
        meta = metas.get(file_id)
        details = {**(meta._mapping if meta is not None else {}), "stills": stills.get(file_id)}
        record = file_record(
            workspace, images, base["files"].get(rel_path), size, modified_at, file_tags.get(file_id, ()), details,
        )
        if has_data(record):
            records[rel_path] = record
            ids[rel_path] = file_id

    emptied = [prefix + rel_path for rel_path in before if rel_path not in records and rel_path not in pending]
    for start in range(0, len(emptied), 500):
        for file_id, path, size, modified_at in session.execute(
            select(File.id, File.path, File.size, File.modified_at).where(File.path.in_(emptied[start:start + 500]))
        ):
            known = before.get(path[len(prefix):])
            emptied_record = {"size": int(size or 0), "mtime": modified_at, "tags": []}
            records[path[len(prefix):]] = emptied_record if known is None or has_data(known) else dict(known)
            ids[path[len(prefix):]] = file_id
    return records, ids


def _moved_away(
    session: Session, workspace: str, before: Mapping[str, Any], files: Mapping[str, Any], expired: float
) -> dict[str, Any]:
    """原来有记录、现在这个位置上既没有文件也没有等着文件的记录的：内容已经跟着文件去了别处，或早就清空了。

    要写明，不能只是没有：别的机器看到自己那边旧位置的文件消失时，据此知道不必再等它回来。
    在读完文件之后调用。

    Args:
        session: 数据库会话
        workspace: 工作区根
        before: 上次一致时的文件记录
        files: 现在的文件记录
        expired: 早于这个时间不在的不再写

    Returns:
        相对路径 → 空记录
    """
    folded = {path.casefold() for path in files}
    absent = {path: record for path, record in before.items() if path not in files and path.casefold() not in folded}
    if not absent:
        return {}
    # 刚消失、还没来得及整理的，下次同步再说
    lost = set(session.execute(
        select(WorkspacePackLost.rel_path).where(WorkspacePackLost.workspace == workspace)
    ).scalars())
    moves = dict(session.execute(
        select(WorkspacePackMove.old_path, WorkspacePackMove.new_path).where(WorkspacePackMove.workspace == workspace)
    ).all())
    now = time.time()
    result: dict[str, Any] = {}
    for path, record in absent.items():
        if path in lost:
            result[path] = dict(record)
        elif record.get("missing", now) < expired:
            continue
        elif path in moves or has_data(record):
            result[path] = {"size": record["size"], "mtime": record["mtime"], "tags": [], "missing": record.get("missing", now)}
            if path in moves:
                result[path]["to"] = moves[path]
        else:
            result[path] = dict(record)
    return result


def read_order(session: Session, workspace: str) -> list[str]:
    """读出一份手工排好的标签顺序。

    Args:
        session: 数据库会话
        workspace: 工作区根；空串为全局视图与媒体库共用的那份

    Returns:
        标签 uid，没有排过时为空
    """
    row = session.get(TagOrder, workspace)
    return json.loads(row.tag_uids) if row is not None else []


def _build_order(
    session: Session, workspace: str, included: Iterable[int], uid_of: Mapping[int, str],
    facet_ids: set[int], root_of: Callable[[int], int],
) -> list[str]:
    """标签的显示顺序：普通标签取工作区那份，维度与取值取媒体库那份，没排过的按新建先后接在后面。

    Args:
        session: 数据库会话
        workspace: 工作区根
        included: 写进数据的标签 ID
        uid_of: 标签 ID → uid
        facet_ids: 维度的标签 ID
        root_of: 求顶级祖先

    Returns:
        标签 uid，普通标签在前
    """
    result: list[str] = []
    ordered = sorted(included)
    for scope, wants_facets in ((workspace, False), ("", True)):
        rank = {uid: index for index, uid in enumerate(read_order(session, scope))}
        uids = [uid_of[tag_id] for tag_id in ordered if (root_of(tag_id) in facet_ids) == wants_facets]
        result.extend(sorted(uids, key=lambda uid: rank.get(uid, len(rank))))
    return result


# ====================================================================
# 清洗读到的内容
# ====================================================================


def clean_rel(value: Any) -> str | None:
    """规范相对路径，挡掉会跳出工作区的写法。

    Args:
        value: 数据包里的路径

    Returns:
        POSIX 相对路径，工作区根为空串；不是字符串，或是绝对路径、带盘符、含「..」时为 None
    """
    if not isinstance(value, str):
        return None
    raw = value.replace("\\", "/")
    if raw.startswith("/"):
        return None
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    # Windows 上「:」只会出现在盘符或备用数据流里，文件名本身不允许
    if any(part == ".." for part in parts) or (parts and len(parts[0]) == 2 and parts[0][1] == ":"):
        return None
    return "/".join(parts)


def _text(value: Any) -> str | None:
    """只认非空字符串。

    Args:
        value: 数据包里的值

    Returns:
        原字符串；不是字符串或只有空白时为 None
    """
    return value if isinstance(value, str) and value.strip() else None


def _uids(value: Any) -> list[str]:
    """只留字符串，去重并保持顺序。

    Args:
        value: 数据包里的列表

    Returns:
        uid 列表
    """
    return list(dict.fromkeys(item for item in value if isinstance(item, str))) if isinstance(value, list) else []


def _number(value: Any) -> bool:
    """是不是数字（布尔值不算）。

    Args:
        value: 数据包里的值

    Returns:
        是整数或小数时为 True
    """
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _clean_cover(value: Any, allow_mode: bool = False) -> dict[str, str] | None:
    """清洗一条封面记录。

    Args:
        value: 数据包里的封面记录
        allow_mode: 是否允许「用视频自身截图」

    Returns:
        只含一项的封面记录；不认识时为 None
    """
    if not isinstance(value, dict):
        return None
    if allow_mode and value.get("mode") == COVER_MODE_THUMBNAIL:
        return {"mode": COVER_MODE_THUMBNAIL}
    if is_reference(value.get("image")):
        return {"image": value["image"]}
    rel = clean_rel(value.get("file"))
    return {"file": rel} if rel else None


def _moment(value: Any) -> float:
    """改动时间：不认识的当成最早，比现在还晚的算现在。

    Args:
        value: 数据包里的值

    Returns:
        时间戳
    """
    return min(float(value), time.time()) if _number(value) else 0.0


def _clean_tag(item: Mapping[str, Any]) -> dict[str, Any] | None:
    """清洗一条标签记录。

    Args:
        item: 数据包里的标签

    Returns:
        标签记录；没有名称时为 None
    """
    name = _text(item.get("name"))
    if name is None:
        return None
    record: dict[str, Any] = {"name": name, "at": _moment(item.get("at"))}
    optional = {key: _text(item.get(key)) for key in ("color", "icon", "description", "parent")}
    optional["facet_kind"] = item.get("facet_kind") if item.get("facet_kind") in FACET_KINDS else None
    optional["cover"] = _clean_cover(item.get("cover"))
    record.update({key: value for key, value in optional.items() if value is not None})
    if item.get("global") is True:
        record["global"] = True
    if item.get("facet_multi") is False:
        record["facet_multi"] = False
    return record


def _clean_gone(item: Mapping[str, Any]) -> dict[str, Any]:
    """清洗一条已删标签的记录。

    Args:
        item: 数据包里的记录

    Returns:
        删除时间、并进的标签、是不是全局标签
    """
    into = _text(item.get("into"))
    record: dict[str, Any] = {"at": _moment(item.get("at"))}
    if into:
        record["into"] = into
    if item.get("global") is True:
        record["global"] = True
    return record


def _clean_file(item: Mapping[str, Any]) -> dict[str, Any]:
    """清洗一条文件记录。

    Args:
        item: 数据包里的文件

    Returns:
        文件记录
    """
    size, mtime, year = item.get("size"), item.get("mtime"), item.get("year")
    record: dict[str, Any] = {
        "size": int(size) if _number(size) else 0,
        "mtime": mtime if _number(mtime) else None,
        "tags": sorted(_uids(item.get("tags"))),
    }
    optional = {
        "title": _text(item.get("title")),
        "year": year if isinstance(year, int) and _number(year) and _YEAR_MIN <= year <= _YEAR_MAX else None,
        "cover": _clean_cover(item.get("cover"), allow_mode=True),
        "stills": [value for value in _uids(item.get("stills")) if is_reference(value)],
        "missing": item.get("missing") if _number(item.get("missing")) else None,
        "to": clean_rel(item.get("to")),
    }
    record.update({key: value for key, value in optional.items() if value not in _BLANK})
    return record


def _clean_library(item: Mapping[str, Any]) -> dict[str, Any] | None:
    """清洗一条媒体库记录。

    Args:
        item: 数据包里的媒体库

    Returns:
        媒体库记录；没有名称或范围不合法时为 None
    """
    name = _text(item.get("name"))
    roots = [rel for rel in map(clean_rel, _uids(item.get("roots"))) if rel is not None]
    # 范围目录全被删掉的库本来就是空的；写了范围却没有一个合法的才丢掉
    if name is None or (not roots and item.get("roots") != []) or len(roots) > MAX_LIBRARY_ROOTS:
        return None
    position = item.get("position")
    record: dict[str, Any] = {
        "name": name,
        "at": _moment(item.get("at")),
        "card_style": item.get("card_style") if item.get("card_style") in CARD_STYLES else CARD_STYLES[0],
        "position": position if isinstance(position, int) and _number(position) else 0,
        "media_types": [kind for kind in _uids(item.get("media_types")) if kind in LIBRARY_MEDIA_TYPES] or ["video"],
        "facets": _uids(item.get("facets")),
        "roots": list(dict.fromkeys(roots)),
    }
    if _text(item.get("icon")):
        record["icon"] = item["icon"]
    return record


def clean_state(raw: Any) -> State:
    """清洗从数据包读到的内容：文件夹可能来自别人，不认识或不合法的部分丢掉，不进数据库。

    Args:
        raw: 数据包里的内容

    Returns:
        结构完整的工作区数据

    Raises:
        ValueError: 整体结构不对
    """
    if not isinstance(raw, dict) or any(not isinstance(raw.get(key, {}), dict) for key in ("tags", "files", "libraries", "folders", "gone")):
        raise ValueError("数据结构不正确")

    def items(key: str, clean: Callable[[Mapping[str, Any]], Any]) -> dict[str, Any]:
        """逐条清洗一个部分，丢掉不合法的。"""
        cleaned = {uid: clean(item) for uid, item in raw.get(key, {}).items() if uid and isinstance(item, dict)}
        return {uid: item for uid, item in cleaned.items() if item is not None}

    files = {clean_rel(path): item for path, item in items("files", _clean_file).items()}
    folders = {clean_rel(path): _clean_cover(cover) for path, cover in raw.get("folders", {}).items()}
    return {
        "tags": items("tags", _clean_tag),
        "files": {path: item for path, item in files.items() if path},
        "libraries": items("libraries", _clean_library),
        "folders": {path: cover for path, cover in folders.items() if path is not None and cover is not None},
        "order": _uids(raw.get("order")),
        "gone": items("gone", _clean_gone),
    }


# ====================================================================
# 三方合并
# ====================================================================


@dataclass
class MergeResult:
    """合并结果

    Attributes:
        state: 合并后的工作区数据；标签按「父标签在前」排列
        tag_uids: 合并时换了标识的标签：原 uid → 新 uid
        library_uids: 合并时换了标识的媒体库：原 uid → 新 uid
        stay: 写数据包的那台机器上文件也不在了、记录还在等它回来的路径。不是挪走，不到别处去认
    """

    state: State
    tag_uids: dict[str, str]
    library_uids: dict[str, str]
    stay: frozenset[str]


def _merge_value(base: Any, local: Any, pack: Any) -> Any:
    """合并一个单值字段。

    Args:
        base: 上次一致时的值
        local: 本机的值
        pack: 数据包里的值

    Returns:
        只有一边改过时取改过的，都改过时取本机的（本机为空则取数据包的）
    """
    if local == base:
        return pack
    if pack == base:
        return local
    return pack if local in _BLANK else local


def _merge_list(base: Iterable[Any] | None, local: Iterable[Any] | None, pack: Iterable[Any] | None) -> list[Any]:
    """合并一个集合字段：两边各自的增减都算数。

    Args:
        base: 上次一致时的元素
        local: 本机的元素
        pack: 数据包里的元素

    Returns:
        合并后的元素。只有数据包那边动过时照它的顺序，否则本机的在前
    """
    base, local, pack = list(base or ()), list(local or ()), list(pack or ())
    if local == base:
        return pack
    old, mine, theirs = set(base), set(local), set(pack)
    return [item for item in local if item in theirs or item not in old] + [
        item for item in pack if item not in mine and item not in old
    ]


_LIST_FIELDS = ("tags", "stills", "facets", "roots")


def _merge_record(base: Mapping[str, Any], local: Mapping[str, Any], pack: Mapping[str, Any]) -> dict[str, Any]:
    """逐字段合并一条记录。

    Args:
        base: 上次一致时的记录
        local: 本机的记录
        pack: 数据包里的记录

    Returns:
        合并后的记录，不含空字段（必有的字段除外）
    """
    merged: dict[str, Any] = {}
    for key in dict.fromkeys((*local, *pack)):
        merge = _merge_list if key in _LIST_FIELDS else _merge_value
        value = merge(base.get(key), local.get(key), pack.get(key))
        if value not in _BLANK or key in ("tags", "mtime", "roots", "facets"):
            merged[key] = value
    if "tags" in merged:
        merged["tags"] = sorted(merged["tags"])
    return merged


def _merge_dated(
    base: Mapping[str, Any] | None, local: Mapping[str, Any], pack: Mapping[str, Any]
) -> dict[str, Any]:
    """逐字段合并一个标签或媒体库，两边都改过的字段取后改的那边。

    后改的那边与基准一模一样时，是改了又改回去：基准只属于这个工作区，那次改动可能已经在别的
    工作区里来回过了。整条以它为准。

    Args:
        base: 上次一致时的记录；这个工作区里以前没有它时为 None，整条取后改的
        local: 本机的记录
        pack: 数据包里的记录

    Returns:
        合并后的记录
    """
    newer = pack if pack["at"] > local["at"] else local
    if base is not None and newer["at"] > base["at"] and _without(newer, ("at",)) == _without(base, ("at",)):
        lists = {key: _merge_list(base.get(key), local.get(key), pack.get(key)) for key in ("roots", "facets") if key in newer}
        return {**newer, **lists}
    merged: dict[str, Any] = {}
    for key in dict.fromkeys((*local, *pack)):
        mine, theirs = local.get(key), pack.get(key)
        if key == "roots" or (base is not None and key == "facets"):
            merged[key] = _merge_list((base or {}).get(key), mine, theirs)
        elif base is None or (mine != base.get(key) and theirs != base.get(key)):
            merged[key] = newer.get(key)
        else:
            merged[key] = theirs if mine == base.get(key) else mine
    merged["at"] = newer["at"]
    return {key: value for key, value in merged.items() if value not in _BLANK or key in ("roots", "facets")}


def _merge_tags(
    base: Mapping[str, Any], local: Mapping[str, Any], pack: Mapping[str, Any],
    removed_there: Callable[[str], float], removed_here: Callable[[str], float],
) -> dict[str, Any]:
    """合并标签。

    一边删掉、另一边改过的保留。全局标签还要看先后：本机与基准不同，可能只是从别的工作区
    读到了更早的改动，删除发生在那之后就照样删。

    Args:
        base: 上次一致时的
        local: 本机的
        pack: 数据包里的
        removed_there: 写数据包的那台机器删掉某个标签的时间
        removed_here: 本机删掉某个标签的时间

    Returns:
        合并后的标签
    """
    merged: dict[str, Any] = {}
    for uid in dict.fromkeys((*local, *pack)):
        old, mine, theirs = base.get(uid), local.get(uid), pack.get(uid)
        if mine is not None and theirs is not None:
            merged[uid] = mine if mine == theirs else _merge_dated(old, mine, theirs)
            continue
        kept = mine or theirs
        if old is not None:
            removed_at = removed_there(uid) if mine is not None else removed_here(uid)
            if _without(kept, ("at",)) == _without(old, ("at",)) or (kept.get("global") and kept["at"] <= removed_at):
                continue
        merged[uid] = dict(kept)
    return merged


def with_known_names(state: State, news: Iterable[State]) -> State:
    """先换上其他工作区的数据包里更新的标签名、父标签与媒体库名。

    几个工作区都有新内容要读时，只读到其中一个就按名字合并，会把刚改名的与
    后来新建的、用了原名的当成同一个。

    Args:
        state: 本机的内容
        news: 其他还没读入的数据包

    Returns:
        换过名的内容
    """
    tags, libraries = dict(state["tags"]), dict(state["libraries"])
    latest: dict[str, float] = {}
    for other in news:
        for uid, record in other["libraries"].items():
            mine = state["libraries"].get(uid)
            if mine is not None and record["at"] > latest.get(uid, mine["at"]):
                latest[uid] = record["at"]
                libraries[uid] = {**mine, "name": record["name"]}
        for uid, record in other["tags"].items():
            mine = state["tags"].get(uid)
            if mine is None or not (mine.get("global") and record.get("global")) or record["at"] <= latest.get(uid, mine["at"]):
                continue
            latest[uid] = record["at"]
            tags[uid] = {**_without(mine, ("parent",)), "name": record["name"]}
            parent = record.get("parent")
            if parent is not None:
                parent = parent if parent in state["tags"] else mine.get("parent")
            if parent is not None:
                tags[uid]["parent"] = parent
    return {**state, "tags": tags, "libraries": libraries}


def same_identity(record: Mapping[str, Any], size: int, mtime: float | None) -> bool:
    """大小与修改时间是否都对得上，对得上才算同一个文件。

    Args:
        record: 文件记录
        size: 文件大小
        mtime: 修改时间

    Returns:
        对得上时为 True
    """
    known = record.get("mtime")
    return (
        record["size"] == size and mtime is not None and known is not None
        and abs(mtime - known) <= MTIME_TOLERANCE_SECONDS
    )


def _merge_files(
    base: Mapping[str, Any], local: Mapping[str, Any], pack: Mapping[str, Any], pending: set[str]
) -> dict[str, Any]:
    """合并文件记录。与其他部分不同：数据包里没有某个文件，只说明那台机器没有它。

    一边把文件挪走、另一边改了旧位置上的，改动跟到新位置去。

    Args:
        base: 上次一致时的
        local: 本机的
        pack: 数据包里的
        pending: 本机还没找到对应文件的记录的相对路径

    Returns:
        合并后的记录
    """
    merged: dict[str, Any] = {}
    carried: list[tuple[str, Mapping[str, Any], Mapping[str, Any]]] = []
    for path in dict.fromkeys((*local, *pack)):
        old, mine, theirs = base.get(path), local.get(path), pack.get(path)
        if mine is not None and theirs is not None:
            here = "missing" not in mine and path not in pending
            there = "missing" not in theirs
            left, other = (mine, theirs) if "to" in mine else (theirs, mine)
            if here != there and not same_identity(mine, theirs["size"], theirs["mtime"]) and theirs["mtime"] is not None:
                # 一边没有了，另一边已经是同名的另一个文件
                merged[path] = mine if here else theirs
            elif "to" in left and old is not None and "missing" not in old and "to" not in other:
                merged[path] = left
                if any(other.get(key) != old.get(key) for key in _FILE_DATA):
                    carried.append((path, old, other))
            else:
                merged[path] = dict(mine) if mine == theirs else _merge_record(old or {}, mine, theirs)
                if here or there:
                    merged[path].pop("missing", None)
                    merged[path].pop("to", None)
        elif mine is not None:
            # 两边都没有这个文件了：从现在起算保留期
            merged[path] = {"missing": time.time(), **mine} if path in pending else mine
        elif theirs != old:
            merged[path] = theirs
    for path, old, other in carried:
        trail = [path]
        while (target := merged.get(trail[-1], {}).get("to")) is not None and target not in trail:
            trail.append(target)
        current = merged.get(trail[-1])
        if current is None:
            current = {"size": other["size"], "mtime": other["mtime"], "tags": []}
        moved = {**_merge_record(old, other, current), "size": current["size"], "mtime": current["mtime"]}
        moved.pop("missing", None)
        if "missing" in current:
            moved["missing"] = current["missing"]
        if trail[-1] != path and (has_data(moved) or trail[-1] in merged):
            merged[trail[-1]] = moved
    return merged


def _merge_libraries(base: Mapping[str, Any], local: Mapping[str, Any], pack: Mapping[str, Any]) -> dict[str, Any]:
    """合并媒体库记录。

    一边没有这个库，说明它被删掉、或范围移出了这个工作区。另一边只改了名称、样式这类设置时
    照样算移出：那些设置每个工作区里都存着一份，可能只是从别的工作区读到了新的。

    Args:
        base: 上次一致时的
        local: 本机的
        pack: 数据包里的

    Returns:
        合并后的记录
    """
    merged: dict[str, Any] = {}
    for uid in dict.fromkeys((*local, *pack)):
        old, mine, theirs = base.get(uid), local.get(uid), pack.get(uid)
        if mine is not None and theirs is not None:
            merged[uid] = mine if mine == theirs else _merge_dated(old, mine, theirs)
        elif old is None or set((mine or theirs)["roots"]) != set(old["roots"]):
            merged[uid] = dict(mine or theirs)
    return merged


def relabel(state: State, renamed: Mapping[str, str]) -> State:
    """把一份数据里的标签换成新的标识。

    Args:
        state: 工作区数据
        renamed: 原 uid → 新 uid

    Returns:
        换过标识的数据；两个标签合成一个时，用原本就叫这个 uid 的那条记录
    """
    if not renamed:
        return state

    def follow(uids: Iterable[str]) -> list[str]:
        """换标识并去重，保持顺序。"""
        return list(dict.fromkeys(renamed.get(uid, uid) for uid in uids))

    def moved(tag: Mapping[str, Any]) -> dict[str, Any]:
        """父标签也换。"""
        return {**tag, "parent": renamed.get(tag["parent"], tag["parent"])} if "parent" in tag else dict(tag)

    tags = {renamed.get(uid, uid): moved(tag) for uid, tag in state["tags"].items()}
    tags.update({uid: moved(tag) for uid, tag in state["tags"].items() if uid not in renamed})
    return {
        **state,
        "tags": tags,
        "files": {path: {**item, "tags": sorted(follow(item["tags"]))} for path, item in state["files"].items()},
        "libraries": {uid: {**item, "facets": follow(item["facets"])} for uid, item in state["libraries"].items()},
        "order": follow(state["order"]),
    }


def _tag_paths(tags: Mapping[str, Any]) -> dict[str, tuple[Any, ...]]:
    """每个标签在树里的位置：作用域、是不是维度、从顶级到自己的名称。

    Args:
        tags: 标签记录

    Returns:
        uid → 位置
    """
    paths: dict[str, tuple[Any, ...]] = {}
    for uid in tags:
        trail = [uid]
        while (parent := tags[trail[-1]].get("parent")) in tags and parent not in trail:
            trail.append(parent)
        root = tags[trail[-1]]
        paths[uid] = (bool(root.get("global")), bool(root.get("facet_kind")), *(tags[item]["name"] for item in reversed(trail)))
    return paths


def _align_uids(base: Mapping[str, Any], local: Mapping[str, Any], pack: Mapping[str, Any]) -> dict[str, str]:
    """认出三份数据里位置相同、标识不同的同一个标签。

    同名标签合成一个后会改用较小的 uid，还没读到这次改动的机器仍用原来的。不先对上，
    原来的 uid 会被当成「对方删掉了」，刚用它加上的文件标签也跟着丢。

    Args:
        base: 上次一致时的标签
        local: 本机的标签
        pack: 数据包里的标签

    Returns:
        原 uid → 统一后的 uid（取较小的）
    """
    sides = (base, local, pack)
    if base.keys() == local.keys() == pack.keys():
        return {}
    paths = [_tag_paths(side) for side in sides]
    groups: dict[str, set[str]] = {}
    for one, other in ((0, 1), (0, 2), (1, 2)):
        waiting = {path: uid for uid, path in paths[other].items() if uid not in sides[one]}
        for uid, path in paths[one].items():
            match = waiting.get(path) if uid not in sides[other] else None
            if match is None:
                continue
            group = groups.get(uid, {uid}) | groups.get(match, {match})
            # 同一份数据里的两个标签不会是同一个
            if all(len(group & side.keys()) < 2 for side in sides):
                groups.update(dict.fromkeys(group, group))
    return {uid: min(group) for uid, group in groups.items() if uid != min(group)}


def _keep_used_tags(merged: dict[str, Any], local: LocalState) -> None:
    """留下这个工作区以外还用着的全局标签，连同合并后它们上面的父标签，并保持都是全局的。

    写数据包的那台机器可能没有其他工作区，看不到这些标签还有用。

    Args:
        merged: 合并后的标签，就地修改
        local: 本机的内容
    """
    mine = local.state["tags"]

    def is_global(uid: str) -> bool:
        """顺着父标签看它最终是不是全局标签。"""
        seen = {uid}
        while (parent := merged[uid].get("parent")) in merged and parent not in seen:
            seen.add(parent)
            uid = parent
        return bool(merged[uid].get("global"))

    waiting = [uid for uid in local.elsewhere if uid in mine]
    seen: set[str] = set()
    while waiting:
        uid = waiting.pop()
        if uid in seen:
            continue
        seen.add(uid)
        if uid not in merged:
            merged[uid] = dict(mine[uid])
        elif mine[uid].get("global") and not is_global(uid):
            record = {**_without(merged[uid], ("parent",)), "global": True}
            if "parent" in mine[uid]:
                record["parent"] = mine[uid]["parent"]
            merged[uid] = record
        # 父标签只有合并后仍在它上面的才留：子标签已经提升、挪走的，原来的父标签照删
        if merged[uid].get("parent") in mine:
            waiting.append(merged[uid]["parent"])
    for uid in local.linked_elsewhere & seen:
        # 维度不能直接挂在文件上
        if merged[uid].get("facet_kind") and not mine[uid].get("facet_kind"):
            merged[uid] = {key: value for key, value in merged[uid].items() if not key.startswith("facet_")}


def _fill(target: dict[str, Any], other: Mapping[str, Any]) -> None:
    """用另一条记录补上空着的字段。

    Args:
        target: 被补的记录，就地修改
        other: 另一条记录
    """
    for key, value in other.items():
        if key != "parent" and target.get(key) in _BLANK:
            target[key] = value


def _unify_tags(tags: Mapping[str, Any], local: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """整理标签树：断开环与失效的父标签，把同级同名的合成一个。

    两台机器各自建过同名标签时 uid 不同，合成一个并统一用较小的 uid：哪台机器来合并
    结果都一样，不会来回改。普通标签与浏览维度同名时不能合（维度不能直接加给文件），
    给普通标签换个名字。

    Args:
        tags: 合并后的标签
        local: 本机的标签，同名时以它的字段为准

    Returns:
        (父标签在前的标签, 原 uid → 保留的 uid)
    """
    children: dict[str | None, list[str]] = defaultdict(list)
    for uid, tag in tags.items():
        parent = tag.get("parent")
        children[parent if parent in tags and parent != uid else None].append(uid)

    result: dict[str, Any] = {}
    renamed: dict[str, str] = {}
    placed: set[str] = set()

    def place(level: list[tuple[str | None, list[str]]]) -> None:
        """从一层标签开始逐层往下放。"""
        while level:
            following: list[tuple[str | None, list[str]]] = []
            for parent, uids in level:
                groups: dict[tuple[Any, ...], list[str]] = defaultdict(list)
                facets: set[tuple[Any, ...]] = set()
                for uid in uids:
                    # 子标签与父标签同属一个作用域，维度一律是全局的
                    scope = bool((tags[uid] if parent is None else result[parent]).get("global"))
                    is_facet = parent is None and bool(tags[uid].get("facet_kind"))
                    groups[(scope or is_facet, tags[uid]["name"], is_facet)].append(uid)
                    if is_facet:
                        facets.add((True, tags[uid]["name"]))
                names = {key[1] for key in groups}
                for (scope, name, is_facet), group in groups.items():
                    keep = min(group)
                    preferred = next((uid for uid in group if uid in local), keep)
                    record = dict(tags[preferred])
                    for uid in group:
                        _fill(record, tags[uid])
                        placed.add(uid)
                        if uid != keep:
                            renamed[uid] = keep
                    if not is_facet and (scope, name) in facets:
                        label, number = f"{name}（标签）", 2
                        while label in names:
                            label, number = f"{name}（标签 {number}）", number + 1
                        names.add(label)
                        record["name"] = label
                    record.pop("parent", None)
                    record.pop("global", None)
                    if parent is not None:
                        record["parent"] = parent
                        record.pop("facet_kind", None)
                    if not (parent is None and record.get("facet_kind")):
                        record.pop("facet_multi", None)
                    if scope:
                        record["global"] = True
                    result[keep] = record
                    kids = [kid for uid in group for kid in children.get(uid, ()) if kid not in placed]
                    if kids:
                        following.append((keep, kids))
            level = following

    place([(None, children[None])])
    # 剩下的都在环里（两边各把对方挪到自己下面）：从标识最小的断开
    while len(placed) < len(tags):
        loose = min(uid for uid in tags if uid not in placed)
        existing = {(bool(tag.get("global")), tag["name"]) for tag in result.values() if "parent" not in tag}
        tag = dict(tags[loose])
        while (bool(tag.get("global")), tag["name"]) in existing:
            tag["name"] += "（标签）"
        for siblings in children.values():
            if loose in siblings:
                siblings.remove(loose)
        tags = {**tags, loose: tag}
        place([(None, [loose])])
    return result, renamed


def _follow(uids: Iterable[str], renamed: Mapping[str, str], known: Mapping[str, Any]) -> list[str]:
    """换成合并后的 uid，去掉已经不在的。

    Args:
        uids: 原来的 uid
        renamed: 原 uid → 保留的 uid
        known: 合并后的记录

    Returns:
        去重后的 uid，保持顺序
    """
    return [uid for uid in dict.fromkeys(renamed.get(uid, uid) for uid in uids) if uid in known]


def exclusive_values(tags: Mapping[str, Any]) -> dict[str, tuple[str, str]]:
    """找出不可交叉维度下的标签各属于哪个取值。

    Args:
        tags: 标签记录，父标签在前

    Returns:
        标签 uid → (维度 uid, 取值 uid)
    """
    places: dict[str, tuple[str, str]] = {}
    for uid, tag in tags.items():
        parent = tag.get("parent")
        if parent in places:
            places[uid] = places[parent]
        elif parent is not None and tags[parent].get("facet_multi") is False:
            places[uid] = (parent, uid)
    return places


def settle_exclusive(
    uids: Iterable[str], local: Iterable[str], pack: Iterable[str], places: Mapping[str, tuple[str, str]]
) -> list[str]:
    """合并后同一个不可交叉维度下出现多个取值时，留本机的那个。

    某一边原来就带着这几个取值的（把维度改成不可交叉之前留下的）不动。

    Args:
        uids: 合并后的标签
        local: 本机的标签
        pack: 数据包里的标签
        places: exclusive_values 的结果

    Returns:
        整理后的标签，升序
    """
    def values(tag_uids: Iterable[str]) -> dict[str, set[str]]:
        """按维度归拢取值。"""
        grouped: dict[str, set[str]] = defaultdict(set)
        for uid in tag_uids:
            if uid in places:
                grouped[places[uid][0]].add(places[uid][1])
        return grouped

    result = set(uids)
    merged = values(result)
    if any(len(group) > 1 for group in merged.values()):
        mine, theirs = values(local), values(pack)
        for facet, group in merged.items():
            if len(group) < 2 or group in (mine.get(facet), theirs.get(facet)):
                continue
            keep = mine.get(facet) or {min(group)}
            result = {uid for uid in result if uid not in places or places[uid][0] != facet or places[uid][1] in keep}
    return sorted(result)


def _unify_libraries(libraries: Mapping[str, Any], local: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """把同名的媒体库合成一个：媒体库名称全局唯一，范围与维度取并集。

    Args:
        libraries: 合并后的媒体库
        local: 本机的媒体库，同名时以它的设置为准

    Returns:
        (媒体库, 原 uid → 保留的 uid)
    """
    groups: dict[str, list[str]] = defaultdict(list)
    for uid, library in libraries.items():
        groups[library["name"]].append(uid)
    result: dict[str, Any] = {}
    renamed: dict[str, str] = {}
    for group in groups.values():
        keep = min(group)
        record = dict(libraries[next((uid for uid in group if uid in local), keep)])
        for uid in group:
            for key in ("roots", "facets"):
                record[key] = list(dict.fromkeys([*record[key], *libraries[uid][key]]))
            _fill(record, libraries[uid])
            if uid != keep:
                renamed[uid] = keep
        result[keep] = record
    return result, renamed


def merge_order(base: list[str], local: list[str], pack: list[str]) -> list[str]:
    """合并标签顺序。

    Args:
        base: 上次一致时的顺序
        local: 本机的顺序
        pack: 数据包里的顺序

    Returns:
        本机没重排过时采用数据包的先后，否则保持本机的；只在数据包里有的插在它的前一个之后
    """
    in_local, in_pack, in_base = set(local), set(pack), set(base)
    shared = [uid for uid in local if uid in in_pack]
    untouched = bool(base) and [uid for uid in shared if uid in in_base] == [
        uid for uid in base if uid in in_local and uid in in_pack
    ]
    source = iter([uid for uid in pack if uid in in_local] if untouched else shared)
    result = [next(source) if uid in in_pack else uid for uid in local]

    followers: dict[str | None, list[str]] = defaultdict(list)
    previous: str | None = None
    for uid in pack:
        if uid in in_local:
            previous = uid
        else:
            followers[previous].append(uid)
    merged = followers.pop(None, [])
    for uid in result:
        merged.append(uid)
        merged.extend(followers.get(uid, ()))
    return merged


def _match_case(paths: Mapping[str, Any], local: Iterable[str]) -> dict[str, Any]:
    """让路径的大小写跟本机一致：Windows 上只差大小写的是同一个文件。

    Args:
        paths: 按相对路径索引的记录
        local: 本机的相对路径

    Returns:
        换过写法的记录
    """
    by_folded: dict[str, str | None] = {}
    for path in local:
        folded = path.casefold()
        by_folded[folded] = None if folded in by_folded else path
    result: dict[str, Any] = {}
    for path, item in paths.items():
        target = path if path in local else by_folded.get(path.casefold()) or path
        # 同一个文件有两种写法时，不让空的那条盖掉有内容的
        if target not in result or has_data(item):
            result[target] = item
    return result


def merge_states(
    base: State | None, local_state: LocalState, pack: State, saved_at: float = 0.0
) -> MergeResult:
    """三方合并两份工作区数据。纯计算，不碰数据库。

    Args:
        base: 上次一致时的内容；第一次读到这个数据包时为 None
        local_state: 本机的内容（build_state 以 full 读出的）
        pack: 数据包里的内容
        saved_at: 数据包的保存时间

    Returns:
        合并结果
    """
    base, local, gone = base or empty_state(), local_state.state, pack.get("gone", {})
    links = resolve_aliases({
        **local_state.aliases,
        **{uid: item["into"] for uid, item in gone.items() if "into" in item and uid not in pack["tags"]},
    })
    # 并进的那个后来也删了、本机又没见过它的，当成单纯删掉
    links = {
        uid: into for uid, into in links.items()
        if uid not in local["tags"] or into in local["tags"] or into in pack["tags"]
    }
    base, local, pack = (relabel(side, links) for side in (base, local, pack))
    aligned = _align_uids(base["tags"], local["tags"], pack["tags"])
    base, local, pack = (relabel(side, aligned) for side in (base, local, pack))
    aligned = {**aligned, **{uid: aligned.get(into, into) for uid, into in links.items()}}
    merged_tags = _merge_tags(
        base["tags"], local["tags"], pack["tags"],
        lambda uid: gone[uid]["at"] if uid in gone else saved_at, lambda uid: local_state.deleted.get(uid, 0.0),
    )
    # 只有等着文件的记录在用、对方删得比本机改得晚的，不算还在用：那些记录里的它也该一起去掉
    outdated = {
        uid for uid in local_state.waiting_elsewhere
        if uid in gone and uid in local["tags"] and gone[uid]["at"] >= local["tags"][uid]["at"]
    }
    _keep_used_tags(merged_tags, replace(
        local_state, state=local,
        elsewhere={aligned.get(uid, uid) for uid in local_state.elsewhere - outdated},
        linked_elsewhere={aligned.get(uid, uid) for uid in local_state.linked_elsewhere - outdated},
    ))
    tags, renamed = _unify_tags(merged_tags, local["tags"])

    facets = {uid: tag for uid, tag in tags.items() if tag.get("facet_kind")}
    # 维度本身不能加给文件，媒体库只能用维度
    plain = {uid: tag for uid, tag in tags.items() if uid not in facets}

    def follow_files(records: Mapping[str, Any]) -> dict[str, Any]:
        """文件记录里的标签换成合并后的。"""
        return {
            path: {**item, "tags": sorted(_follow(item["tags"], renamed, plain))}
            for path, item in _match_case(records, local["files"]).items()
        }

    def follow_libraries(records: Mapping[str, Any]) -> dict[str, Any]:
        """媒体库记录里的维度换成合并后的。"""
        return {uid: {**item, "facets": _follow(item["facets"], renamed, facets)} for uid, item in records.items()}

    # 各方都先换成合并后的标签再比，换标识、删标签才不会被当成对每个文件的改动
    old_files, mine, theirs = (follow_files(side["files"]) for side in (base, local, pack))
    files = _merge_files(old_files, mine, theirs, local_state.pending.keys() - local_state.file_ids.keys())
    places = exclusive_values(tags)
    if places:
        for path, record in files.items():
            record["tags"] = settle_exclusive(
                record["tags"], mine.get(path, {}).get("tags", ()), theirs.get(path, {}).get("tags", ()), places
            )

    libraries, library_uids = _unify_libraries(
        _merge_libraries(*(follow_libraries(side["libraries"]) for side in (base, local, pack))), local["libraries"]
    )

    order = merge_order(*(_follow(side["order"], renamed, tags) for side in (base, local, pack)))
    folders = {}
    for path in dict.fromkeys((*local["folders"], *pack["folders"])):
        cover = _merge_value(base["folders"].get(path), local["folders"].get(path), pack["folders"].get(path))
        if cover is not None:
            folders[path] = cover
    return MergeResult(
        state={"tags": tags, "files": files, "libraries": libraries, "folders": folders, "order": order},
        tag_uids={**renamed, **{uid: renamed.get(new, new) for uid, new in aligned.items()}},
        library_uids=library_uids,
        stay=frozenset(path for path, item in theirs.items() if "missing" in item and has_data(item)),
    )

