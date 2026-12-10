"""标签与文件标记的导入导出服务

提供 .thpack 格式（THPK magic + 版本号 + gzip(JSON)）的序列化、
反序列化、文件匹配引擎，以及导入提交。

文件格式（二进制）:
    bytes[0..3]   = b"THPK"            魔数（magic header）
    bytes[4]      = 0x04                schema 版本号（导出写 4，导入接受 1–4）
    bytes[5..]    = gzip(JSON body)     gzip 压缩后的 JSON 主体

JSON 主体（版本 4）::

    {
        "schema_version": 4,
        "exported_at": "2026-11-17T08:00:00+00:00",
        "source_workspace": "E:/ws",
        "tags": [
            {"export_id": "t_1", "name": "导演", "color": null, "icon": null,
             "description": null, "parent_export_id": null, "facet_kind": "person",
             "facet_multi": true, "scope": "global"}
        ],
        "files": [
            {"rel_path": "电影/花样年华.mkv", "name": "花样年华.mkv", "size": 1024,
             "mtime": 1700000000.0, "tag_export_ids": ["t_2"], "thumbnail": null,
             "title": "花样年华", "year": 2000, "cover_mode": "thumbnail"}
        ],
        "libraries": [
            {"name": "电影", "root_rel": "电影", "root_rels": ["电影", "纪录片"],
             "card_style": "poster", "media_types": ["video"], "icon": null,
             "position": 0, "facet_export_ids": ["t_1"]}
        ]
    }

版本差异：v2 在文件记录上增加 ``thumbnail``；v3 增加标签的 ``facet_kind``、
文件的 ``title`` 与 ``year``、顶层的 ``libraries``；v4 增加标签的 ``facet_multi``
（维度的取值能否交叉，缺省为可交叉）。读取旧版本的包时，缺少的字段取默认值。
标签的 ``scope`` 是后来在 v4 里补上的可选字段：``"global"`` 表示全局标签（含维度树
与全局普通标签），``"workspace"`` 表示工作区标签；缺省按工作区标签处理（维度树
仍按 ``facet_kind`` 认作全局），所以不认识这个字段的读取方会把全局普通标签导入成
目标工作区的标签，不会丢失。标签的 ``cover_path`` 与媒体信息的 ``cover_path`` 是本机绝对
路径，换一台机器就失效，不导出。
文件记录的 ``cover_mode`` 也是后来在 v4 里补上的可选字段：只有 ``"thumbnail"``
（固定用视频自身截图作封面）一种取值，没有设置时不写；不认识的取值按缺失处理。
导入时只对视频生效，且只在本地既没有手动封面、也没有设过封面来源时写入，不覆盖
本地设置；不认识这个字段的读取方直接忽略，不升版本号。
媒体截图（media_stills）存于本机数据目录 stills/，同样不导出，换机器后需要重新添加。
媒体库的 ``card_style`` 后来在 v4 里补上 ``portrait``（3:4）、``landscape``（4:3）、
``square``（1:1）三种取值；不认识它们的读取方（如 0.11.x）按 ``poster`` 导入，不会报错。

媒体库不属于任何工作区，范围可以是分属不同工作区的多个目录。标签包按工作区
导出，所以只带范围里有这个工作区目录的库，``root_rels`` 只含落在这个工作区
里的那些目录（相对工作区根）；``root_rel`` 是其中第一个，留给只认一个范围
目录的读取方。维度与取值是全局标签：导出时随工作区的标签一起写出，导入时
根带 ``facet_kind`` 的整棵树建成全局标签；维度本身的文件关联丢弃（个数记在
导入统计里），维度下超过一层的标签并入它所属的取值。
"""

from __future__ import annotations

import gzip
import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from sqlalchemy import select

from ..db.models import File, FileTag, Tag
from ..db.repo import COVER_MODE_FILE_TYPES, COVER_MODES, Repo, split_media_types
from ..utils.paths import MAX_LIBRARY_ROOTS, is_within, outermost_roots, path_prefix

logger = logging.getLogger(__name__)

# .thpack 文件格式相关常量
MAGIC_HEADER = b"THPK"
# v2 新增 ExportedFile.thumbnail（可选 base64 字符串）；
# v3 新增标签的 facet_kind、文件的 title/year 与顶层的媒体库 libraries；
# v4 新增标签的 facet_multi（维度的取值能否交叉）
EXPORT_SCHEMA_VERSION = 4
SUPPORTED_SCHEMA_VERSIONS = {1, 2, 3, 4}
MTIME_TOLERANCE_SECONDS = 2.0  # mtime 比对容差（秒），适配 FAT/exFAT 等低精度文件系统
THUMBNAIL_EXPORT_TYPES = {"image", "video"}  # 仅这两类文件携带缩略图

# 标签包来自外部，读取与写库时按接口的校验规则清洗（与 api/routes.py、
# api/library.py 的取值范围一致）：不认识的取值按缺失处理，不让非法数据进库
_FACET_KINDS = ("person", "category")
_CARD_STYLES = ("poster", "frame", "portrait", "landscape", "square")
_LIBRARY_MEDIA_TYPES = ("video", "image", "audio")
_DEFAULT_CARD_STYLE = "poster"
_DEFAULT_MEDIA_TYPES: tuple[str, ...] = ("video",)
_MEDIA_YEAR_MIN, _MEDIA_YEAR_MAX = 1800, 2200


class ThpackFormatError(ValueError):
    """.thpack 文件格式异常"""


# ====================================================================
# 数据结构
# ====================================================================


@dataclass(frozen=True)
class ExportedTag:
    """导出文件中的单个标签记录

    Attributes:
        export_id: 包内的标签标识，文件记录与媒体库用它引用标签
        name: 标签名称
        color: 颜色
        icon: emoji 图标
        description: 描述
        parent_export_id: 父标签的 export_id；父标签不在包里时为 None
        facet_kind: 浏览维度类型（person / category），普通标签为 None。v3 起导出
        facet_multi: 维度的取值能否交叉，False 时一个文件在该维度下只有一个取值；
            普通标签与 v4 之前的包为 True。v4 起导出
        global_scope: 是否为全局标签（包里 ``scope`` 为 ``"global"``）。缺省 False，
            即导入到目标工作区；维度树另按 facet_kind 认作全局
    """

    export_id: str
    name: str
    color: str | None
    icon: str | None
    description: str | None
    parent_export_id: str | None
    facet_kind: str | None = None
    facet_multi: bool = True
    global_scope: bool = False


@dataclass(frozen=True)
class ExportedFile:
    """导出文件中的单条文件标记记录

    Attributes:
        rel_path: 相对源工作区根的 POSIX 路径
        name: 文件名
        size: 文件大小（字节）
        mtime: 修改时间戳，匹配本地文件时带容差比较
        tag_export_ids: 该文件关联的标签 export_id
        thumbnail: base64(small 缩略图字节)；None 表示未携带。v2 起导出
        title: 片名（media_meta.title）。v3 起导出
        year: 年份（media_meta.year）。v3 起导出
        cover_mode: 封面来源（media_meta.cover_mode），只有 'thumbnail' 或 None。
            v4 里补上的可选字段
    """

    rel_path: str
    name: str
    size: int
    mtime: float | None
    tag_export_ids: tuple[str, ...]
    thumbnail: str | None = None
    title: str | None = None
    year: int | None = None
    cover_mode: str | None = None


@dataclass(frozen=True)
class ExportedLibrary:
    """导出文件中的单个媒体库记录（v3 起）

    媒体库只是标签的浏览视图，这里只带它自己的设置；文件与取值的关联
    仍在文件记录的 tag_export_ids 里。

    Attributes:
        name: 媒体库名称
        root_rel: 第一个范围目录相对工作区根的 POSIX 路径，工作区根本身为空串
        card_style: 卡片样式，见 _CARD_STYLES
        media_types: 收录的文件类型
        icon: 图标，可为空
        position: 在源工作区侧栏中的顺序
        facet_export_ids: 维度标签的 export_id，按维度条上的顺序；只含同一个包里的标签
        root_rels: 落在导出工作区里的全部范围目录（相对工作区根）；
            只有 root_rel 的旧记录读成只含它一个
    """

    name: str
    root_rel: str = ""
    card_style: str = _DEFAULT_CARD_STYLE
    media_types: tuple[str, ...] = _DEFAULT_MEDIA_TYPES
    icon: str | None = None
    position: int = 0
    facet_export_ids: tuple[str, ...] = ()
    root_rels: tuple[str, ...] = ()


@dataclass(frozen=True)
class ExportPayload:
    """解析后的导出数据载荷

    Attributes:
        schema_version: 包的 schema 版本号
        exported_at: 导出时间（ISO 8601）
        source_workspace: 源工作区根（POSIX 形式）
        tags: 标签记录
        files: 文件标记记录
        libraries: 媒体库记录；v3 之前的包为空元组
    """

    schema_version: int
    exported_at: str
    source_workspace: str
    tags: tuple[ExportedTag, ...]
    files: tuple[ExportedFile, ...]
    libraries: tuple[ExportedLibrary, ...] = ()


@dataclass
class FileMatchEntry:
    """单条导出文件记录的匹配结果"""

    exported: ExportedFile
    candidates: list[int] = field(default_factory=list)  # 命中的本地 file.id 列表


@dataclass
class MatchResult:
    """整体匹配结果分类"""

    unique: list[FileMatchEntry] = field(default_factory=list)      # 唯一命中
    multiple: list[FileMatchEntry] = field(default_factory=list)    # 多匹配
    unmatched: list[FileMatchEntry] = field(default_factory=list)   # 未匹配


# ====================================================================
# 外部数据清洗（导入时使用，规则与接口校验一致）
# ====================================================================


def _clean_text(value: Any) -> str | None:
    """把可选的文本字段规范成去掉首尾空白的字符串。

    Args:
        value: 包里的原始值

    Returns:
        去掉首尾空白后的字符串；不是字符串或只有空白时为 None
    """
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _clean_facet_kind(value: Any) -> str | None:
    """校验浏览维度类型。

    Args:
        value: 包里的 facet_kind

    Returns:
        person 或 category；其他取值（含未来版本新增的类型）按普通标签处理，返回 None
    """
    kind = _clean_text(value)
    return kind if kind in _FACET_KINDS else None


def _clean_facet_multi(value: Any) -> bool:
    """校验维度的取值能否交叉。

    Args:
        value: 包里的 facet_multi

    Returns:
        只有字面值 false 返回 False（不可交叉），其余（含缺失）一律当作可交叉
    """
    return value is not False


def _clean_cover_mode(value: Any) -> str | None:
    """清洗包里的封面来源：只认 'thumbnail'，其他取值按缺失处理。

    Args:
        value: 包里的 cover_mode

    Returns:
        'thumbnail' 或 None
    """
    return value if isinstance(value, str) and value in COVER_MODES else None


def _clean_year(value: Any) -> int | None:
    """校验年份。

    Args:
        value: 包里的 year

    Returns:
        1800–2200 之间的整数；其他值返回 None
    """
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if _MEDIA_YEAR_MIN <= value <= _MEDIA_YEAR_MAX else None


def _clean_card_style(value: Any) -> str:
    """校验卡片样式。

    Args:
        value: 包里的 card_style

    Returns:
        _CARD_STYLES 中的一种；不认识的取值按默认的 poster 处理
    """
    return value if isinstance(value, str) and value in _CARD_STYLES else _DEFAULT_CARD_STYLE


def _clean_media_types(value: Any) -> tuple[str, ...]:
    """校验媒体库收录的文件类型。

    Args:
        value: 包里的 media_types

    Returns:
        认识的类型，去重并保持原顺序；一个都不剩时取默认值（只收视频）
    """
    if not isinstance(value, (list, tuple)):
        return _DEFAULT_MEDIA_TYPES
    types = tuple(
        dict.fromkeys(item for item in value if isinstance(item, str) and item in _LIBRARY_MEDIA_TYPES)
    )
    return types or _DEFAULT_MEDIA_TYPES


def _clean_root_rel(value: Any) -> str | None:
    """规范媒体库范围目录的相对路径。

    Args:
        value: 包里的 root_rel；缺失（None）视为工作区根

    Returns:
        去掉多余分隔符与「.」段后的 POSIX 相对路径，工作区根为空串；
        不是字符串，或是绝对路径、带盘符、含「..」段（会跳出工作区）时返回 None
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        return None
    raw = value.replace("\\", "/")
    if raw.startswith("/"):
        return None
    parts = [part for part in raw.split("/") if part not in ("", ".")]
    # 「:」只会出现在盘符或 NTFS 备用数据流里，Windows 文件名本身不允许
    if any(part == ".." or ":" in part for part in parts):
        return None
    return "/".join(parts)


# ====================================================================
# 导出（序列化）
# ====================================================================


def _relative_root(root: str, workspace_posix: str) -> str | None:
    """范围目录相对工作区根的路径。

    Args:
        root: 范围目录（POSIX 形式）
        workspace_posix: POSIX 形式的工作区根

    Returns:
        相对路径，工作区根本身为空串；不在这个工作区里时返回 None
    """
    if not is_within(root, workspace_posix):
        return None
    prefix = workspace_posix.rstrip("/")
    rel = Path(root).as_posix()[len(prefix):].strip("/")
    return _clean_root_rel(rel)


def _export_libraries(
    repo: Repo,
    workspace_posix: str,
    tag_id_to_export_id: Mapping[int, str],
) -> list[dict[str, Any]]:
    """收集范围落在这个工作区里的媒体库，转成标签包里的记录。

    媒体库不属于任何工作区。范围里至少有一个目录在这个工作区之下的库才导出，
    范围只写这些目录（相对工作区根）；其他工作区里的目录进不了这个包。

    Args:
        repo: 数据访问层实例
        workspace_posix: POSIX 形式的工作区根
        tag_id_to_export_id: 本次导出的标签 ID → export_id

    Returns:
        媒体库记录，按侧栏顺序；维度只保留本次导出的标签
    """
    libraries = repo.list_media_libraries()
    if not libraries:
        return []

    ids = [int(library.id) for library in libraries]
    roots_map = repo.get_library_roots_map(ids)
    facets_map = repo.get_library_facets_map(ids)
    records: list[dict[str, Any]] = []
    for library in libraries:
        rels = [
            rel for rel in (_relative_root(root, workspace_posix) for root in roots_map.get(int(library.id), []))
            if rel is not None
        ]
        if not rels:
            continue
        records.append(
            {
                "name": library.name,
                "root_rel": rels[0],
                "root_rels": rels,
                "card_style": library.card_style,
                "media_types": list(split_media_types(library.media_types)),
                "icon": library.icon,
                "position": int(library.position or 0),
                "facet_export_ids": [
                    tag_id_to_export_id[tag_id]
                    for tag_id in facets_map.get(int(library.id), [])
                    if tag_id in tag_id_to_export_id
                ],
            }
        )
    return records


def export_workspace(
    repo: Repo,
    workspace: str,
    tag_ids: Iterable[int] | None = None,
    include_thumbnails: bool = False,
) -> bytes:
    """导出指定 workspace 的标签树、文件标记关联与媒体库

    标签带上浏览维度类型（全局的维度树一并导出），文件记录带上片名与年份，
    媒体库的范围目录写成相对工作区根的路径。标签头像与媒体封面（cover_path）
    是本机绝对路径，不导出。

    Args:
        repo: 数据访问层实例
        workspace: 工作目录路径，限定导出范围
        tag_ids: 可选，仅导出这些标签 ID（默认导出该 workspace 下所有标签）；
            媒体库的维度列表同样只保留这些标签
        include_thumbnails: 是否将本地已生成的 small 缩略图（仅图片/视频）以
            base64 内联到导出包中。原始缩略图缺失时静默跳过该条。

    Returns:
        .thpack 二进制内容（含 magic + 版本号 + gzip JSON）
    """
    workspace_posix = Path(workspace).as_posix()

    # 收集 workspace 下的标签。维度与取值是全局标签，也是这个工作区的整理成果，
    # 连同它们在这个工作区里的文件关联一并导出
    stmt = select(Tag).where(Tag.workspace == workspace_posix)
    all_tags = list(repo.session.execute(stmt).scalars())
    known = {int(tag.id) for tag in all_tags}
    facet_tree = set(repo.facet_tree_tag_ids())
    all_tags.extend(tag for tag in repo.get_tags_by_ids(facet_tree) if int(tag.id) not in known)
    known.update(int(tag.id) for tag in all_tags)
    # 全局普通标签在工作区视角的标签面板里与工作区标签并列显示，文件也能挂上它们，
    # 同样导出（带 scope=global，导入时仍建成全局标签）
    global_stmt = select(Tag).where(Tag.workspace.is_(None)).order_by(Tag.id.asc())
    all_tags.extend(
        tag for tag in repo.session.execute(global_stmt).scalars()
        if int(tag.id) not in known and int(tag.id) not in facet_tree
    )

    if tag_ids is not None:
        wanted = set(int(t) for t in tag_ids)
        all_tags = [t for t in all_tags if int(t.id) in wanted]

    tag_id_to_export_id: dict[int, str] = {
        int(t.id): f"t_{int(t.id)}" for t in all_tags
    }

    exported_tags: list[dict[str, Any]] = []
    for tag in all_tags:
        parent_export_id: str | None = None
        if tag.parent_id is not None and int(tag.parent_id) in tag_id_to_export_id:
            parent_export_id = tag_id_to_export_id[int(tag.parent_id)]
        exported_tags.append(
            {
                "export_id": tag_id_to_export_id[int(tag.id)],
                "name": tag.name,
                "color": tag.color,
                "icon": tag.icon,
                "description": tag.description,
                "parent_export_id": parent_export_id,
                "facet_kind": tag.facet_kind,
                "facet_multi": tag.facet_multi is not False,
                "scope": "global" if tag.workspace is None else "workspace",
            }
        )

    # 收集这些标签关联的文件（同时限定文件路径在 workspace 下）
    exported_files: list[dict[str, Any]] = []
    if all_tags:
        tag_ids_list = [int(t.id) for t in all_tags]

        # 一次拉取所有关联，按 file_id 聚合 tag_id
        rel_stmt = (
            select(FileTag.file_id, FileTag.tag_id)
            .join(File, File.id == FileTag.file_id)
            .where(
                FileTag.tag_id.in_(tag_ids_list),
                path_prefix(File.path, workspace_posix),
            )
        )
        file_to_tags: dict[int, list[int]] = {}
        for file_id, tag_id in repo.session.execute(rel_stmt).all():
            file_to_tags.setdefault(int(file_id), []).append(int(tag_id))

        if file_to_tags:
            files = repo.get_files_by_ids(file_to_tags.keys())
            # 片名、年份与封面来源随文件记录导出；media_meta.cover_path 是本机路径，不导出
            meta_map = repo.get_media_meta_map(file_to_tags.keys())
            workspace_root = Path(workspace_posix)
            thumb_service = None
            if include_thumbnails:
                from .thumbnail_service import get_thumbnail_service
                thumb_service = get_thumbnail_service()
            thumb_attempt = 0
            thumb_embedded = 0
            for f in files:
                file_path = Path(str(f.path))
                try:
                    rel_path = file_path.relative_to(workspace_root).as_posix()
                except ValueError:
                    # 文件不在 workspace 下，跳过（理论上 SQL 已经过滤）
                    continue

                tag_export_ids = [
                    tag_id_to_export_id[tid]
                    for tid in file_to_tags[int(f.id)]
                    if tid in tag_id_to_export_id
                ]

                thumbnail_b64: str | None = None
                if thumb_service is not None and str(f.type) in THUMBNAIL_EXPORT_TYPES:
                    thumb_attempt += 1
                    # small 尺寸日常浏览不会触发生成，导出时按需生成；
                    # 失败（解码异常 / ffmpeg 缺失等）静默跳过该条
                    try:
                        thumb_service.generate_thumbnail(str(f.path), "small")
                    except Exception:
                        pass
                    thumb_path = thumb_service.get_thumbnail_path(str(f.path), "small")
                    if thumb_path.exists():
                        try:
                            import base64
                            thumbnail_b64 = base64.b64encode(thumb_path.read_bytes()).decode("ascii")
                            thumb_embedded += 1
                        except OSError:
                            thumbnail_b64 = None

                meta = meta_map.get(int(f.id))
                record = {
                    "rel_path": rel_path,
                    "name": f.name,
                    "size": int(f.size or 0),
                    "mtime": float(f.modified_at) if f.modified_at is not None else None,
                    "tag_export_ids": tag_export_ids,
                    "thumbnail": thumbnail_b64,
                    "title": meta.title if meta is not None else None,
                    "year": int(meta.year) if meta is not None and meta.year is not None else None,
                }
                # 可选字段：只有设过封面来源时才写
                cover_mode = _clean_cover_mode(meta.cover_mode if meta is not None else None)
                if cover_mode is not None:
                    record["cover_mode"] = cover_mode
                exported_files.append(record)

            if include_thumbnails:
                logger.info(
                    "[tag_transfer] export workspace=%s thumb_attempt=%d thumb_embedded=%d",
                    workspace_posix, thumb_attempt, thumb_embedded,
                )

    body = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "source_workspace": workspace_posix,
        "tags": exported_tags,
        "files": exported_files,
        "libraries": _export_libraries(repo, workspace_posix, tag_id_to_export_id),
    }

    json_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
    compressed = gzip.compress(json_bytes)
    return MAGIC_HEADER + bytes([EXPORT_SCHEMA_VERSION]) + compressed


# ====================================================================
# 导入（反序列化）
# ====================================================================


def _parse_tag(item: Mapping[str, Any]) -> ExportedTag:
    """把包里的一条标签记录转成 ExportedTag。

    Args:
        item: JSON 中的标签对象

    Returns:
        标签记录；v3 之前的包没有 facet_kind，取 None；v4 之前的包没有 facet_multi，取 True

    Raises:
        KeyError: 缺少 export_id 或 name（由 parse_thpack 统一转成格式错误）
    """
    return ExportedTag(
        export_id=str(item["export_id"]),
        name=str(item["name"]),
        color=item.get("color"),
        icon=item.get("icon"),
        description=item.get("description"),
        parent_export_id=item.get("parent_export_id"),
        facet_kind=_clean_facet_kind(item.get("facet_kind")),
        facet_multi=_clean_facet_multi(item.get("facet_multi")),
        global_scope=item.get("scope") == "global",
    )


def _parse_file(item: Mapping[str, Any]) -> ExportedFile:
    """把包里的一条文件记录转成 ExportedFile。

    Args:
        item: JSON 中的文件对象

    Returns:
        文件记录；旧版本的包没有 thumbnail、title、year、cover_mode，取 None

    Raises:
        KeyError: 缺少 rel_path 或 name
        ValueError: size、mtime 不是数字（由 parse_thpack 统一转成格式错误）
    """
    return ExportedFile(
        rel_path=str(item["rel_path"]),
        name=str(item["name"]),
        size=int(item.get("size") or 0),
        mtime=(float(item["mtime"]) if item.get("mtime") is not None else None),
        tag_export_ids=tuple(str(tid) for tid in item.get("tag_export_ids", [])),
        thumbnail=(str(item["thumbnail"]) if item.get("thumbnail") else None),
        title=_clean_text(item.get("title")),
        year=_clean_year(item.get("year")),
        cover_mode=_clean_cover_mode(item.get("cover_mode")),
    )


def _parse_library(item: Mapping[str, Any]) -> ExportedLibrary | None:
    """把包里的一条媒体库记录转成 ExportedLibrary。

    缺失的字段取默认值，不认识的卡片样式与文件类型按缺失处理。

    Args:
        item: JSON 中的媒体库对象

    Returns:
        媒体库记录；名称为空，或没有一个不跳出工作区的范围目录时返回 None（这一条不导入）
    """
    name = _clean_text(item.get("name"))
    rels_raw = item.get("root_rels")
    if isinstance(rels_raw, list):
        # 跳出工作区的单个目录丢掉，其余照用
        candidates = [_clean_root_rel(value) for value in rels_raw if isinstance(value, str)]
    else:
        candidates = [_clean_root_rel(item.get("root_rel"))]
    rels = tuple(dict.fromkeys(rel for rel in candidates if rel is not None))
    if name is None or not rels:
        logger.warning(
            "[tag_transfer] skip invalid library name=%r root_rel=%r root_rels=%r",
            item.get("name"), item.get("root_rel"), rels_raw,
        )
        return None
    if len(rels) > MAX_LIBRARY_ROOTS:
        # 界面建的库最多这么多个范围目录，导出不会超过；超过的包是手工改过或损坏的
        logger.warning(
            "[tag_transfer] skip library with too many roots name=%r count=%d", name, len(rels),
        )
        return None
    position = item.get("position")
    facet_export_ids = item.get("facet_export_ids")
    return ExportedLibrary(
        name=name,
        root_rel=rels[0],
        root_rels=rels,
        card_style=_clean_card_style(item.get("card_style")),
        media_types=_clean_media_types(item.get("media_types")),
        icon=_clean_text(item.get("icon")),
        position=position if isinstance(position, int) and not isinstance(position, bool) else 0,
        facet_export_ids=tuple(
            str(export_id) for export_id in (facet_export_ids if isinstance(facet_export_ids, list) else [])
        ),
    )


def parse_thpack(data: bytes) -> ExportPayload:
    """解析 .thpack 二进制为结构化 payload

    接受版本 1–3 的包，旧版本缺少的字段取默认值。包内容来自外部：不认识的
    维度类型、卡片样式、文件类型以及越界的年份按缺失处理；范围目录会跳出
    工作区的媒体库整条丢弃。

    Args:
        data: .thpack 文件原始字节

    Returns:
        解析后的 ExportPayload

    Raises:
        ThpackFormatError: 文件格式或版本不合法，或记录缺少必需字段、字段类型不对时
    """
    if len(data) < 5:
        raise ThpackFormatError("文件长度不足，疑似损坏")
    if data[:4] != MAGIC_HEADER:
        raise ThpackFormatError("非法的 .thpack 文件（magic header 校验失败）")

    version = data[4]
    if version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ThpackFormatError(f"不支持的 schema 版本: {version}")

    try:
        json_bytes = gzip.decompress(data[5:])
    except OSError as exc:
        raise ThpackFormatError("gzip 解压失败，文件可能已损坏") from exc

    try:
        body = json.loads(json_bytes.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ThpackFormatError("JSON 解析失败") from exc

    if not isinstance(body, dict):
        raise ThpackFormatError("JSON 顶层结构必须为对象")

    tags_raw = body.get("tags", [])
    files_raw = body.get("files", [])
    libraries_raw = body.get("libraries")
    if libraries_raw is None:
        libraries_raw = []  # v3 之前的包没有媒体库
    if not isinstance(tags_raw, list) or not isinstance(files_raw, list):
        raise ThpackFormatError("tags/files 字段类型不正确")
    if not isinstance(libraries_raw, list):
        raise ThpackFormatError("libraries 字段类型不正确")

    try:
        tags = tuple(_parse_tag(item) for item in tags_raw)
        files = tuple(_parse_file(item) for item in files_raw)
        libraries = tuple(
            library for library in (_parse_library(item) for item in libraries_raw) if library is not None
        )
        # 主体里没写版本号时以文件头为准
        schema_version = int(body.get("schema_version", version))
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ThpackFormatError("标签包中的记录缺少字段或字段类型不正确") from exc

    return ExportPayload(
        schema_version=schema_version,
        exported_at=str(body.get("exported_at", "")),
        source_workspace=str(body.get("source_workspace", "")),
        tags=tags,
        files=files,
        libraries=libraries,
    )


# ====================================================================
# 文件匹配引擎
# ====================================================================


def _mtime_close(a: float | None, b: float | None) -> bool:
    """带容差的 mtime 比较

    None 视为不可比对（任何一方缺失都返回 False，避免误匹配）。
    """
    if a is None or b is None:
        return False
    return abs(a - b) <= MTIME_TOLERANCE_SECONDS


def match_files(
    repo: Repo,
    payload: ExportPayload,
    workspace: str,
) -> MatchResult:
    """按 (name, size, mtime ±2s) 在 workspace 下匹配导出文件

    Args:
        repo: 数据访问层
        payload: 解析后的导出 payload
        workspace: 目标 workspace（限定匹配范围）

    Returns:
        分类后的匹配结果（unique / multiple / unmatched）
    """
    workspace_posix = Path(workspace).as_posix()

    result = MatchResult()
    if not payload.files:
        return result

    # 收集所有要匹配的 (name, size) 组合，一次性按 name+size 拉候选
    name_size_pairs = {(ef.name, ef.size) for ef in payload.files}
    if not name_size_pairs:
        return result

    # SQLite 不支持原生 (name, size) 组合 IN 查询，按 name 拉一批再内存过滤
    names = {name for name, _ in name_size_pairs}
    stmt = (
        select(File.id, File.name, File.size, File.modified_at)
        .where(
            File.name.in_(names),
            path_prefix(File.path, workspace_posix),
        )
    )
    rows = repo.session.execute(stmt).all()

    # 按 (name, size) 分桶
    bucket: dict[tuple[str, int], list[tuple[int, float | None]]] = {}
    for file_id, name, size, mtime in rows:
        key = (str(name), int(size or 0))
        bucket.setdefault(key, []).append(
            (int(file_id), float(mtime) if mtime is not None else None)
        )

    for ef in payload.files:
        key = (ef.name, ef.size)
        candidates = bucket.get(key, [])
        # 按 mtime 容差进一步过滤
        matched_ids = [
            fid for fid, mt in candidates if _mtime_close(mt, ef.mtime)
        ]
        entry = FileMatchEntry(exported=ef, candidates=matched_ids)
        if not matched_ids:
            result.unmatched.append(entry)
        elif len(matched_ids) == 1:
            result.unique.append(entry)
        else:
            result.multiple.append(entry)

    return result


# ====================================================================
# 导入提交（写库）
# ====================================================================


# 标签冲突的处理策略
TAG_CONFLICT_SKIP = "skip"          # 复用现有标签
TAG_CONFLICT_MERGE = "merge"        # 复用现有标签（语义同 skip，区别仅在前端文案）
TAG_CONFLICT_RENAME = "rename"      # 重命名为「原名 (导入)」新建


@dataclass
class ImportPlan:
    """导入计划 - 由前端最终裁决后传入

    Attributes:
        workspace: 目标 workspace
        tag_strategy: 每个 export_id 对应的冲突策略（skip/merge/rename），
                     未列出的标签默认 skip。
        rename_map: 当策略为 rename 时，export_id -> 新名称
        file_decisions: 每条文件记录的最终决策。
            键: rel_path（导出时的 rel_path）
            值: 选中的本地 file_id 列表（空列表表示跳过该条）
    """

    workspace: str
    tag_strategy: dict[str, str] = field(default_factory=dict)
    rename_map: dict[str, str] = field(default_factory=dict)
    file_decisions: dict[str, list[int]] = field(default_factory=dict)


@dataclass
class ImportSummary:
    """导入完成后的统计

    Attributes:
        tags_created: 新建的标签数
        tags_reused: 复用的同级同名标签数
        files_linked: 建立了标签关联的本地文件数
        files_skipped: 跳过的文件记录数：没有选中本地文件的，以及选中了本地文件
            但没有可写入的标签的（引用的标签都不在包里，或只引用了维度本身）
        libraries_created: 新建的媒体库数（媒体库名称全局唯一，已有同名媒体库的不重复创建）
        meta_written: 补写了片名、年份或封面来源的本地文件数
        facet_links_dropped: 因指向浏览维度本身而没有写入的文件关联数。按（本地文件,
            本地维度）成对计，同一对只计一次；没有选中本地文件的记录不计。单位是
            关联，与按文件记录计的 files_skipped 相互独立：只引用维度的记录在
            files_skipped 里记 1 条，它的每一对关联同时记在这里
        single_value_skipped: 不可交叉维度里没有写入的关联数，单位是关联（本地文件 ×
            取值）：本地文件在该维度下已有别的取值的保留本地、不覆盖；同一条记录在同一个
            不可交叉维度下带着多个取值时只写入第一个，其余的每个本地文件各计 1 条
    """

    tags_created: int = 0
    tags_reused: int = 0
    files_linked: int = 0
    files_skipped: int = 0
    libraries_created: int = 0
    meta_written: int = 0
    facet_links_dropped: int = 0
    single_value_skipped: int = 0


def order_tags_parent_first(tags: Iterable[ExportedTag]) -> list[ExportedTag]:
    """把导出的标签排成父标签在前的顺序

    导入与预览都要先处理父标签，才能知道子标签落在哪个父标签下。
    父标签不在包里的标签视为顶级。

    Args:
        tags: 标签包里的标签记录

    Returns:
        父标签先于子标签的列表

    Raises:
        ThpackFormatError: 标签父子关系包含循环
    """
    tags = list(tags)
    by_id = {t.export_id: t for t in tags}
    ordered: list[ExportedTag] = []
    visited: set[str] = set()
    visiting: set[str] = set()

    def visit(eid: str) -> None:
        """拓扑遍历并拒绝循环层级。"""
        if eid in visiting:
            raise ThpackFormatError("标签父子关系包含循环")
        if eid in visited or eid not in by_id:
            return
        visiting.add(eid)
        node = by_id[eid]
        if node.parent_export_id:
            visit(node.parent_export_id)
        visiting.remove(eid)
        visited.add(eid)
        ordered.append(node)

    for t in tags:
        visit(t.export_id)
    return ordered


def import_scope(tag: ExportedTag, depths: Mapping[str, int], workspace_posix: str) -> str | None:
    """标签导入后所属的作用域。

    维度树里的标签与包里标成全局的标签建成全局标签，其余落在目标工作区。
    预览的冲突判定与提交共用这条规则，两边的数字才一致。

    Args:
        tag: 包里的标签记录。
        depths: facet_tree_depths 的结果。
        workspace_posix: POSIX 形式的目标工作区根。

    Returns:
        None 表示全局标签，否则为工作区根。
    """
    if tag.export_id in depths or tag.global_scope:
        return None
    return workspace_posix


def facet_tree_depths(tags: Iterable[ExportedTag]) -> dict[str, int]:
    """找出包里属于维度树的标签，以及它们在树里的深度。

    维度树是根标签带 facet_kind 的整棵树：根（维度本身）深度为 0，取值为 1，
    更深的标签依次加一。父标签不在包里的标签按顶级算。

    Args:
        tags: 标签包里的标签记录

    Returns:
        {export_id: 深度}，不在维度树里的标签没有键

    Raises:
        ThpackFormatError: 标签父子关系包含循环
    """
    tags = list(tags)
    present = {t.export_id for t in tags}
    depths: dict[str, int] = {}
    for et in order_tags_parent_first(tags):
        parent = et.parent_export_id if et.parent_export_id in present else None
        if parent is not None:
            if parent in depths:
                depths[et.export_id] = depths[parent] + 1
        elif _clean_facet_kind(et.facet_kind):
            depths[et.export_id] = 0
    return depths


def _fill_media_meta(repo: Repo, linked: Iterable[tuple[list[int], ExportedFile]]) -> int:
    """用标签包里的片名、年份与封面来源补全已关联文件的媒体信息。

    只填本地为空的字段，已有的片名、年份不覆盖。封面来源只对视频写入，且本地
    既没有手动封面、也没有设过封面来源时才写；封面图片本身不在包里，不涉及。

    Args:
        repo: 数据访问层
        linked: (本地文件 ID 列表, 导出的文件记录)，只含本次建立了关联的文件

    Returns:
        写入了片名、年份或封面来源的本地文件数（同一个文件只计一次）
    """
    pending: list[tuple[list[int], str | None, int | None, str | None]] = []
    for file_ids, ef in linked:
        title, year = _clean_text(ef.title), _clean_year(ef.year)
        cover_mode = _clean_cover_mode(ef.cover_mode)
        if title is not None or year is not None or cover_mode is not None:
            pending.append((file_ids, title, year, cover_mode))
    if not pending:
        return 0

    all_ids = {file_id for file_ids, _, _, _ in pending for file_id in file_ids}
    local = repo.get_media_meta_map(all_ids)
    file_types: dict[int, str] = {}
    if any(cover_mode is not None for _, _, _, cover_mode in pending):
        file_types = {
            int(file_id): str(file_type)
            for file_id, file_type in repo.session.execute(
                select(File.id, File.type).where(File.id.in_(all_ids))
            ).all()
        }
    written: set[int] = set()
    for file_ids, title, year, cover_mode in pending:
        for file_id in file_ids:
            meta = local.get(file_id)
            fields: dict[str, Any] = {}
            if title is not None and (meta is None or not meta.title):
                fields["title"] = title
            if year is not None and (meta is None or meta.year is None):
                fields["year"] = year
            if (
                cover_mode is not None
                and file_types.get(file_id) in COVER_MODE_FILE_TYPES
                and (meta is None or (not meta.cover_path and not meta.cover_mode))
            ):
                fields["cover_mode"] = cover_mode
            if not fields:
                continue
            updated = repo.set_media_meta(file_id, fields)
            if updated is not None:
                # 同一个本地文件可能被多条记录选中：后面的记录只能补仍为空的字段
                local[file_id] = updated
            written.add(file_id)
    return len(written)


def _library_root_path(workspace_posix: str, root_rel: str) -> str | None:
    """由工作区根与相对路径拼出媒体库的范围目录。

    Args:
        workspace_posix: POSIX 形式的目标工作区根
        root_rel: 范围目录相对工作区根的路径，空串表示工作区根

    Returns:
        POSIX 形式的范围目录；相对路径会跳出工作区时返回 None
    """
    rel = _clean_root_rel(root_rel)
    if rel is None:
        return None
    if not rel:
        return workspace_posix
    root_path = f"{workspace_posix.rstrip('/')}/{rel}"
    return root_path if is_within(root_path, workspace_posix) else None


def _create_libraries(
    repo: Repo,
    libraries: Iterable[ExportedLibrary],
    workspace_posix: str,
    export_to_tag: Mapping[str, Tag],
) -> int:
    """新建标签包里的媒体库。

    媒体库名称全局唯一：已有同名媒体库时跳过，不改动它的设置。新建的媒体库
    排在已有媒体库之后，范围是目标工作区里对应的那些目录。维度经 export_to_tag
    换成本地标签，换不到的、或在本地不是浏览维度（全局、顶级、facet_kind 非空）的丢弃。

    Args:
        repo: 数据访问层
        libraries: 标签包里的媒体库记录
        workspace_posix: POSIX 形式的目标工作区根
        export_to_tag: export_id → 本地标签（导入标签这一步建立）

    Returns:
        新建的媒体库数量
    """
    existing_names = {library.name for library in repo.list_media_libraries()}
    ordered = sorted(enumerate(libraries), key=lambda item: (item[1].position, item[0]))
    created = 0
    for _, exported in ordered:
        name = _clean_text(exported.name)
        if name is None or name in existing_names:
            continue
        rels = exported.root_rels or (exported.root_rel,)
        # 与接口一致：被别的范围目录包住的只留外层的，个数不超过上限
        roots = outermost_roots([
            root for root in (_library_root_path(workspace_posix, rel) for rel in rels) if root is not None
        ])
        if not roots or len(roots) > MAX_LIBRARY_ROOTS:
            logger.warning(
                "[tag_transfer] skip library name=%s root_rels=%s roots=%d",
                name, rels, len(roots),
            )
            continue

        facet_ids: list[int] = []
        for export_id in exported.facet_export_ids:
            tag = export_to_tag.get(export_id)
            # 与 Repo.validate_library_facets 的规则一致：全局、顶级、facet_kind 非空
            if not repo.is_facet(tag) or tag.workspace is not None:
                continue
            facet_ids.append(int(tag.id))

        repo.create_media_library(
            name,
            roots,
            _clean_card_style(exported.card_style),
            _clean_media_types(exported.media_types),
            _clean_text(exported.icon),
            list(dict.fromkeys(facet_ids)),
        )
        existing_names.add(name)
        created += 1
    return created


def commit_import(
    repo: Repo,
    payload: ExportPayload,
    plan: ImportPlan,
) -> ImportSummary:
    """按 plan 执行导入：创建/复用标签 → 建立文件标签关联 → 补媒体信息 → 建媒体库

    标签按拓扑序处理（父标签优先），保证 parent_id 已就绪。标签名只在同一
    父标签下唯一，所以复用现有标签时按「同一父标签下同名」匹配：导入的
    「导演 › 周星驰」不会并到已有的「演员 › 周星驰」上。

    只有顶级标签可以当浏览维度：新建的顶级标签写入包里的 facet_kind；复用的
    顶级标签本地没有 facet_kind 时，满足维度的约束（没有直接挂文件、下面最多一层）
    才补上，已有的不覆盖。维度树（根带 facet_kind）建成全局标签，维度下超过一层
    的标签并入它所属的取值；文件记录里直接引用维度本身的关联丢弃，个数记在统计的
    facet_links_dropped 里（没有选中本地文件的记录不算）。新建的维度、以及这次才补成
    维度的本地标签采用包里的 facet_multi，本地已是维度的保持本地设置。不可交叉维度
    里，本地文件已有别的取值的保留本地不覆盖，同一条记录带着多个取值时只写入第一个，
    没有写入的关联数记在 single_value_skipped 里。建立了关联的文件，本地
    片名、年份为空的字段用包里的值填充。没有同名媒体库时新建。

    所有写入由调用方在外层事务中提交（FastAPI 路由统一 commit/rollback）。

    Args:
        repo: 数据访问层
        payload: 解析后的标签包
        plan: 前端裁决后的导入计划

    Returns:
        导入统计

    Raises:
        ThpackFormatError: 标签父子关系包含循环（在任何写入之前抛出）
    """
    summary = ImportSummary()
    workspace_posix = Path(plan.workspace).as_posix()

    # 建立 export_id -> 实际 Tag 的映射
    depths = facet_tree_depths(payload.tags)
    export_to_tag: dict[str, Tag] = {}
    for et in order_tags_parent_first(payload.tags):
        parent_tag = export_to_tag.get(et.parent_export_id) if et.parent_export_id else None
        # 维度下只能有一层：更深的标签并入它所属的取值，文件关联随之记到取值上
        if parent_tag is not None and repo.is_facet_value(parent_tag):
            export_to_tag[et.export_id] = parent_tag
            continue

        strategy = plan.tag_strategy.get(et.export_id, TAG_CONFLICT_SKIP)
        target_name = et.name
        if strategy == TAG_CONFLICT_RENAME:
            target_name = plan.rename_map.get(et.export_id) or f"{et.name} (导入)"

        parent_db_id = int(parent_tag.id) if parent_tag is not None else None
        # 维度树里的标签与包里标成全局的标签是全局标签，其余落在目标工作区
        scope = import_scope(et, depths, workspace_posix)
        facet_kind = _clean_facet_kind(et.facet_kind) if parent_db_id is None else None

        # 同级已有这个名字就复用。改名策略也一样：改后的名字若已存在
        # （比如同一个包导入过两次），再建一个会破坏同级唯一
        existing = repo.get_sibling_tag(target_name, scope, parent_db_id)
        if existing is not None:
            # 本地还不是维度的顶级标签补上维度类型（满足维度的约束才补）；已有的类型以本地为准
            if facet_kind and not existing.facet_kind and existing.parent_id is None:
                try:
                    repo.check_facet_candidate(existing)
                    existing.facet_kind = facet_kind
                    existing.facet_multi = et.facet_multi
                except ValueError as exc:
                    logger.info("[tag_transfer] keep %s as a plain tag: %s", existing.name, exc)
            export_to_tag[et.export_id] = existing
            summary.tags_reused += 1
            continue

        from ..core.tag_manager import TagSpec
        spec = TagSpec(
            name=target_name,
            color=et.color,
            icon=et.icon,
            description=et.description,
        )
        new_tag = repo.create_tag(spec, workspace=scope, parent_id=parent_db_id)
        if facet_kind:
            new_tag.facet_kind = facet_kind
            new_tag.facet_multi = et.facet_multi
        repo.session.flush()  # 拿到 new_tag.id 供后续子标签引用
        export_to_tag[et.export_id] = new_tag
        summary.tags_created += 1

    # 建立文件 ↔ 标签关联。维度本身不能挂文件，指向维度的关联丢弃并计数
    repo.session.flush()
    facet_db_ids = set(repo.facet_ids_among(int(tag.id) for tag in export_to_tag.values()))
    # 被丢弃的关联按（本地文件, 维度）记：同一个本地文件可能被多条记录选中，同一对只计一次
    dropped_links: set[tuple[int, int]] = set()
    linked: list[tuple[list[int], ExportedFile]] = []
    # 标签 ID → 它所属的不可交叉维度与取值（不属于不可交叉维度的为 None），逐个查询后缓存
    single_cache: dict[int, tuple[int, int] | None] = {}

    def single_place(tag_id: int) -> tuple[int, int] | None:
        """标签所属的不可交叉维度与取值。

        Args:
            tag_id: 本地标签 ID

        Returns:
            (维度 ID, 取值 ID)；不在不可交叉维度下时为 None
        """
        if tag_id not in single_cache:
            place = repo.facet_place(tag_id)
            single_cache[tag_id] = (
                (int(place[0].id), int(place[1].id))
                if place is not None and repo.is_single_value_facet(place[0])
                else None
            )
        return single_cache[tag_id]

    for ef in payload.files:
        file_ids = plan.file_decisions.get(ef.rel_path, [])
        if not file_ids:
            summary.files_skipped += 1
            continue

        mapped_ids = list(dict.fromkeys(
            int(export_to_tag[eid].id) for eid in ef.tag_export_ids if eid in export_to_tag
        ))
        tag_db_ids = [tag_id for tag_id in mapped_ids if tag_id not in facet_db_ids]
        dropped_links.update(
            (int(file_id), tag_id)
            for file_id in file_ids
            for tag_id in mapped_ids
            if tag_id in facet_db_ids
        )
        if not tag_db_ids:
            summary.files_skipped += 1
            continue

        # 不可交叉维度不能整条交给 attach_tags_to_files（一次给两个取值会报错，且会覆盖
        # 本地已有的取值）：先拆出来，每个维度只取这条记录里的第一个取值
        plain: list[int] = []
        single: dict[int, tuple[int, int]] = {}
        for tag_id in tag_db_ids:
            place = single_place(tag_id)
            if place is None:
                plain.append(tag_id)
                continue
            facet_id, value_id = place
            if single.setdefault(facet_id, (value_id, tag_id))[0] != value_id:
                summary.single_value_skipped += len(file_ids)
        if plain:
            repo.attach_tags_to_files(file_ids, plain)
        for facet_id, (value_id, tag_id) in single.items():
            # 本地已有别的取值的保留本地
            taken = repo.files_with_other_value(file_ids, facet_id, value_id)
            summary.single_value_skipped += len(taken)
            free = [file_id for file_id in file_ids if int(file_id) not in taken]
            if free:
                repo.attach_tags_to_files(free, [tag_id])
        summary.files_linked += len(file_ids)
        linked.append((list(file_ids), ef))

    summary.facet_links_dropped = len(dropped_links)
    if dropped_links:
        logger.info("[tag_transfer] dropped %d links pointing at facets", len(dropped_links))
    summary.meta_written = _fill_media_meta(repo, linked)
    summary.libraries_created = _create_libraries(repo, payload.libraries, workspace_posix, export_to_tag)
    return summary
