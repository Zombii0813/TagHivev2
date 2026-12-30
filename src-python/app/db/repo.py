from __future__ import annotations

from ..utils.paths import is_within, normalized_path, outermost_roots, path_prefix

import threading
import time
from array import array
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Callable, Iterable, Mapping, Optional, TypeVar
from pathlib import Path

from sqlalchemy import Integer, Text, case, delete, exists, false, func, literal, or_, select, text, type_coerce, update, insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session, aliased, selectinload
from sqlalchemy.sql import operators
from sqlalchemy.sql.expression import UnaryExpression

from ..core.indexer import FileMeta
from ..core.search import SearchQuery, SearchResult
from ..core.tag_manager import TagSpec
from ..core.cache import SearchCache
from ..core.query_cache import data_generation, get_query_cache, QueryCache
from ..core.cursor_pagination import (
    CursorPage,
    paginate_with_cursor,
    paginate_with_offset,
    OffsetPage,
)
from ..utils.file_types import IMAGE_EXTENSIONS
from .models import (
    DeletedTag, File, FileTag, FileSearch, Tag, FolderCover, MediaLibrary, MediaLibraryFacet, MediaLibraryRoot, MediaMeta,
    MediaStill, WorkspacePackLost, new_uid,
)
from .session import NATURAL_COLLATION, has_pending_writes
from .sorting import file_order, MEDIA_SORTS, SORT_COLUMNS

T = TypeVar("T")

# 批量操作默认批次大小
DEFAULT_BATCH_SIZE = 500

# 游标分页阈值 - 超过此数量使用游标分页
CURSOR_PAGINATION_THRESHOLD = 10000

# 能生成缩略图、可以拿来当封面的文件类型
COVER_FILE_TYPES = ("image", "video")

# 单片目录里约定俗成的封面图片主文件名，按优先级排列
DIRECTORY_COVER_STEMS = ("poster", "cover", "folder")

# 封面来源：固定使用文件自身缩略图（视频截图），不再自动查找同名图片或目录封面图
COVER_MODE_THUMBNAIL = "thumbnail"
# media_meta.cover_mode 允许的非空取值
COVER_MODES = (COVER_MODE_THUMBNAIL,)
# 可以使用 cover_mode 的文件类型（只有视频有值得固定的自身截图）
COVER_MODE_FILE_TYPES = ("video",)

# 分面计数的统计方向：范围内的文件不超过这个数时，从这些文件出发取它们的标签
# （开销随范围大小增长，按标签分组要排序）；超过时按 tag_id 顺序扫
# idx_file_tags_tag_file，逐条检查文件是否在范围内（开销随所求维度的关联行数增长，
# 按标签分组不必排序）。10 万文件、60 万条关联的合成库上，求全部维度时两种做法
# 在 3 万到 4 万个文件之间持平，只求一个大维度时在 2.5 万个左右持平。
FACET_SCAN_BY_FILE_MAX = 30000

# 校验一组标签条件时，组里的标签不超过这个数就按 (file_id, tag_id) 主键逐个探测；
# 更多时改为取出文件的全部关联逐条比对，免得每个文件探测成百上千次
TAG_PROBE_MAX = 8

# 计数类缓存（搜索总数、分面计数、未整理数、封面拼图、当页文件 ID）的键前缀。
# 键里带数据版本号（core.query_cache.data_generation），写入之后旧条目不再命中；
# 存活时间只决定不再命中的条目多久腾出位置
COUNT_CACHE_PREFIX = "count:"
COUNT_CACHE_TTL = 600

# 每页条数不超过它的分页结果才缓存当页文件 ID；更大的请求（如刷新时一次取回已加载的
# 全部条数）直接查询，免得缓存里堆着大段 ID
PAGE_CACHE_MAX_LIMIT = 1000

# 检查历史违规数据时每类带回的示例个数
FACET_ISSUE_SAMPLES = 5

# 计数缓存里现存条目所属的数据版本号；存入更新版本号的条目时先清掉旧条目
_count_cache_generation = -1
_count_cache_lock = threading.Lock()


def _count_key(query: SearchQuery) -> str:
    """计数类缓存的条件键。

    排序方式不影响计数，先去掉；repr 覆盖 SearchQuery 的全部字段，
    以后新增的查询条件也会自动进入键。

    Args:
        query: 搜索条件

    Returns:
        条件键字符串
    """
    return repr(replace(query, sort_by=None, sort_desc=False))


def _count_cache_key(generation: int, kind: str, key: str) -> str:
    """拼出计数缓存的完整键。

    Args:
        generation: 执行查询之前读到的数据版本号
        kind: 缓存类别，如 search、facet
        key: 条件键

    Returns:
        完整的缓存键
    """
    return f"{COUNT_CACHE_PREFIX}{generation}:{kind}:{key}"


def _store_count(cache_key: str, generation: int, value: Any) -> None:
    """把计数类结果存进全局查询缓存。

    遇到更新的数据版本号时先清掉全部旧的计数条目，缓存里只留最新版本号的结果，
    写入频繁时也不会堆积再也取不到的条目；比现存条目还旧的结果直接丢弃。

    Args:
        cache_key: _count_cache_key 拼出的键
        generation: 执行查询之前读到的数据版本号（与键里的一致）
        value: 要缓存的结果，不能是 None
    """
    global _count_cache_generation
    cache = get_query_cache()
    with _count_cache_lock:
        if generation < _count_cache_generation:
            return
        if generation > _count_cache_generation:
            cache.invalidate_pattern(COUNT_CACHE_PREFIX)
            _count_cache_generation = generation
        cache.set(cache_key, value, COUNT_CACHE_TTL)


def _pack_counts(counts: Mapping[int, int]) -> tuple[array, array]:
    """把 {取值 ID: 文件数} 压成两个整数数组再缓存。

    一个大维度有上千个取值，用字典缓存时整数对象占的内存是数组的好几倍。

    Args:
        counts: 一个维度的取值计数

    Returns:
        (取值 ID 数组, 文件数数组)，下标一一对应
    """
    return array("q", counts.keys()), array("q", counts.values())


def _unpack_counts(packed: tuple[array, array]) -> dict[int, int]:
    """把 _pack_counts 的结果还原成新的字典，调用方改动它不影响缓存。

    Args:
        packed: _pack_counts 的返回值

    Returns:
        {取值 ID: 文件数}
    """
    value_ids, counts = packed
    return dict(zip(value_ids, counts))


def _no_index(column):
    """给列套上 SQLite 的一元加号，这一列上的条件就不能拿索引驱动查询。

    应用不执行 ANALYZE，SQLite 没有统计信息，遇到「列 IN (很长的列表)」常常
    选择对列表里每个值各探测一次索引。一个文件只有几条关联，先按文件取出关联
    再逐条比对列表要快得多。一元加号不改变取值，只影响查询计划。

    Args:
        column: 列表达式

    Returns:
        渲染为「+ 列」的表达式
    """
    return UnaryExpression(column, operator=operators.custom_op("+"), type_=column.type)


def split_media_types(value: str | None) -> tuple[str, ...]:
    """把媒体库的 media_types 列（逗号分隔）拆成元组。

    Args:
        value: 数据库里保存的逗号分隔字符串

    Returns:
        去掉空白与空项后的类型元组
    """
    return tuple(part.strip() for part in (value or "").split(",") if part.strip())


def _ascii_lower(value: str) -> str:
    """只把 ASCII 字母转成小写，与 SQLite 内置 lower() 的行为一致。

    Args:
        value: 任意字符串

    Returns:
        ASCII 字母小写化后的字符串，其他字符原样保留
    """
    # 纯 ASCII 字符串的 lower() 只改 A–Z，结果相同且快得多
    return value.lower() if value.isascii() else value.translate(_ASCII_LOWER_TABLE)


# A–Z 到 a–z 的映射表，供 _ascii_lower 用 str.translate 一次转换整串
_ASCII_LOWER_TABLE = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _content_changed_clause(stmt):
    """构造「文件内容已变化」的 SQL 条件（供 UPSERT 冲突分支判断是否清除探测缓存）。

    以待写入值与库中现值的大小/修改时间差异作为判据；两者一致时视为同一文件，
    保留惰性探测得到的分辨率与比特率。

    Args:
        stmt: sqlite_insert 语句对象，用于取 excluded 伪表列。

    Returns:
        SQLAlchemy 布尔表达式。
    """
    return (stmt.excluded.size != File.size) | (
        stmt.excluded.modified_at != File.modified_at
    )


def natural_order_column(sort_column):
    """对文本列套用自然排序 collation，其余列原样返回

    仅 name 等字符串列需要自然排序（1,2,...,10 而非 1,10,2）；
    size/modified_at/duration 为数值列，按原生数值比较即可。
    """
    if sort_column is File.name or sort_column is File.type:
        return sort_column.collate(NATURAL_COLLATION)
    return sort_column


@dataclass(frozen=True)
class FacetIssueSample:
    """不合浏览维度规则的历史数据的一条示例。

    Attributes:
        name: 展示名。维度写维度名，取值下面的子标签写「维度 › 取值 › 子标签」
        count: 它直接挂着的文件关联数
    """

    name: str
    count: int


@dataclass(frozen=True)
class FacetIssues:
    """不合浏览维度规则的历史数据的检查结果。

    Attributes:
        facet_links: 直接挂在维度上的文件关联数
        deep_tags: 取值下面的子标签数（含更深的）
        deep_links: 这些子标签上的文件关联数
        facet_link_samples: 挂着文件的维度示例，按关联数降序
        deep_tag_samples: 取值下面的子标签示例，按标签 ID 升序
    """

    facet_links: int
    deep_tags: int
    deep_links: int
    facet_link_samples: tuple[FacetIssueSample, ...]
    deep_tag_samples: tuple[FacetIssueSample, ...]


@dataclass(frozen=True)
class FacetTidyResult:
    """整理不合浏览维度规则的历史数据的结果。

    Attributes:
        facet_links_removed: 移除的、直接挂在维度上的文件关联数
        deep_tags_merged: 并入所属取值的子标签数
        deep_links_moved: 这些子标签上原有的文件关联数
        merged: 每项是（被并入的标签 ID, 取值 ID），按被并入的标签 ID 升序
    """

    facet_links_removed: int
    deep_tags_merged: int
    deep_links_moved: int
    merged: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class LibraryDeletionPlan:
    """删除媒体库的计划：删除之前只读算出的、要删的标签与要解除的文件关联。

    删除（Repo.delete_media_library）与删除前的预览共用同一份计划，两边结果一致。

    Attributes:
        library_id: 媒体库 ID
        facet_ids: 只有这个库在用的维度（独占维度），按它们在库里的维度顺序
        facet_value_counts: 与 facet_ids 一一对应，各独占维度随之删除的后代标签数
        kept_facet_ids: 与别的媒体库共用、保留下来的维度，按它们在库里的维度顺序
        cleared_value_ids: 共用维度下因本次删除失去全部文件关联、随库删除的取值，
            按维度顺序、同一维度内按 ID 升序
        tag_ids: 将删除的全部标签 ID：先是 facet_ids，然后是这些维度的全部后代
            （按维度顺序、同一维度内按 ID 升序），最后是 cleared_value_ids 各自的子树
            （取值在前、它的后代按 ID 升序）
        unlinks: 共用维度子树上将解除的文件关联，每项是（标签 ID, 文件 ID 元组），
            按标签 ID 升序、文件 ID 升序
        unlinked_files: 失去至少一条关联的文件数（同一文件只计一次，独占维度与共用维度合计）
    """

    library_id: int
    facet_ids: tuple[int, ...]
    facet_value_counts: tuple[int, ...]
    kept_facet_ids: tuple[int, ...]
    cleared_value_ids: tuple[int, ...]
    tag_ids: tuple[int, ...]
    unlinks: tuple[tuple[int, tuple[int, ...]], ...]
    unlinked_files: int

    @property
    def deleted_values(self) -> int:
        """将删除的非维度标签数：独占维度的后代加上被清空的共用维度取值子树。

        Returns:
            标签个数
        """
        return len(self.tag_ids) - len(self.facet_ids)


@dataclass(frozen=True)
class LibraryDeletion:
    """删除媒体库的结果。

    Attributes:
        facet_ids: 随库一并删除的维度 ID（只有这个库在用的），按它们在库里的维度顺序
        tag_ids: 实际删除的全部标签 ID：先是 facet_ids，后面是这些维度的全部后代
            （取值及历史数据里取值下面的子标签），按维度顺序、同一维度内按 ID 升序；
            最后是共用维度下被清空的取值子树（见 LibraryDeletionPlan.tag_ids）。
            什么标签都没删时为空
        unlinked_files: 失去至少一条维度相关关联的文件数（同一文件只计一次，
            独占维度与共用维度合计）
    """

    facet_ids: tuple[int, ...]
    tag_ids: tuple[int, ...]
    unlinked_files: int = 0


@dataclass(frozen=True)
class AttachResult:
    """给文件加标签的结果：不可交叉维度里被替换掉的关联。

    Attributes:
        removed_tag_ids: 被移除关联的标签 ID（去重、升序）
        replaced_files: 至少被移除一条关联的文件数
    """

    removed_tag_ids: tuple[int, ...] = ()
    replaced_files: int = 0


@dataclass(frozen=True)
class FacetAssignResult:
    """按名称给文件加维度取值的结果。

    Attributes:
        tags: 本次用到的取值标签，顺序与去重后的名称一致
        removed_tag_ids: 不可交叉维度里被替换掉的标签 ID（去重、升序）
        replaced_files: 原有取值被替换掉的文件数
    """

    tags: list
    removed_tag_ids: tuple[int, ...] = ()
    replaced_files: int = 0


@dataclass
class Repo:
    """数据访问层 - 提供数据库操作的统一接口

    包含文件、标签的增删改查，以及批量操作和全文搜索功能。
    """

    session: Session

    def __post_init__(self):
        """初始化后设置搜索缓存"""
        self._search_cache = SearchCache()

    def clear_search_cache(self):
        """清除搜索缓存"""
        self._search_cache.clear()

    # ========== 文件操作 ==========

    def upsert_file(self, meta: FileMeta, existing_id: int | None = None) -> File:
        """插入或更新单个文件 - 使用 SQLite UPSERT 避免并发冲突"""
        # 统一使用 POSIX 路径格式
        path_str = meta.path.as_posix()
        idx = path_str.rfind("/")
        parent_dir = path_str[:idx] if idx >= 0 else ""

        # 首先尝试通过 existing_id 查找
        if existing_id is not None:
            existing = self.session.execute(
                select(File).where(File.id == existing_id)
            ).scalar_one_or_none()
            if existing is not None:
                # 更新现有记录（包括 path 自身：rename 等场景下文件路径会变化）
                existing.path = path_str  # type: ignore[assignment]
                existing.parent_dir = parent_dir  # type: ignore[assignment]
                existing.name = meta.name  # type: ignore[assignment]
                existing.ext = meta.ext  # type: ignore[assignment]
                # 文件内容变化（大小或修改时间不同）时清除媒体探测缓存，让详情栏重新探测；
                # 未变化则保留已探测的时长/分辨率/比特率——扫描本身不做探测，
                # meta.duration 恒为 None，直接覆盖会把已探测结果清空。
                content_changed = (
                    existing.size != meta.size or existing.modified_at != meta.modified_at
                )
                existing.size = meta.size  # type: ignore[assignment]
                existing.type = meta.type  # type: ignore[assignment]
                existing.hash = meta.sha256  # type: ignore[assignment]
                existing.modified_at = meta.modified_at  # type: ignore[assignment]
                if meta.duration is not None:
                    existing.duration = meta.duration  # type: ignore[assignment]
                if content_changed:
                    existing.duration = meta.duration  # type: ignore[assignment]
                    existing.width = None  # type: ignore[assignment]
                    existing.height = None  # type: ignore[assignment]
                    existing.bitrate = None  # type: ignore[assignment]
                    existing.media_probed = 0  # type: ignore[assignment]
                existing.updated_at = datetime.utcnow()  # type: ignore[assignment]
                self.clear_search_cache()
                return existing

        # 使用 SQLite 的 INSERT ... ON CONFLICT 进行原子性 UPSERT
        stmt = sqlite_insert(File).values(
            path=path_str,
            parent_dir=parent_dir,
            name=meta.name,
            ext=meta.ext,
            size=meta.size,
            type=meta.type,
            hash=meta.sha256,
            modified_at=meta.modified_at,
            duration=meta.duration,
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )

        # 当 path 冲突时更新所有字段
        update_dict = {
            'parent_dir': parent_dir,
            'name': meta.name,
            'ext': meta.ext,
            'size': meta.size,
            'type': meta.type,
            'hash': meta.sha256,
            'modified_at': meta.modified_at,
            # 扫描不做媒体探测（meta.duration 恒为 None），用 COALESCE 保留已探测的时长
            'duration': func.coalesce(stmt.excluded.duration, File.duration),
            'updated_at': datetime.utcnow(),
        }

        stmt = stmt.on_conflict_do_update(
            index_elements=['path'],
            set_=update_dict
        )

        self.session.execute(stmt)
        self.clear_search_cache()

        # 返回更新后的记录
        return self.session.execute(
            select(File).where(File.path == path_str)
        ).scalar_one()

    def bulk_upsert_files_fast(self, metas: list, existing_ids: dict[str, int]) -> int:
        """
        超高速批量插入或更新文件

        针对大文件量优化，使用原生 SQL 批量操作

        Args:
            metas: FileMeta 列表
            existing_ids: 路径到 ID 的映射字典

        Returns:
            处理的文件数量
        """
        if not metas:
            return 0

        # 分离插入和更新
        to_insert = []
        to_update = []

        for meta in metas:
            path_str = meta.path.as_posix()
            if path_str in existing_ids:
                to_update.append(meta)
            else:
                to_insert.append(meta)

        # 分批读取签名，未变化的文件不发 UPDATE，也不触发 FTS 写入。
        unchanged = set()
        for start in range(0, len(to_update), 500):
            batch = to_update[start:start + 500]
            existing = {row.path: row for row in self.session.execute(
                select(File.path, File.name, File.ext, File.size, File.type, File.modified_at, File.parent_dir, File.hash)
                .where(File.path.in_([m.path.as_posix() for m in batch])))}
            for meta in batch:
                row = existing.get(meta.path.as_posix())
                if row and (row.name, row.ext, row.size, row.type, row.modified_at, row.parent_dir) == (meta.name, meta.ext, meta.size, meta.type, meta.modified_at, meta.path.parent.as_posix()) and (meta.sha256 is None or meta.sha256 == row.hash):
                    unchanged.add(meta.path.as_posix())
        to_update = [m for m in to_update if m.path.as_posix() not in unchanged]
        now = datetime.utcnow()

        # 批量插入 - 使用 INSERT ... ON CONFLICT DO UPDATE
        if to_insert:
            insert_values = []
            for meta in to_insert:
                p = meta.path.as_posix()
                idx = p.rfind("/")
                insert_values.append({
                    'path': p,
                    'parent_dir': p[:idx] if idx >= 0 else "",
                    'name': meta.name,
                    'ext': meta.ext,
                    'size': meta.size,
                    'type': meta.type,
                    'hash': meta.sha256,
                    'modified_at': meta.modified_at,
                    'duration': meta.duration,
                    'created_at': now,
                    'updated_at': now,
                })

            stmt = sqlite_insert(File).values(insert_values)
            stmt = stmt.on_conflict_do_update(
                index_elements=['path'],
                set_={
                    'parent_dir': stmt.excluded.parent_dir,
                    'name': stmt.excluded.name,
                    'ext': stmt.excluded.ext,
                    'size': stmt.excluded.size,
                    'type': stmt.excluded.type,
                    'hash': stmt.excluded.hash,
                    'modified_at': stmt.excluded.modified_at,
                    # 保留已探测的时长（扫描侧恒为 None）
                    'duration': func.coalesce(stmt.excluded.duration, File.duration),
                    # 文件大小/修改时间变化 → 清除探测缓存以便详情栏重探
                    'width': case(
                        (_content_changed_clause(stmt), None), else_=File.width
                    ),
                    'height': case(
                        (_content_changed_clause(stmt), None), else_=File.height
                    ),
                    'bitrate': case(
                        (_content_changed_clause(stmt), None), else_=File.bitrate
                    ),
                    'media_probed': case(
                        (_content_changed_clause(stmt), 0), else_=File.media_probed
                    ),
                    'updated_at': now,
                }
            )
            self.session.execute(stmt)

        # 批量更新
        if to_update:
            for meta in to_update:
                path_str = meta.path.as_posix()
                idx = path_str.rfind("/")
                parent_dir = path_str[:idx] if idx >= 0 else ""
                # 内容是否变化：以库中现值与待写入值比较，决定是否清除媒体探测缓存
                changed = File.size.is_distinct_from(meta.size) | File.modified_at.is_distinct_from(meta.modified_at)
                self.session.execute(
                    update(File).where(File.path == path_str).values(
                        parent_dir=parent_dir,
                        name=meta.name,
                        ext=meta.ext,
                        size=meta.size,
                        type=meta.type,
                        hash=func.coalesce(meta.sha256, File.hash),
                        modified_at=meta.modified_at,
                        # 扫描不探测（meta.duration 恒为 None）：内容未变则保留已探测时长
                        duration=case(
                            (changed, meta.duration),
                            else_=func.coalesce(meta.duration, File.duration),
                        ),
                        width=case((changed, None), else_=File.width),
                        height=case((changed, None), else_=File.height),
                        bitrate=case((changed, None), else_=File.bitrate),
                        media_probed=case((changed, 0), else_=File.media_probed),
                        updated_at=now,
                    )
                )

        self.clear_search_cache()
        return len(metas)

    def bulk_upsert_files(
        self, metas: Iterable[FileMeta], batch_size: int = DEFAULT_BATCH_SIZE
    ) -> list[File]:
        """批量插入或更新文件"""
        results: list[File] = []
        batch: list[FileMeta] = []

        for meta in metas:
            batch.append(meta)
            if len(batch) >= batch_size:
                results.extend(self._process_batch(batch))
                batch.clear()
                self.session.commit()

        if batch:
            results.extend(self._process_batch(batch))
            self.session.commit()

        # 清除缓存
        self.clear_search_cache()
        return results

    def _process_batch(self, batch: list[FileMeta]) -> list[File]:
        """处理一批文件元数据"""
        results: list[File] = []
        # 统一使用 POSIX 路径格式
        paths = [m.path.as_posix() for m in batch]

        existing_files = {
            f.path: f
            for f in self.session.execute(
                select(File).where(File.path.in_(paths))
            ).scalars()
        }

        for meta in batch:
            path_str = meta.path.as_posix()
            idx = path_str.rfind("/")
            parent_dir = path_str[:idx] if idx >= 0 else ""
            if path_str in existing_files:
                file_row = existing_files[path_str]
                file_row.parent_dir = parent_dir  # type: ignore[assignment]
                file_row.name = meta.name  # type: ignore[assignment]
                file_row.ext = meta.ext  # type: ignore[assignment]
                file_row.size = meta.size  # type: ignore[assignment]
                file_row.type = meta.type  # type: ignore[assignment]
                file_row.hash = meta.sha256  # type: ignore[assignment]
                file_row.modified_at = meta.modified_at  # type: ignore[assignment]
                file_row.updated_at = datetime.utcnow()  # type: ignore[assignment]
            else:
                file_row = File(
                    path=path_str,
                    parent_dir=parent_dir,
                    name=meta.name,
                    ext=meta.ext,
                    size=meta.size,
                    type=meta.type,
                    hash=meta.sha256,
                    modified_at=meta.modified_at,
                )
                self.session.add(file_row)
            results.append(file_row)

        return results

    def list_file_paths(self) -> list[tuple[int, str]]:
        """获取所有文件 ID 和路径列表"""
        stmt = select(File.id, File.path)
        return [
            (int(file_id), str(path))
            for file_id, path in self.session.execute(stmt).all()
            if file_id is not None
        ]

    def get_file_by_path(self, path: str) -> File | None:
        """通过路径获取文件"""
        # 统一使用 POSIX 路径格式
        posix_path = Path(path).as_posix()
        return self.session.execute(select(File).where(File.path == posix_path)).scalar_one_or_none()

    def get_file_by_id(self, file_id: int) -> File | None:
        """通过 ID 获取文件"""
        return self.session.execute(select(File).where(File.id == file_id)).scalar_one_or_none()

    def update_media_info(
        self,
        file_id: int,
        duration: float | None,
        width: int | None,
        height: int | None,
        bitrate: int | None,
    ) -> None:
        """回写惰性探测得到的媒体元数据，并标记为已探测。

        标记 media_probed=1 是为了让探测失败（各字段均为 None）的文件也不再重复解封装，
        避免每次打开详情栏都对损坏/不受支持的文件重试。

        Args:
            file_id: 文件 ID。
            duration: 时长（秒），未探测到传 None。
            width: 视频宽度（像素），未探测到传 None。
            height: 视频高度（像素），未探测到传 None。
            bitrate: 整体比特率（bps），未探测到传 None。
        """
        self.session.execute(
            update(File)
            .where(File.id == file_id)
            .values(
                duration=duration,
                width=width,
                height=height,
                bitrate=bitrate,
                media_probed=1,
                updated_at=datetime.utcnow(),
            )
        )
        self.clear_search_cache()

    def list_files(self, limit: int | None = None) -> list[File]:
        """获取文件列表"""
        query = select(File)
        if limit is not None:
            query = query.limit(limit)
        return list(self.session.execute(query).scalars())

    def delete_files(self, file_ids: Iterable[int], by_user: bool = False) -> None:
        """批量删除文件，标签关联、媒体信息随外键级联删除。

        不要先删关联：files 表的触发器要在删除那一刻读到它们，文件回来时才还得回去。

        Args:
            file_ids: 文件 ID
            by_user: 用户在应用里删除的。这样的文件不是挪了位置，它的标签只在原路径上还原，
                不会加到别处另一份相同的文件上
        """
        file_ids = list(file_ids)
        if not file_ids:
            return
        paths = self.session.execute(select(File.path).where(File.id.in_(file_ids))).scalars().all() if by_user else []
        self.session.execute(delete(File).where(File.id.in_(file_ids)))
        lost_path = func.lower(func.rtrim(WorkspacePackLost.workspace, "/", type_=Text) + "/" + WorkspacePackLost.rel_path)
        for start in range(0, len(paths), 500):
            self.session.execute(
                update(WorkspacePackLost)
                .where(lost_path.in_([func.lower(path) for path in paths[start:start + 500]]))
                .values(by_user=True).execution_options(synchronize_session=False)
            )
        # 清除缓存
        self.clear_search_cache()

    # ========== 标签操作 ==========

    def list_tags(self, root: str | None = None) -> list[Tag]:
        """获取所有标签列表

        Args:
            root: 可选的工作目录路径，用于过滤标签的工作空间
                 如果提供，只返回该工作空间的标签（包括未关联文件的）
        """
        if root:
            # 如果提供了工作目录，获取该工作空间的所有标签
            root_posix = Path(root).as_posix()

            # 获取该工作空间的标签（包括 workspace 匹配或为空的）
            stmt = select(Tag).where(
                (Tag.workspace == root_posix) | (Tag.workspace.is_(None))
            ).order_by(Tag.id.asc())
            tags = list(self.session.execute(stmt).scalars())

            # 计算每个标签在该工作目录下的文件数量
            if tags:
                tag_ids = [tag.id for tag in tags]

                # 获取该工作目录下的文件关联计数
                count_stmt = (
                    select(FileTag.tag_id, func.count(FileTag.file_id).label('file_count'))
                    .join(File, File.id == FileTag.file_id)
                    .where(
                        FileTag.tag_id.in_(tag_ids),
                        path_prefix(File.path, root_posix)
                    )
                    .group_by(FileTag.tag_id)
                )
                count_results = {row.tag_id: row.file_count for row in self.session.execute(count_stmt)}

                # 将文件数量设置到标签对象上
                for tag in tags:
                    tag._file_count = count_results.get(tag.id, 0)

            return tags
        else:
            # 获取所有标签
            stmt = select(Tag).order_by(Tag.id.asc())
            tags = list(self.session.execute(stmt).scalars())

            # 批量获取每个标签的文件数量
            if tags:
                tag_ids = [tag.id for tag in tags]
                count_stmt = (
                    select(FileTag.tag_id, func.count(FileTag.file_id).label('file_count'))
                    .where(FileTag.tag_id.in_(tag_ids))
                    .group_by(FileTag.tag_id)
                )
                count_results = {row.tag_id: row.file_count for row in self.session.execute(count_stmt)}

                # 将文件数量设置到标签对象上（用于序列化）
                for tag in tags:
                    tag._file_count = count_results.get(tag.id, 0)

            return tags

    def get_tag_file_count(self, tag_id: int) -> int:
        """获取标签关联的文件数量"""
        stmt = select(func.count(FileTag.file_id)).where(FileTag.tag_id == tag_id)
        return self.session.execute(stmt).scalar() or 0

    def get_tag_by_name(self, name: str) -> Tag | None:
        """通过名称获取标签（全局搜索）

        同名标签可以在不同工作区、不同父标签下并存，因此这里只取一个：
        优先顶级标签，其次 id 最小者。需要精确定位时请用 get_sibling_tag。

        Args:
            name: 标签名称

        Returns:
            标签对象或 None
        """
        stmt = (
            select(Tag)
            .where(Tag.name == name)
            .order_by(Tag.parent_id.is_(None).desc(), Tag.id.asc())
            .limit(1)
        )
        return self.session.execute(stmt).scalars().first()

    def get_tag_by_name_and_workspace(self, name: str, workspace: str | None = None) -> Tag | None:
        """通过名称和工作目录获取标签

        仅供不关心层级的调用方使用。标签名只在同一父标签下唯一，同一工作区内
        可能有多个同名标签（例如「导演 › 周星驰」与「演员 › 周星驰」）；
        同名时优先返回顶级标签，其次 id 最小者。按层级查重请用 get_sibling_tag。

        Args:
            name: 标签名称
            workspace: 工作目录路径，None 表示全局标签

        Returns:
            标签对象或 None
        """
        stmt = select(Tag).where(Tag.name == name)
        if workspace:
            stmt = stmt.where(Tag.workspace == Path(workspace).as_posix())
        else:
            stmt = stmt.where(Tag.workspace.is_(None))
        stmt = stmt.order_by(Tag.parent_id.is_(None).desc(), Tag.id.asc()).limit(1)
        return self.session.execute(stmt).scalars().first()

    def get_sibling_tag(self, name: str, workspace: str | None, parent_id: int | None) -> Tag | None:
        """在同一父标签下按名称查找标签

        标签名的唯一范围是 (workspace, parent_id, name)。新建、改名、移动时都用它查重。

        Args:
            name: 标签名称
            workspace: 工作目录路径，None 或空串表示全局标签
            parent_id: 父标签 ID，None 表示顶级标签

        Returns:
            同级的同名标签；不存在时返回 None。历史数据中若有重复，返回 id 最小者
        """
        stmt = select(Tag).where(Tag.name == name)
        if workspace:
            stmt = stmt.where(Tag.workspace == Path(workspace).as_posix())
        else:
            stmt = stmt.where(Tag.workspace.is_(None))
        if parent_id is None:
            stmt = stmt.where(Tag.parent_id.is_(None))
        else:
            stmt = stmt.where(Tag.parent_id == parent_id)
        return self.session.execute(stmt.order_by(Tag.id.asc()).limit(1)).scalars().first()

    def validate_tag_parent(self, parent_id: int | None, workspace: str | None, tag_id: int | None = None) -> None:
        """验证父标签存在、作用域相同、层级无环，且不违反维度的一层限制。

        浏览维度下只有一层取值：父标签在维度下面（取值，或历史数据里取值下面
        更深的标签）时不能再往下挂；父标签是维度时，挂上去的标签自己不能再带子标签。

        Args:
            parent_id: 新的父标签 ID；None 表示顶级
            workspace: 标签所在的作用域（工作区路径，None 为全局）
            tag_id: 被移动的标签 ID；新建时为 None

        Raises:
            ValueError: 父标签不存在、作用域不同、成环，或违反维度的一层限制
        """
        parent = self.session.get(Tag, parent_id) if parent_id is not None else None
        if parent is not None:
            if self.is_below_facet(parent):
                raise ValueError(f"「{parent.name}」在浏览维度下面，维度下只能有一层取值，取值下面不能再有子标签")
            if self.is_facet(parent) and tag_id is not None and self.has_children(tag_id):
                moving = self.session.get(Tag, tag_id)
                raise ValueError(
                    f"「{moving.name if moving else tag_id}」带着子标签，放到维度「{parent.name}」下面会超过一层；"
                    "维度下只能有一层取值"
                )
        visited = {tag_id} if tag_id is not None else set()
        while parent_id is not None:
            if parent_id in visited:
                raise ValueError("标签不能以自身或后代作为父标签")
            visited.add(parent_id)
            parent = self.session.get(Tag, parent_id)
            if parent is None or parent.workspace != workspace:
                raise ValueError("父标签不存在或不属于同一工作区")
            parent_id = parent.parent_id

    def create_tag(self, spec: TagSpec, workspace: str | None = None, parent_id: int | None = None) -> Tag:
        """创建新标签

        Args:
            spec: 标签规格
            workspace: 工作目录路径，None 表示全局标签
            parent_id: 父标签ID，None 表示顶级标签

        Returns:
            创建的标签对象
        """
        from pathlib import Path
        self.validate_tag_parent(parent_id, Path(workspace).as_posix() if workspace else None)
        tag = Tag(
            name=spec.name,
            color=spec.color,
            icon=spec.icon,
            description=spec.description,
            workspace=Path(workspace).as_posix() if workspace else None,
            parent_id=parent_id,
        )
        self.session.add(tag)
        # 清除缓存
        self.clear_search_cache()
        return tag

    def get_or_create_tag(self, spec: TagSpec, workspace: str | None = None, parent_id: int | None = None) -> Tag:
        """获取或创建标签

        只在同一父标签下复用同名标签；父标签不同时各自创建。

        Args:
            spec: 标签规格
            workspace: 工作目录路径，None 表示全局标签
            parent_id: 父标签ID，None 表示顶级标签

        Returns:
            已存在的同级同名标签，或新建的标签
        """
        existing = self.get_sibling_tag(spec.name, workspace, parent_id)
        if existing is not None:
            return existing
        return self.create_tag(spec, workspace, parent_id)

    def delete_tag(self, tag_id: int) -> None:
        """删除标签及其关联"""
        self.session.execute(delete(FileTag).where(FileTag.tag_id == tag_id))
        tag = self.session.execute(select(Tag).where(Tag.id == tag_id)).scalar_one_or_none()
        if tag is not None:
            self.session.delete(tag)
        # 清除缓存
        self.clear_search_cache()

    def merge_tags(self, source_id: int, target_id: int) -> int:
        """把一个标签合并到另一个标签，合并后 source 被删除

        source 上的文件关联并入 target（已同时带两者的文件不产生重复行）；
        source 的直接子标签改挂到 target 下，target 下已有同名子标签时递归合并。
        这是结构性操作，不按不可交叉维度做替换：合并后可能留下一个文件在不可交叉
        维度下带着多个取值的残留，不自动删除关联。
        不提交事务，由调用方统一 commit 或 rollback。

        Args:
            source_id: 被合并（将被删除）的标签 ID
            target_id: 保留的标签 ID

        Returns:
            原先直接挂在 source 上的文件数（不含其子标签上的文件）

        Raises:
            ValueError: 标签不存在、两者相同、不属于同一工作区，target 是 source 的后代，
                或合并后会把文件挂到维度上、在取值下面留下子标签
        """
        # 会话关闭了 autoflush：先落盘挂起的修改，下面的查询才能看到最新层级
        self.session.flush()
        if source_id == target_id:
            raise ValueError("不能把标签合并到它自己")
        source = self.session.get(Tag, source_id)
        target = self.session.get(Tag, target_id)
        if source is None or target is None:
            raise ValueError("要合并的标签不存在")
        if source.workspace != target.workspace:
            raise ValueError("只能合并同一工作区内的标签")
        ancestor_id = target.parent_id
        visited = {target_id}
        while ancestor_id is not None and ancestor_id not in visited:
            if ancestor_id == source_id:
                raise ValueError("不能把标签合并到它自己的子标签")
            visited.add(ancestor_id)
            ancestor = self.session.get(Tag, ancestor_id)
            ancestor_id = ancestor.parent_id if ancestor is not None else None

        blocker = self.merge_blocker(source, target)
        if blocker:
            raise ValueError(blocker)

        moved = self.session.execute(
            select(func.count()).select_from(FileTag).where(FileTag.tag_id == source_id)
        ).scalar() or 0
        self.session.execute(
            sqlite_insert(FileTag)
            .from_select(
                ["file_id", "tag_id"],
                select(FileTag.file_id, literal(target_id)).where(FileTag.tag_id == source_id),
            )
            .on_conflict_do_nothing()
        )

        children = list(self.session.execute(
            select(Tag).where(Tag.parent_id == source_id).order_by(Tag.id.asc())
        ).scalars())
        for child in children:
            twin = self.get_sibling_tag(child.name, target.workspace, target_id)
            if twin is not None and twin.id != child.id:
                self.merge_tags(child.id, twin.id)
            else:
                child.parent_id = target_id
                self.session.flush()

        # 丢掉 source 上可能已加载的 children / files 集合：它们此刻已过期，
        # 带着旧集合删除会让 ORM 把刚改挂的子标签的 parent_id 清空
        source_uid, target_uid, scope = source.uid, target.uid, source.workspace
        self.session.expire(source)
        self.delete_tag(source_id)
        self.session.flush()
        self.note_merged_tag(source_uid, target_uid, scope)
        self.clear_search_cache()
        return int(moved)

    def note_merged_tag(self, uid: str, into: str, workspace: str | None) -> None:
        """记下一个标签并进了另一个：还没读到的数据包里、暂时不在的文件上，用的仍是原来的标识。

        Args:
            uid: 已经不在的标签的 uid
            into: 留下的标签的 uid
            workspace: 不在了的那个属于哪个工作区，全局标签为 None
        """
        # 先让删除落库：触发器会登记同一个 uid，这里再盖上去
        self.session.flush()
        self.session.execute(insert(DeletedTag).prefix_with("OR REPLACE"), [
            {"uid": uid, "workspace": workspace or "", "at": time.time(), "into": into},
        ])

    # ========== 浏览维度的约束 ==========

    def is_below_facet(self, tag: Tag | None) -> bool:
        """标签是不是在某个浏览维度下面（取值，或历史数据里取值下面更深的标签）。

        Args:
            tag: 标签行对象，可以为 None

        Returns:
            某个祖先是维度时为 True；维度本身与普通标签树里的标签为 False
        """
        visited: set[int] = set()
        current = tag
        while current is not None and current.parent_id is not None and current.parent_id not in visited:
            visited.add(current.parent_id)
            current = self.session.get(Tag, current.parent_id)
            if self.is_facet(current):
                return True
        return False

    def merge_blocker(self, source: Tag, target: Tag) -> str | None:
        """把 source 并入 target 会不会违反维度的限制。

        合并后 target 带上 source 的文件关联与子标签：维度本身不能挂文件，维度下
        只有一层取值。调用前应先 flush，子标签与文件关联按库里的状态判断。

        Args:
            source: 被合并的标签
            target: 保留的标签

        Returns:
            违反时返回原因，否则为 None
        """
        if self.is_facet(target):
            linked = self.get_tag_file_count(source.id)
            if linked:
                return f"「{target.name}」是浏览维度，不能直接挂文件；「{source.name}」带着 {linked} 个文件，不能并入它"
            if self.has_grandchildren(source.id):
                return (
                    f"「{source.name}」的子标签下面还有子标签，并入维度「{target.name}」后会超过一层；"
                    "维度下只能有一层取值"
                )
        elif self.is_below_facet(target) and self.has_children(source.id):
            return f"「{target.name}」在浏览维度下面，取值下面不能再有子标签；「{source.name}」带着子标签，不能并入它"
        return None

    @staticmethod
    def is_facet(tag: Tag | None) -> bool:
        """标签是不是浏览维度（facet_kind 非空的顶级标签）。

        Args:
            tag: 标签行对象，可以为 None

        Returns:
            是维度时为 True
        """
        return tag is not None and tag.parent_id is None and bool(tag.facet_kind)

    def is_facet_value(self, tag: Tag | None) -> bool:
        """标签是不是某个浏览维度的取值（维度的直接子标签）。

        Args:
            tag: 标签行对象，可以为 None

        Returns:
            是取值时为 True
        """
        if tag is None or tag.parent_id is None:
            return False
        return self.is_facet(self.session.get(Tag, tag.parent_id))

    @staticmethod
    def is_single_value_facet(tag: Tag | None) -> bool:
        """标签是不是取值不可交叉的浏览维度。

        facet_multi 为 None（新对象还没 flush、默认值未生效）时一律当作可交叉。

        Args:
            tag: 标签行对象，可以为 None

        Returns:
            是维度且 facet_multi 明确为 False 时为 True
        """
        return Repo.is_facet(tag) and tag.facet_multi is False

    def facet_place(self, tag_id: int) -> tuple[Tag, Tag] | None:
        """标签在浏览维度里的位置：所属的维度与取值。

        取值返回它自己作为取值；历史数据里取值下面更深的标签归到它所属的取值上。

        Args:
            tag_id: 标签 ID

        Returns:
            (维度, 取值)；维度本身、普通标签与不存在的标签为 None
        """
        current = self.session.get(Tag, int(tag_id))
        below: Tag | None = None
        visited: set[int] = set()
        while current is not None and current.id not in visited:
            visited.add(current.id)
            if self.is_facet(current):
                return (current, below) if below is not None else None
            if current.parent_id is None:
                return None
            below = current
            current = self.session.get(Tag, current.parent_id)
        return None

    def single_value_targets(self, tag_ids: Iterable[int]) -> dict[int, int]:
        """一组将要加给文件的标签里，各不可交叉维度的目标取值。

        Args:
            tag_ids: 将要加给文件的标签 ID（历史深层标签归到所属取值上）

        Returns:
            {维度 ID: 取值 ID}，只收集不可交叉的维度

        Raises:
            ValueError: 同一个不可交叉维度出现了两个不同的取值
        """
        targets: dict[int, int] = {}
        for tag_id in dict.fromkeys(int(t) for t in tag_ids):
            place = self.facet_place(tag_id)
            if place is None or not self.is_single_value_facet(place[0]):
                continue
            facet, value = place
            if targets.setdefault(int(facet.id), int(value.id)) != int(value.id):
                raise ValueError(f"「{facet.name}」的取值不可交叉，一个文件只能有一个取值，不能一次加上两个")
        return targets

    def _other_value_links(
        self, file_ids: Iterable[int], facet_id: int, value_id: int, batch_size: int = DEFAULT_BATCH_SIZE
    ) -> list[tuple[int, int]]:
        """查出文件在某维度下、目标取值子树以外的关联。

        维度与取值的子树都用递归子查询表示，不把 ID 展开成参数：演员这类维度可能有
        成千上万个取值，展开会超过 SQLite 的变量个数上限。

        Args:
            file_ids: 文件 ID
            facet_id: 维度标签 ID
            value_id: 目标取值标签 ID
            batch_size: 每批查询的文件数

        Returns:
            [(文件 ID, 标签 ID)]，按文件 ID、标签 ID 升序
        """
        ids = list(dict.fromkeys(int(file_id) for file_id in file_ids))
        links: list[tuple[int, int]] = []
        for start in range(0, len(ids), batch_size):
            batch = ids[start:start + batch_size]
            links.extend(
                (int(file_id), int(tag_id))
                for file_id, tag_id in self.session.execute(
                    select(FileTag.file_id, FileTag.tag_id).where(
                        FileTag.file_id.in_(batch),
                        FileTag.tag_id.in_(self._descendant_ids_select(facet_id)),
                        FileTag.tag_id != value_id,
                        FileTag.tag_id.not_in(self._descendant_ids_select(value_id)),
                    )
                )
            )
        return sorted(links)

    def _drop_other_values(
        self, file_ids: Iterable[int], targets: Mapping[int, int], batch_size: int = DEFAULT_BATCH_SIZE
    ) -> AttachResult:
        """去掉文件在不可交叉维度下、目标取值以外的关联。

        Args:
            file_ids: 文件 ID
            targets: {维度 ID: 目标取值 ID}
            batch_size: 每批删除的文件数

        Returns:
            被移除的标签 ID 与受影响的文件数
        """
        ids = list(dict.fromkeys(int(file_id) for file_id in file_ids))
        removed_tags: set[int] = set()
        touched: set[int] = set()
        for facet_id, value_id in targets.items():
            links = self._other_value_links(ids, facet_id, value_id, batch_size)
            if not links:
                continue
            by_file: dict[int, list[int]] = {}
            for file_id, tag_id in links:
                by_file.setdefault(file_id, []).append(tag_id)
            files = sorted(by_file)
            for start in range(0, len(files), batch_size):
                batch = files[start:start + batch_size]
                # 只用实际查到的标签 ID 删除，不把递归子查询写进 DELETE
                tag_ids = sorted({tag_id for file_id in batch for tag_id in by_file[file_id]})
                self.session.execute(
                    delete(FileTag).where(FileTag.file_id.in_(batch), FileTag.tag_id.in_(tag_ids))
                )
            removed_tags.update(tag_id for _, tag_id in links)
            touched.update(by_file)
        if touched:
            self.clear_search_cache()
        return AttachResult(tuple(sorted(removed_tags)), len(touched))

    def count_multi_value_files(self, facet_id: int) -> int:
        """统计在某维度下带着两个及以上不同取值的文件数。

        历史数据里取值下面更深的标签归到所属取值上，同一取值子树只算一个。

        Args:
            facet_id: 维度标签 ID

        Returns:
            文件数
        """
        # sub(value_id, tag_id)：每个取值连同它的全部后代，UNION 去重防环
        seed = (
            select(Tag.id.label("value_id"), Tag.id.label("tag_id"))
            .where(Tag.parent_id == facet_id)
            .cte("multi_sub", recursive=True)
        )
        child = aliased(Tag)
        sub = seed.union(select(seed.c.value_id, child.id).where(child.parent_id == seed.c.tag_id))
        per_file = (
            select(FileTag.file_id)
            .join(sub, sub.c.tag_id == FileTag.tag_id)
            .group_by(FileTag.file_id)
            .having(func.count(func.distinct(sub.c.value_id)) > 1)
        ).subquery()
        return int(self.session.execute(select(func.count()).select_from(per_file)).scalar() or 0)

    def facet_ids_among(self, tag_ids: Iterable[int]) -> list[int]:
        """挑出一组标签里的浏览维度。

        Args:
            tag_ids: 标签 ID

        Returns:
            其中是维度的标签 ID，升序
        """
        ids = list(dict.fromkeys(int(tag_id) for tag_id in tag_ids))
        found: list[int] = []
        for start in range(0, len(ids), DEFAULT_BATCH_SIZE):
            found.extend(self.session.execute(
                select(Tag.id).where(
                    Tag.id.in_(ids[start:start + DEFAULT_BATCH_SIZE]),
                    Tag.parent_id.is_(None),
                    Tag.facet_kind.is_not(None),
                    Tag.facet_kind != "",
                )
            ).scalars())
        return sorted(int(tag_id) for tag_id in found)

    def facet_tree_tag_ids(self) -> list[int]:
        """全部浏览维度连同它们的全部后代的标签 ID。

        Returns:
            标签 ID 列表（维度树之间不重叠，顺序不保证）
        """
        seed = (
            select(Tag.id.label("id"))
            .where(Tag.parent_id.is_(None), Tag.facet_kind.is_not(None), Tag.facet_kind != "")
            .cte("facet_trees", recursive=True)
        )
        child = aliased(Tag)
        tree = seed.union(select(child.id).where(child.parent_id == seed.c.id))
        return [int(tag_id) for tag_id in self.session.execute(select(tree.c.id)).scalars()]

    def ensure_attachable(self, tag_ids: Iterable[int]) -> None:
        """确认这些标签都能加给文件：浏览维度本身不行，只能加它下面的取值。

        Args:
            tag_ids: 将要加给文件的标签 ID

        Raises:
            ValueError: 其中有浏览维度
        """
        facets = self.facet_ids_among(tag_ids)
        if facets:
            names = "、".join(
                f"「{name}」" for name in self.session.execute(
                    select(Tag.name).where(Tag.id.in_(facets)).order_by(Tag.id)
                ).scalars()
            )
            raise ValueError(f"{names}是浏览维度，不能直接加给文件，请改用它下面的取值")

    def has_children(self, tag_id: int) -> bool:
        """标签下面有没有子标签。

        Args:
            tag_id: 标签 ID

        Returns:
            有子标签时为 True
        """
        return self.session.execute(
            select(Tag.id).where(Tag.parent_id == tag_id).limit(1)
        ).first() is not None

    def has_grandchildren(self, tag_id: int) -> bool:
        """标签下面有没有第二层子标签。

        Args:
            tag_id: 标签 ID

        Returns:
            有孙辈标签时为 True
        """
        child = aliased(Tag)
        grandchild = aliased(Tag)
        return self.session.execute(
            select(grandchild.id)
            .join(child, grandchild.parent_id == child.id)
            .where(child.parent_id == tag_id)
            .limit(1)
        ).first() is not None

    def check_facet_candidate(self, tag: Tag) -> None:
        """确认一个顶级标签可以设为浏览维度。

        维度本身不能挂文件，维度下只有一层取值：已经直接挂着文件、或者下面有
        不止一层子标签的标签，要先整理好再设。

        Args:
            tag: 待设为维度的标签

        Raises:
            ValueError: 标签直接挂着文件，或者下面有孙辈标签
        """
        linked = self.get_tag_file_count(tag.id)
        if linked:
            raise ValueError(
                f"「{tag.name}」直接挂在 {linked} 个文件上。维度本身不能加给文件，"
                "请先把这些文件改挂到它的子标签上，再设为维度"
            )
        if self.has_grandchildren(tag.id):
            raise ValueError(
                f"「{tag.name}」下面不止一层子标签。维度下只能有一层取值，请先整理层级，再设为维度"
            )

    def _deep_facet_tag_pairs(self) -> list[tuple[int, int]]:
        """维度树里深度不小于 2 的标签（取值下面的子标签，含更深的）及其所属取值。

        Returns:
            [(子标签 ID, 所属取值 ID), ...]，按子标签 ID 升序；每个子标签只出现一次
        """
        # sub(value_id, tag_id)：每个取值连同它的全部后代，UNION 去重防环。
        # 种子里标签与它的维度是同一张表，维度一侧必须用别名自连接
        facet = aliased(Tag)
        seed = (
            select(Tag.id.label("value_id"), Tag.id.label("tag_id"))
            .join(facet, Tag.parent_id == facet.id)
            .where(facet.parent_id.is_(None), facet.facet_kind.is_not(None), facet.facet_kind != "")
            .cte("facet_deep", recursive=True)
        )
        child = aliased(Tag)
        sub = seed.union(select(seed.c.value_id, child.id).where(child.parent_id == seed.c.tag_id))
        rows = self.session.execute(
            select(sub.c.tag_id, sub.c.value_id)
            .where(sub.c.tag_id != sub.c.value_id)
            .order_by(sub.c.tag_id, sub.c.value_id)
        ).all()
        pairs: dict[int, int] = {}
        for tag_id, value_id in rows:
            # 一个标签只有一个父标签，正常只会出现一次；层级成环时只留第一次
            pairs.setdefault(int(tag_id), int(value_id))
        return list(pairs.items())

    def _count_tag_links(self, tag_ids: list[int], batch_size: int = DEFAULT_BATCH_SIZE) -> int:
        """一组标签上直接挂着的文件关联数（file_tags 的行数）。

        Args:
            tag_ids: 标签 ID，不能有重复
            batch_size: 每条语句里标签 ID 的个数上限

        Returns:
            关联行数；tag_ids 为空时为 0
        """
        total = 0
        for start in range(0, len(tag_ids), batch_size):
            total += self.session.execute(
                select(func.count()).select_from(FileTag)
                .where(FileTag.tag_id.in_(tag_ids[start:start + batch_size]))
            ).scalar() or 0
        return int(total)

    def find_facet_issues(self, samples: int = FACET_ISSUE_SAMPLES) -> FacetIssues:
        """检查不合浏览维度规则的历史数据。只读，不改任何数据。

        检查两类，都是加上维度约束之前留下的，现在的写入路径造不出来：

        - 直接挂在维度上的文件关联（维度本身不能加给文件）；
        - 取值下面的子标签，含更深的（维度下只有一层取值）。

        不检查的两种情形：非顶级标签带 facet_kind（新建、更新、导入一直拦着，应用写不出，
        各处也把它当普通标签）；维度树里 workspace 非空的标签（v5 迁移已在启动时改成全局）。

        Args:
            samples: 每类带回的示例个数上限

        Returns:
            两类数据的数量与示例；数量的口径与 tidy_facet_issues 的返回值相同
        """
        # 会话关闭了 autoflush：先落盘挂起的修改，下面的查询才能看到最新层级
        self.session.flush()
        samples = max(0, int(samples))

        facet_rows = self.session.execute(
            select(Tag.id, Tag.name, func.count())
            .join(FileTag, FileTag.tag_id == Tag.id)
            .where(Tag.parent_id.is_(None), Tag.facet_kind.is_not(None), Tag.facet_kind != "")
            .group_by(Tag.id)
            .order_by(func.count().desc(), Tag.id)
        ).all()
        facet_links = sum(int(count) for _, _, count in facet_rows)
        facet_link_samples = tuple(
            FacetIssueSample(name=name, count=int(count)) for _, name, count in facet_rows[:samples]
        )

        pairs = self._deep_facet_tag_pairs()
        deep_links = self._count_tag_links([tag_id for tag_id, _ in pairs])

        # 示例只查列，不加载 Tag 对象；不论多深都写它将并入的那个取值
        shown = pairs[:samples]
        deep_tag_samples: tuple[FacetIssueSample, ...] = ()
        if shown:
            shown_ids = [tag_id for tag_id, _ in shown]
            info = {
                int(tag_id): (name, parent_id)
                for tag_id, name, parent_id in self.session.execute(
                    select(Tag.id, Tag.name, Tag.parent_id)
                    .where(Tag.id.in_(sorted({*shown_ids, *(value_id for _, value_id in shown)})))
                )
            }
            facet_names = {
                int(tag_id): name
                for tag_id, name in self.session.execute(
                    select(Tag.id, Tag.name).where(Tag.id.in_(sorted({
                        info[value_id][1] for _, value_id in shown
                        if value_id in info and info[value_id][1] is not None
                    })))
                )
            }
            link_counts = {
                int(tag_id): int(count)
                for tag_id, count in self.session.execute(
                    select(FileTag.tag_id, func.count())
                    .where(FileTag.tag_id.in_(shown_ids))
                    .group_by(FileTag.tag_id)
                )
            }
            listed: list[FacetIssueSample] = []
            for tag_id, value_id in shown:
                value_name, facet_id = info.get(value_id, ("", None))
                names = (facet_names.get(facet_id, ""), value_name, info.get(tag_id, ("", None))[0])
                listed.append(FacetIssueSample(name=" › ".join(names), count=link_counts.get(tag_id, 0)))
            deep_tag_samples = tuple(listed)

        return FacetIssues(
            facet_links=facet_links,
            deep_tags=len(pairs),
            deep_links=deep_links,
            facet_link_samples=facet_link_samples,
            deep_tag_samples=deep_tag_samples,
        )

    def tidy_facet_issues(self, batch_size: int = DEFAULT_BATCH_SIZE) -> FacetTidyResult:
        """一次性整理不合浏览维度规则的历史数据（find_facet_issues 查出的两类）。

        分两步：

        1. 直接挂在维度上的文件关联：移除。这类关联不计入任何取值，也不影响
           「未整理」的判定，移除前后媒体库显示不变。
        2. 取值下面的子标签（含更深的）：并入所属取值。文件关联改挂到取值上并去重，
           子标签删除；它的名称、颜色、图标、描述、封面不继承给取值。取值计数本来就
           含后代，各取值的数量不变。

        不走 merge_tags：它不允许带子标签的标签并入取值，深层子树只能自底向上逐个合并；
        标签与取值的作用域不一致时还会抛错。这里一次查出全部（子标签, 取值）对，按取值
        批量改挂，不看作用域，没有会失败的分支。

        不提交事务，由调用方统一 commit 或 rollback。整理后两类数据都不存在，重复执行
        结果全为 0。

        Args:
            batch_size: 每条语句里标签 ID 的个数上限

        Returns:
            实际处理的数量，以及每个子标签并入了哪个取值
        """
        # 会话关闭了 autoflush：先落盘挂起的修改
        self.session.flush()

        # 维度上的关联放在最前面：第一条就是写语句，事务与写锁从这里开始，
        # 后面查到的子标签不会在改挂途中被别的连接改掉。
        # 不同步会话里的对象（收尾时整体过期），这样是一条普通的 DELETE，rowcount 准确
        removed = self.session.execute(
            delete(FileTag)
            .where(FileTag.tag_id.in_(
                select(Tag.id).where(
                    Tag.parent_id.is_(None), Tag.facet_kind.is_not(None), Tag.facet_kind != ""
                )
            ))
            .execution_options(synchronize_session=False)
        ).rowcount or 0

        pairs = self._deep_facet_tag_pairs()
        deep_ids = [tag_id for tag_id, _ in pairs]
        # 改挂之前数：已同时带着取值的文件，改挂时不产生新行，但它原有的关联照样算一条
        moved = self._count_tag_links(deep_ids, batch_size)

        by_value: dict[int, list[int]] = {}
        for tag_id, value_id in pairs:
            by_value.setdefault(value_id, []).append(tag_id)
        for value_id, tag_ids in by_value.items():
            for start in range(0, len(tag_ids), batch_size):
                # 与 merge_tags 同款写法；SELECT 必须带 WHERE，否则 SQLite 解析 ON CONFLICT 有歧义
                self.session.execute(
                    sqlite_insert(FileTag)
                    .from_select(
                        ["file_id", "tag_id"],
                        select(FileTag.file_id, literal(value_id))
                        .where(FileTag.tag_id.in_(tag_ids[start:start + batch_size])),
                    )
                    .on_conflict_do_nothing()
                )

        uids: dict[int, str] = {}
        involved = [*deep_ids, *by_value]
        for start in range(0, len(involved), batch_size):
            uids.update(self.session.execute(
                select(Tag.id, Tag.uid).where(Tag.id.in_(involved[start:start + batch_size]))
            ).all())

        # 全部改挂完再删。父子跨批时父标签先删，子标签的 parent_id 被外键置空，
        # 仍按 id 在后一批删除，不需要自底向上排序
        for start in range(0, len(deep_ids), batch_size):
            chunk = deep_ids[start:start + batch_size]
            self.session.execute(
                delete(FileTag).where(FileTag.tag_id.in_(chunk)).execution_options(synchronize_session=False)
            )
            # 带 fetch：会话里已加载的 Tag 对象一并移除，之后 session.get 才会返回 None
            self.session.execute(
                delete(Tag).where(Tag.id.in_(chunk)).execution_options(synchronize_session="fetch")
            )

        for tag_id, value_id in pairs:
            self.note_merged_tag(uids[tag_id], uids[value_id], None)
        # 丢掉已加载的 tag.files、file.tags、tag.children 旧集合
        self.session.expire_all()
        self.clear_search_cache()
        return FacetTidyResult(
            facet_links_removed=int(removed),
            deep_tags_merged=len(pairs),
            deep_links_moved=moved,
            merged=tuple(pairs),
        )

    def count_subtree_files_outside(self, tag_id: int, root: str) -> int:
        """标签连同全部后代挂着的文件里，有多少个不在某个目录之下。

        Args:
            tag_id: 子树的根标签 ID
            root: 目录（工作区根路径）

        Returns:
            不在 root 之下的文件数（同一个文件只计一次）
        """
        in_subtree = or_(FileTag.tag_id == int(tag_id), FileTag.tag_id.in_(self._descendant_ids_select(tag_id)))
        return int(self.session.execute(
            select(func.count(func.distinct(FileTag.file_id)))
            .join(File, File.id == FileTag.file_id)
            .where(in_subtree, ~path_prefix(File.path, root))
        ).scalar() or 0)

    def move_subtree_to_scope(self, tag_id: int, workspace: str | None) -> None:
        """把标签连同全部后代改到另一个作用域。不提交事务。

        Args:
            tag_id: 子树的根标签 ID
            workspace: 新的作用域（工作区路径）；None 表示全局
        """
        ids = [int(tag_id), *(int(i) for i in self.session.execute(self._descendant_ids_select(tag_id)).scalars())]
        scope = Path(workspace).as_posix() if workspace else None
        for start in range(0, len(ids), DEFAULT_BATCH_SIZE):
            self.session.execute(
                update(Tag)
                .where(Tag.id.in_(ids[start:start + DEFAULT_BATCH_SIZE]))
                .values(workspace=scope)
                .execution_options(synchronize_session="fetch")
            )
        # 同一个文件夹有两份时，两边的标签标识相同；换了作用域就不再是同一个，换个新标识分开
        moved, twin = aliased(Tag), aliased(Tag)
        for twin_id in self.session.execute(
            select(moved.id).join(twin, (twin.uid == moved.uid) & (twin.id != moved.id)).where(moved.id.in_(ids)).distinct()
        ).scalars().all():
            self.session.get(Tag, twin_id).uid = new_uid()
        self.session.flush()
        self.clear_search_cache()

    # ========== 文件-标签关联操作 ==========

    def attach_tags(self, file_row: File, tags: Iterable[Tag]) -> list[int]:
        """为文件添加标签（跳过已存在的）

        浏览维度本身不能加给文件；文件原来就带着的（历史数据）不算新加，照常保留。
        新加的标签是不可交叉维度的取值时，替换文件在该维度下原有的取值。只按新加的
        标签计算替换：请求里带着文件原有的多个取值（历史残留）时既不报错也不删除。

        Args:
            file_row: 文件行对象
            tags: 要加上的标签

        Returns:
            不可交叉维度里被替换掉的标签 ID，按移除顺序

        Raises:
            ValueError: 要新加的标签里有浏览维度，或同一个不可交叉维度新加了两个不同取值
        """
        existing = {tag.id for tag in file_row.tags}
        tags = list(tags)
        new_ids = [tag.id for tag in tags if tag.id not in existing]
        self.ensure_attachable(new_ids)
        targets = self.single_value_targets(new_ids)
        removed: list[int] = []
        if targets:
            for tag in list(file_row.tags):
                place = self.facet_place(tag.id)
                if place is None:
                    continue
                facet_id, value_id = int(place[0].id), int(place[1].id)
                if facet_id in targets and targets[facet_id] != value_id:
                    file_row.tags.remove(tag)
                    removed.append(int(tag.id))
        added = False
        for tag in tags:
            if tag.id not in existing:
                file_row.tags.append(tag)
                existing.add(tag.id)
                added = True
        if added or removed:
            # 清除缓存
            self.clear_search_cache()
        return removed

    def attach_tags_to_files(
        self, file_ids: Iterable[int], tag_ids: Iterable[int], batch_size: int = DEFAULT_BATCH_SIZE
    ) -> AttachResult:
        """批量为多个文件添加标签

        标签是不可交叉维度的取值时，批量添加就是「把这些文件在该维度下设为这个取值」：
        文件在该维度下原有的其他取值（含历史残留，即使文件本来就带着这个取值）一并去掉。
        删除走 Core 语句，会话里已加载的 File.tags 集合随之过期，调用方不要在同一会话里
        紧接着读它。

        Args:
            file_ids: 文件 ID
            tag_ids: 要加上的标签 ID
            batch_size: 每批插入的关联数

        Returns:
            不可交叉维度里被替换掉的关联

        Raises:
            ValueError: 标签里有浏览维度（维度本身不能加给文件，只能加它下面的取值），
                或同一个不可交叉维度给了两个不同的取值
        """
        file_ids = list(file_ids)
        tag_ids = list(tag_ids)

        if not file_ids or not tag_ids:
            return AttachResult()
        self.ensure_attachable(tag_ids)
        targets = self.single_value_targets(tag_ids)
        result = self._drop_other_values(file_ids, targets) if targets else AttachResult()

        existing = {
            (file_id, tag_id)
            for file_id, tag_id in self.session.execute(
                select(FileTag.file_id, FileTag.tag_id).where(
                    FileTag.file_id.in_(file_ids),
                    FileTag.tag_id.in_(tag_ids),
                )
            )
        }

        new_associations: list[dict] = []
        for file_id in file_ids:
            for tag_id in tag_ids:
                if (file_id, tag_id) not in existing:
                    new_associations.append({"file_id": file_id, "tag_id": tag_id})
                    if len(new_associations) >= batch_size:
                        self.session.execute(FileTag.__table__.insert(), new_associations)
                        new_associations.clear()

        if new_associations:
            self.session.execute(FileTag.__table__.insert(), new_associations)
            # 清除缓存
            self.clear_search_cache()
        return result

    def attach_tag_pairs(self, pairs: Iterable[tuple[int, int]]) -> None:
        """成批写入已经定好的「文件、标签」关联，已有的跳过。读入工作区数据包时用。

        不替换不可交叉维度下原有的取值：合并时已经定好每个文件留哪些。
        按文件排好序再写，几十万条也只要几秒。

        Args:
            pairs: (文件 ID, 标签 ID)

        Raises:
            ValueError: 标签里有浏览维度
        """
        rows = [{"file_id": file_id, "tag_id": tag_id} for file_id, tag_id in sorted(set(pairs))]
        if not rows:
            return
        self.ensure_attachable(list({row["tag_id"] for row in rows}))
        self.session.execute(FileTag.__table__.insert().prefix_with("OR IGNORE"), rows)
        self.clear_search_cache()

    def detach_all_tags(self, file_row: File) -> None:
        """移除文件的所有标签"""
        if file_row.tags:
            file_row.tags.clear()
            # 清除缓存
            self.clear_search_cache()

    def remove_tag_from_file(self, file_row: File, tag: Tag) -> None:
        """从文件移除单个标签"""
        if tag in file_row.tags:
            file_row.tags.remove(tag)
            # 清除缓存
            self.clear_search_cache()

    def detach_tag_from_files(
        self, file_ids: Iterable[int], tag_id: int
    ) -> int:
        """批量从多个文件移除指定标签

        Args:
            file_ids: 文件 ID 列表
            tag_id: 要移除的标签 ID

        Returns:
            实际删除的关联数量
        """
        file_ids = list(file_ids)
        if not file_ids:
            return 0

        result = self.session.execute(
            delete(FileTag).where(
                FileTag.file_id.in_(file_ids),
                FileTag.tag_id == tag_id,
            )
        )
        affected = result.rowcount or 0
        if affected > 0:
            # 清除缓存
            self.clear_search_cache()
        return affected

    # ========== 搜索功能 ==========

    def _descendant_ids_select(self, tag_id: int):
        """构造「某标签的全部后代标签 id」的查询，不含它自己。

        递归部分用 UNION 去重，层级里即使有环也会终止。

        Args:
            tag_id: 起点标签 ID

        Returns:
            只有一列 id 的 select 语句
        """
        tree = (
            select(Tag.id.label("id"))
            .where(Tag.parent_id == tag_id)
            .cte(f"tag_descendants_{int(tag_id)}", recursive=True)
        )
        child = aliased(Tag)
        tree = tree.union(select(child.id).where(child.parent_id == tree.c.id))
        return select(tree.c.id)

    def _search_statement(self, query: SearchQuery):
        """统一构造完整搜索条件，确保计数与分页范围一致。"""
        stmt = select(File)

        # 片名搜索、按片名或年份排序都要用到 media_meta。file_id 是它的主键，
        # 外连接不会让文件行变多。
        search_title = bool(query.text) and query.include_title
        if search_title or query.sort_by in MEDIA_SORTS:
            stmt = stmt.outerjoin(MediaMeta, MediaMeta.file_id == File.id)

        # 始终使用字面子串语义；长词使用 trigram 在数据库内筛选 ID。
        if query.text:
            term = query.text.replace("!", "!!").replace("%", "!%").replace("_", "!_")
            name_match = File.name.ilike(f"%{term}%", escape="!")
            if search_title:
                # 片名不在 trigram 索引里，这条分支不能用索引收窄
                stmt = stmt.where(or_(name_match, MediaMeta.title.ilike(f"%{term}%", escape="!")))
            else:
                stmt = stmt.where(name_match)
                if query.use_fts and len(query.text) >= 3 and "\x00" not in query.text:
                    sql = self.session.execute(text("SELECT sql FROM sqlite_master WHERE name='files_fts'")).scalar() or ""
                    if "trigram" in sql.lower():
                        phrase = '"' + query.text.replace('"', '""') + '"'
                        ids = text("SELECT rowid FROM files_fts WHERE files_fts MATCH :substring").bindparams(substring=phrase).columns(rowid=File.id.type).subquery()
                        stmt = stmt.where(File.id.in_(select(ids.c.rowid)))

        # 路径前缀过滤
        if query.root:
            root_posix = Path(query.root).as_posix()
            stmt = stmt.where(path_prefix(File.path, root_posix))

        if query.roots is not None:
            stmt = stmt.where(or_(*(path_prefix(File.path, root) for root in query.roots)) if query.roots else False)

        # 文件类型过滤。有标签分组时文件行按分组求出的 ID 逐个取，类型直接从行里判断；
        # 若用 idx_files_type 判断，每个 ID 要多查一次索引
        if query.types:
            file_type = _no_index(File.type) if query.tag_groups else File.type
            stmt = stmt.where(file_type.in_(query.types))

        # 标签过滤
        if query.tags:
            stmt = stmt.join(FileTag, FileTag.file_id == File.id).join(
                Tag, Tag.id == FileTag.tag_id
            )
            stmt = stmt.where(Tag.id.in_(query.tags))
            if query.match_all_tags:
                stmt = stmt.group_by(File.id).having(
                    func.count(func.distinct(Tag.id)) == len(query.tags)
                )
            else:
                stmt = stmt.distinct()

        # 标签分组：组间「且」、组内「或」。先由 file_tags 求出满足全部分组的文件 ID，
        # files 只按这些 ID 取行，不必逐行扫范围内的全部文件再逐个探测
        if query.tag_groups:
            groups = [tuple(dict.fromkeys(int(tag_id) for tag_id in group)) for group in query.tag_groups]
            if all(groups):
                stmt = stmt.where(File.id.in_(self._tag_groups_select(groups)))
            else:
                # 空组不可能被满足
                stmt = stmt.where(false())

        # 未整理：至少有一个维度下没有任何取值（取值即该维度的后代标签）。
        # 维度的后代标签有成百上千个，按文件取出它的几条关联逐条比对，
        # 不让 SQLite 拿每个后代标签去探测一次索引
        if query.missing_facets:
            lacking = []
            for facet_id in dict.fromkeys(query.missing_facets):
                link = aliased(FileTag)
                lacking.append(~exists().where(
                    link.file_id == File.id,
                    _no_index(link.tag_id).in_(self._descendant_ids_select(facet_id)),
                ))
            stmt = stmt.where(or_(*lacking))

        return stmt

    def _tag_group_sizes(self, groups: list[tuple[int, ...]]) -> list[int]:
        """数一数每个标签分组有多少条关联，只数覆盖索引，不回表。

        Args:
            groups: 标签分组

        Returns:
            与 groups 一一对应的关联行数
        """
        counters = []
        for group in groups:
            link = aliased(FileTag)
            counters.append(select(func.count()).select_from(link).where(link.tag_id.in_(group)).scalar_subquery())
        return [int(size or 0) for size in self.session.execute(select(*counters)).one()]

    def _tag_groups_select(self, groups: list[tuple[int, ...]]):
        """满足全部标签分组的文件 ID 子查询（组间「且」、组内「或」）。

        从关联行最少的一组出发，沿覆盖索引 idx_file_tags_tag_file 取出文件 ID，
        其余各组按这些文件逐个校验。结果里同一文件可能出现多次，只用于 IN 条件。

        Args:
            groups: 非空的标签分组

        Returns:
            只有一列 file_id 的 select 语句
        """
        if len(groups) > 1:
            sizes = self._cached_count("tag-groups", repr(groups), lambda: tuple(self._tag_group_sizes(groups)))
            groups = [group for _, group in sorted(zip(sizes, groups), key=lambda item: item[0])]
        driver = aliased(FileTag)
        stmt = select(driver.file_id).where(driver.tag_id.in_(groups[0]))
        for group in groups[1:]:
            link = aliased(FileTag)
            tag_id = link.tag_id if len(group) <= TAG_PROBE_MAX else _no_index(link.tag_id)
            stmt = stmt.where(exists().where(link.file_id == driver.file_id, tag_id.in_(group)))
        return stmt

    def search(self, query: SearchQuery, limit: int | None = None) -> list[SearchResult]:
        """文件搜索 - 支持多种搜索条件"""
        # 检查缓存
        cached_results = self._search_cache.get(query)
        if cached_results:
            return cached_results

        stmt = self._search_statement(query)

        # 排序字段白名单及稳定的同值次序。
        stmt = stmt.order_by(*file_order(query.sort_by, query.sort_desc, with_media=True))

        # 分页
        if limit is not None:
            stmt = stmt.limit(limit)

        results = [
            SearchResult(
                file_id=int(row.id),
                path=str(row.path),
                name=str(row.name),
                type=str(row.type),
            )
            for row in self.session.execute(stmt).scalars()
        ]

        # 缓存结果
        self._search_cache.set(query, results)
        return results

    def _has_fts5(self) -> bool:
        """检查 FTS5 扩展是否可用"""
        try:
            self.session.execute(text("SELECT fts5('test')"))
            return True
        except Exception:
            return False

    def _should_use_fts(self, text: str) -> bool:
        """判断是否适合使用 FTS5 搜索"""
        # 简单启发式：包含空格或使用 * 通配符时优先使用 FTS
        return " " in text or "*" in text or len(text) > 3

    def _fts_search(self, query: str, limit: int | None = None) -> list[int]:
        """使用 FTS5 全文搜索

        FTS5 对包含 . - _ 等字符或不平衡引号的查询会抛 SQL 语法异常，
        这里捕获后返回空列表，由调用方降级为 LIKE 查询，避免整个搜索接口 500。
        """
        # 转换用户输入为 FTS5 查询语法
        # 支持: prefix*, "phrase", AND, OR, NOT
        query_text = query.replace("*", "*")  # 保留通配符

        stmt = select(FileSearch.rowid).where(
            text("files_fts MATCH :query")
        ).params(query=query_text)

        if limit is not None:
            stmt = stmt.limit(limit)

        try:
            results = self.session.execute(stmt).scalars().all()
        except Exception:
            return []
        return [int(r) for r in results if r is not None]

    def get_tags_for_file(self, file_id: int) -> list[Tag]:
        """获取文件关联的所有标签"""
        stmt = (
            select(Tag)
            .join(FileTag, FileTag.tag_id == Tag.id)
            .where(FileTag.file_id == file_id)
        )
        return list(self.session.execute(stmt).scalars())

    def get_tags_by_ids(self, tag_ids: Iterable[int]) -> list[Tag]:
        """通过 ID 批量获取标签"""
        tag_ids = list(tag_ids)
        if not tag_ids:
            return []
        stmt = select(Tag).where(Tag.id.in_(tag_ids))
        return list(self.session.execute(stmt).scalars())

    def get_files_by_ids(self, file_ids: Iterable[int], with_tags: bool = True) -> list[File]:
        """通过 ID 批量获取文件

        Args:
            file_ids: 文件 ID
            with_tags: 是否同时预加载各文件的 tags 关系。只需要标签 ID 时传 False，
                改用 get_tag_ids_map，免得为每条关联构造标签对象

        Returns:
            文件行对象，顺序不保证与传入一致
        """
        file_ids = [int(file_id) for file_id in file_ids]
        if not file_ids:
            return []
        stmt = select(File).where(File.id.in_(file_ids))
        if with_tags:
            stmt = stmt.options(selectinload(File.tags))
        return list(self.session.execute(stmt).scalars())

    def get_tag_ids_map(self, file_ids: Iterable[int]) -> dict[int, list[int]]:
        """批量读取文件带的标签 ID。

        与 File.tags 关系的内容一致：只含仍存在的标签，每个文件内按标签 ID 升序。

        Args:
            file_ids: 文件 ID

        Returns:
            {文件 ID: [标签 ID, ...]}，没有标签的文件不在结果里
        """
        ids = list(dict.fromkeys(int(file_id) for file_id in file_ids))
        result: dict[int, list[int]] = {}
        if not ids:
            return result
        for start in range(0, len(ids), DEFAULT_BATCH_SIZE):
            rows = self.session.execute(
                select(FileTag.file_id, FileTag.tag_id)
                .join(Tag, Tag.id == FileTag.tag_id)
                .where(FileTag.file_id.in_(ids[start:start + DEFAULT_BATCH_SIZE]))
                .order_by(FileTag.file_id, FileTag.tag_id)
            )
            for file_id, tag_id in rows:
                result.setdefault(int(file_id), []).append(int(tag_id))
        return result

    def get_files_by_paths(self, paths: Iterable[str]) -> list[File]:
        """通过路径批量获取文件"""
        normalized_paths = [Path(path).as_posix() for path in paths if path]
        if not normalized_paths:
            return []
        stmt = select(File).where(File.path.in_(normalized_paths))
        return list(self.session.execute(stmt).scalars())

    # ========== 查询缓存优化 ==========

    def list_tags_cached(self, root: str | None = None, ttl: int = 300) -> list[Tag]:
        """获取标签列表（带缓存）

        Args:
            root: 可选的工作目录路径
            ttl: 缓存过期时间（秒），默认5分钟

        Returns:
            标签列表
        """
        cache = get_query_cache()
        cache_key = f"tags:list:{root or 'all'}"

        # 尝试从缓存获取
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

        # 从数据库获取
        tags = self.list_tags(root)

        # 缓存结果
        cache.set(cache_key, tags, ttl)
        return tags

    def set_folder_cover(
        self, folder_path: str, cover_path: str, workspace: str | None = None
    ) -> None:
        """设置（或更新）目录的自定义封面

        Args:
            folder_path: 目录路径（POSIX 形式）
            cover_path: 作为封面的图片/视频路径（POSIX 形式）
            workspace: 所属工作区根路径，便于按工作区清理
        """
        stmt = sqlite_insert(FolderCover).values(
            folder_path=folder_path,
            cover_path=cover_path,
            workspace=workspace,
            updated_at=datetime.utcnow(),
        )
        # 主键冲突时更新封面路径（UPSERT）
        stmt = stmt.on_conflict_do_update(
            index_elements=[FolderCover.folder_path],
            set_={
                "cover_path": cover_path,
                "workspace": workspace,
                "updated_at": datetime.utcnow(),
            },
        )
        self.session.execute(stmt)
        self.session.commit()

    def clear_folder_cover(self, folder_path: str) -> None:
        """清除目录的自定义封面（恢复为自动九宫格）

        Args:
            folder_path: 目录路径（POSIX 形式）
        """
        self.session.execute(
            delete(FolderCover).where(FolderCover.folder_path == folder_path)
        )
        self.session.commit()

    def get_folder_covers(self, folder_paths: Iterable[str]) -> dict[str, str]:
        """批量获取多个目录的自定义封面路径

        Args:
            folder_paths: 目录路径列表（POSIX 形式）

        Returns:
            {目录路径: 封面路径} 映射；未设置封面的目录不在结果中
        """
        paths = list(folder_paths)
        if not paths:
            return {}
        rows = self.session.execute(
            select(FolderCover.folder_path, FolderCover.cover_path).where(
                FolderCover.folder_path.in_(paths)
            )
        ).all()
        return {fp: cp for fp, cp in rows}

    def get_folder_tree_cached(self, root: str, ttl: int = 300) -> dict:
        """获取文件夹树（带缓存）

        Args:
            root: 根目录路径
            ttl: 缓存过期时间（秒），默认5分钟

        Returns:
            文件夹树数据字典
        """
        cache = get_query_cache()
        cache_key = f"folder:tree:{root}"

        # 尝试从缓存获取
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

        # 构建文件夹树
        from ..api.routes import _build_folder_tree
        folders, root_file_count = _build_folder_tree(root, self)

        # 计算总文件夹数
        def count_folders(nodes) -> int:
            count = len(nodes)
            for node in nodes:
                count += count_folders(node.children)
            return count

        result = {
            "root_path": root,
            "folders": folders,
            "total_folders": count_folders(folders),
            "root_file_count": root_file_count,
        }

        # 缓存结果
        cache.set(cache_key, result, ttl)
        return result

    def invalidate_tags_cache(self, root: str | None = None) -> None:
        """使标签列表缓存失效"""
        cache = get_query_cache()
        if root:
            cache.invalidate(f"tags:list:{root}")
        else:
            cache.invalidate_pattern("tags:list:")

    def invalidate_folder_cache(self, root: str | None = None) -> None:
        """使文件夹树缓存失效"""
        cache = get_query_cache()
        if root:
            cache.invalidate(f"folder:tree:{root}")
        else:
            cache.invalidate_pattern("folder:tree:")

    def clear_all_caches(self) -> None:
        """清除所有缓存"""
        self.clear_search_cache()
        get_query_cache().clear()

    # ========== 游标分页查询 ==========

    def search_with_cursor(
        self,
        query: SearchQuery,
        cursor: str | None = None,
        page_size: int = 50,
    ) -> CursorPage[SearchResult]:
        """使用游标分页搜索文件

        适用于大数据量场景，避免 OFFSET 分页的性能问题。
        不支持媒体库的 title、year 排序键（游标只认 files 表的列），
        传入时按名称排序；需要这两种排序请用 search_with_offset。

        Args:
            query: 搜索查询
            cursor: 游标字符串，None表示第一页
            page_size: 每页大小

        Returns:
            CursorPage 分页结果
        """
        stmt = self._search_statement(query)

        # 确定排序字段
        sort_column = SORT_COLUMNS.get(query.sort_by, File.name)
        # 文本列启用自然排序 collation，与 order/游标比较保持一致
        collation = NATURAL_COLLATION if sort_column in (File.name, File.type) else None

        # 使用游标分页
        def mapper(row) -> SearchResult:
            return SearchResult(
                file_id=int(row.id),
                path=str(row.path),
                name=str(row.name),
                type=str(row.type),
            )

        return paginate_with_cursor(
            query=stmt,
            sort_by=sort_column,
            cursor=cursor,
            page_size=page_size,
            sort_desc=query.sort_desc,
            mapper=mapper,
            collation=collation,
        )

    def _cached_count(self, kind: str, key: str, compute: Callable[[], T]) -> T:
        """按数据版本号缓存一个计数类查询的结果（也用于封面拼图与当页文件 ID）。

        版本号在执行查询之前读取并放进键里：查询期间有写入提交时，结果按旧版本号
        存入，之后不会再被取到（见 core.query_cache.data_generation）。会话里有未提交
        的写入时既不读也不写缓存：这时查到的数据别的会话看不到，缓存里的结果又不含
        这些写入。

        Args:
            kind: 缓存类别，如 search、tag-groups
            key: 条件键
            compute: 缓存没有命中时执行的查询，返回值不能是 None，且不应再被修改

        Returns:
            查询结果
        """
        if has_pending_writes(self.session):
            return compute()
        generation = data_generation()
        cache_key = _count_cache_key(generation, kind, key)
        found = get_query_cache().get(cache_key)
        if found is not None:
            return found
        value = compute()
        _store_count(cache_key, generation, value)
        return value

    def count_search(self, query: SearchQuery) -> int:
        """计算搜索结果总数（纯 COUNT SQL，不加载任何行数据）

        排序不影响总数，计数前先去掉，免得为按片名排序多连一次 media_meta。
        结果按数据版本号缓存：翻页、媒体库的取值墙与计数反复取同一条件的总数时
        不再重查，任何写入之后自动重新计算。

        Args:
            query: 搜索条件

        Returns:
            满足条件的文件数
        """
        counting = replace(query, sort_by=None, sort_desc=False)

        def compute() -> int:
            """执行计数查询。"""
            ids = self._search_statement(counting).with_only_columns(File.id).subquery()
            return int(self.session.execute(select(func.count()).select_from(ids)).scalar() or 0)

        return self._cached_count("search", _count_key(query), compute)

    def search_with_offset(
        self,
        query: SearchQuery,
        offset: int = 0,
        limit: int = 50,
    ) -> OffsetPage[SearchResult]:
        """使用 OFFSET 分页搜索文件

        适用于小数据量场景（< 10000条记录）。

        Args:
            query: 搜索查询
            offset: 偏移量
            limit: 每页大小

        Returns:
            OffsetPage 分页结果
        """
        rows = self.search_page_files(query, offset=offset, limit=limit)
        items = [
            SearchResult(
                file_id=int(row.id),
                path=str(row.path),
                name=str(row.name),
                type=str(row.type),
            )
            for row in rows
        ]
        return OffsetPage(items=items, offset=offset, limit=limit, total=None, has_more=False)

    def search_page_files(self, query: SearchQuery, offset: int = 0, limit: int = 50) -> list[File]:
        """按 OFFSET 分页取一页文件行对象，顺序即排序结果。

        与 search_with_offset 同一条 SQL；需要文件完整字段的调用方直接用这里的行对象，
        不必再按 ID 查一遍。不预加载 tags 关系。

        当页的文件 ID 与计数一样按「完整条件（含排序）+ 偏移 + 条数 + 数据版本号」缓存：
        重复请求同一页时只按主键取回这些文件行，省去筛选与自然排序；任何写入之后
        重新计算。每页条数超过 PAGE_CACHE_MAX_LIMIT 时不缓存。

        Args:
            query: 搜索查询
            offset: 偏移量
            limit: 每页大小

        Returns:
            文件行对象列表
        """

        def page_statement():
            """完整的分页查询：排序字段白名单及稳定的同值次序。"""
            stmt = self._search_statement(query)
            stmt = stmt.order_by(*file_order(query.sort_by, query.sort_desc, with_media=True))
            # 直接用 SQLAlchemy 2.x execute 分页，避免旧版 Query.count() 兼容问题
            return stmt.offset(offset).limit(limit)

        if limit > PAGE_CACHE_MAX_LIMIT:
            return list(self.session.execute(page_statement()).scalars())

        loaded: list[File] = []

        def compute() -> array:
            """执行分页查询并留下行对象，返回当页文件 ID。"""
            loaded.extend(self.session.execute(page_statement()).scalars())
            return array("q", (int(file.id) for file in loaded))

        # repr 覆盖 SearchQuery 的全部字段（含排序），与计数的条件键不同
        page_ids = self._cached_count("page", f"{int(offset)}:{int(limit)}:{query!r}", compute)
        if loaded or not page_ids:
            return loaded
        # 命中缓存：按主键取回文件行，排回缓存里的次序
        by_id = {int(file.id): file for file in self.get_files_by_ids(page_ids, with_tags=False)}
        return [by_id[file_id] for file_id in page_ids if file_id in by_id]

    def search_optimized(
        self,
        query: SearchQuery,
        offset: int = 0,
        limit: int = 50,
        cursor: str | None = None,
    ) -> CursorPage[SearchResult] | OffsetPage[SearchResult]:
        """优化的搜索方法 - 自动选择分页策略

        根据预估数据量自动选择游标分页或 OFFSET 分页。

        Args:
            query: 搜索查询
            offset: 偏移量（OFFSET分页使用）
            limit: 每页大小
            cursor: 游标字符串（游标分页使用）

        Returns:
            分页结果（CursorPage 或 OffsetPage）
        """
        # 如果提供了游标，使用游标分页
        if cursor is not None:
            return self.search_with_cursor(query, cursor, limit)

        # 预估数据量
        estimated_count = self._estimate_search_count(query)

        # 大数据量使用游标分页
        if estimated_count > CURSOR_PAGINATION_THRESHOLD or offset > 1000:
            # OFFSET 较大时也使用游标分页
            return self.search_with_cursor(query, None, limit)

        # 小数据量使用 OFFSET 分页
        return self.search_with_offset(query, offset, limit)

    def _estimate_search_count(self, query: SearchQuery) -> int:
        """预估搜索结果数量"""
        stmt = select(func.count(File.id))

        # 应用相同的过滤条件
        if query.text:
            term = f"%{query.text}%"
            stmt = stmt.where(File.name.ilike(term))

        if query.root:
            root_posix = Path(query.root).as_posix()
            stmt = stmt.where(path_prefix(File.path, root_posix))

        if query.types:
            stmt = stmt.where(File.type.in_(query.types))

        if query.tags:
            stmt = stmt.join(FileTag, FileTag.file_id == File.id).join(
                Tag, Tag.id == FileTag.tag_id
            )
            stmt = stmt.where(Tag.id.in_(query.tags))

        return self.session.execute(stmt).scalar() or 0

    # ========== 媒体库 ==========

    def list_media_libraries(self) -> list[MediaLibrary]:
        """列出全部媒体库，按侧栏顺序排列。

        媒体库不属于任何工作区，侧栏里只有一份清单。

        Returns:
            媒体库列表，按 position、id 升序
        """
        stmt = select(MediaLibrary).order_by(MediaLibrary.position.asc(), MediaLibrary.id.asc())
        return list(self.session.execute(stmt).scalars())

    def get_media_library(self, library_id: int) -> MediaLibrary | None:
        """按 ID 获取媒体库。

        Args:
            library_id: 媒体库 ID

        Returns:
            媒体库对象，不存在时为 None
        """
        return self.session.get(MediaLibrary, library_id)

    def get_library_facets_map(self, library_ids: Iterable[int]) -> dict[int, list[int]]:
        """批量读取媒体库的维度列表。

        Args:
            library_ids: 媒体库 ID 列表

        Returns:
            {媒体库 ID: [维度标签 ID，按维度条上的顺序]}；没有维度的库对应空列表
        """
        ids = [int(library_id) for library_id in library_ids]
        result: dict[int, list[int]] = {library_id: [] for library_id in ids}
        if not ids:
            return result
        rows = self.session.execute(
            select(MediaLibraryFacet.library_id, MediaLibraryFacet.tag_id)
            .where(MediaLibraryFacet.library_id.in_(ids))
            .order_by(MediaLibraryFacet.library_id, MediaLibraryFacet.position, MediaLibraryFacet.tag_id)
        ).all()
        for library_id, tag_id in rows:
            result[int(library_id)].append(int(tag_id))
        return result

    def get_library_roots_map(self, library_ids: Iterable[int]) -> dict[int, list[str]]:
        """批量读取媒体库的范围目录。

        Args:
            library_ids: 媒体库 ID 列表

        Returns:
            {媒体库 ID: [范围目录（POSIX 形式），按设置里的顺序]}；没有范围的库对应空列表
        """
        ids = [int(library_id) for library_id in library_ids]
        result: dict[int, list[str]] = {library_id: [] for library_id in ids}
        if not ids:
            return result
        rows = self.session.execute(
            select(MediaLibraryRoot.library_id, MediaLibraryRoot.path)
            .where(MediaLibraryRoot.library_id.in_(ids))
            .order_by(MediaLibraryRoot.library_id, MediaLibraryRoot.position, MediaLibraryRoot.path)
        ).all()
        for library_id, path in rows:
            result[int(library_id)].append(str(path))
        return result

    def validate_library_facets(self, facet_ids: Iterable[int]) -> None:
        """校验一组标签都能当媒体库的维度。

        媒体库可以跨工作区，所以维度必须是全局标签（workspace 为空）。

        Args:
            facet_ids: 待校验的标签 ID

        Raises:
            ValueError: 标签不存在、不是顶级标签、没有被设为浏览维度，或不是全局标签
        """
        ids = list(dict.fromkeys(int(facet_id) for facet_id in facet_ids))
        if not ids:
            return
        tags = {int(tag.id): tag for tag in self.get_tags_by_ids(ids)}
        for facet_id in ids:
            tag = tags.get(facet_id)
            if tag is None:
                raise ValueError("维度标签不存在")
            if tag.parent_id is not None or not tag.facet_kind:
                raise ValueError(f"「{tag.name}」不是浏览维度")
            if tag.workspace is not None:
                raise ValueError(f"「{tag.name}」只属于一个工作区，不能当媒体库的维度")

    def _replace_library_facets(self, library_id: int, facet_ids: Iterable[int]) -> None:
        """整体替换媒体库的维度列表，顺序即列表下标。

        Args:
            library_id: 媒体库 ID
            facet_ids: 新的维度标签 ID，按显示顺序排列；重复的只保留第一次出现
        """
        self.session.execute(delete(MediaLibraryFacet).where(MediaLibraryFacet.library_id == library_id))
        rows = [
            {"library_id": library_id, "tag_id": tag_id, "position": index}
            for index, tag_id in enumerate(dict.fromkeys(int(facet_id) for facet_id in facet_ids))
        ]
        if rows:
            self.session.execute(insert(MediaLibraryFacet), rows)

    def _replace_library_roots(self, library_id: int, roots: Iterable[str]) -> None:
        """整体替换媒体库的范围目录，顺序即列表下标。

        Args:
            library_id: 媒体库 ID
            roots: 新的范围目录；转成 POSIX 形式，重复的只保留第一次出现
        """
        self.session.execute(delete(MediaLibraryRoot).where(MediaLibraryRoot.library_id == library_id))
        rows = [
            {"library_id": library_id, "path": path, "position": index}
            for index, path in enumerate(dict.fromkeys(Path(root).as_posix() for root in roots))
        ]
        if rows:
            self.session.execute(insert(MediaLibraryRoot), rows)

    def _rewrite_library_roots(self, rewrite: Callable[[str], str | None]) -> list[int]:
        """按给定规则逐条改写全部媒体库的范围目录，只落盘确实变了的库。

        范围表很小（每库最多 MAX_LIBRARY_ROOTS 条），整表读出后在 Python 里判断，
        路径比较走 is_within（大小写不敏感的平台上同一目录的不同写法也认得出）。
        改写后同库的范围可能重合或互相包含，按 outermost_roots 重新整理；
        范围删空的库保留、范围为空。不提交事务，由接口层负责。

        Args:
            rewrite: 输入一条范围目录，返回改写后的路径；返回 None 表示去掉这条，
                原样返回表示不动

        Returns:
            范围发生变化的媒体库 ID，升序
        """
        rows = self.session.execute(
            select(MediaLibraryRoot.library_id, MediaLibraryRoot.path)
            .order_by(MediaLibraryRoot.library_id, MediaLibraryRoot.position, MediaLibraryRoot.path)
        ).all()
        roots_by_library: dict[int, list[str]] = {}
        for library_id, path in rows:
            roots_by_library.setdefault(int(library_id), []).append(str(path))
        changed: list[int] = []
        for library_id, roots in roots_by_library.items():
            rewritten = [rewrite(root) for root in roots]
            # 没受影响的库不动，也不顺手重排
            if rewritten == roots:
                continue
            self._replace_library_roots(
                library_id, outermost_roots([root for root in rewritten if root is not None])
            )
            changed.append(library_id)
        return changed

    def relocate_library_roots(self, source: str | Path, destination: str | Path) -> list[int]:
        """目录被移动或改名后，让等于它或在它之下的媒体库范围目录跟到新位置。

        它之外的范围、包住它的上级范围都不动。前缀替换与 move_folder 改写文件路径的
        做法一致；范围与源路径的写法对不上时原样不动，不写出拼错的路径。改写后与同库
        别的范围重合或被包住的并进外层。不提交事务，由接口层负责。

        Args:
            source: 移动前的目录
            destination: 移动后的实际路径（重名时是带序号的那个）

        Returns:
            范围发生变化的媒体库 ID，升序
        """
        source_posix = Path(source).as_posix().rstrip("/")
        destination_posix = Path(destination).as_posix().rstrip("/")

        def rewrite(root: str) -> str:
            """把落在源目录里的一条范围换成新前缀，其余原样返回。"""
            # 判断用原始的 source：盘符根去尾斜杠后的「D:」在 abspath 下会被当成该盘的当前目录
            if not is_within(root, source):
                return root
            stripped = root.rstrip("/")
            head, suffix = stripped[:len(source_posix)], stripped[len(source_posix):]
            # 规范化后相同但原始写法长度对不上（源路径尾部多了点或空格之类）：切出的后缀不在
            # 目录边界上，或切下的前缀并不是源目录——宁可不动，也不写出拼错的路径
            if (suffix and not suffix.startswith("/")) or normalized_path(head + "/") != normalized_path(source):
                return root
            return destination_posix + suffix

        return self._rewrite_library_roots(rewrite)

    def drop_library_roots_within(self, folder: str | Path) -> list[int]:
        """目录被删除后，去掉等于它或在它之下的媒体库范围目录。

        媒体库本身保留；范围删空的库查不到任何文件，等用户重新选范围。
        不提交事务，由接口层负责。

        Args:
            folder: 被删除的目录

        Returns:
            范围发生变化的媒体库 ID，升序
        """
        return self._rewrite_library_roots(lambda root: None if is_within(root, folder) else root)

    def create_media_library(
        self,
        name: str,
        roots: Iterable[str],
        card_style: str,
        media_types: Iterable[str],
        icon: str | None,
        facet_ids: Iterable[int],
    ) -> MediaLibrary:
        """新建媒体库，排在全部媒体库之后。

        不做输入校验，由接口层负责。不提交事务。

        Args:
            name: 名称
            roots: 范围目录，可以分属不同的工作区
            card_style: 卡片样式，poster、frame、portrait、landscape、square 之一
            media_types: 收录的文件类型
            icon: 图标，可为空
            facet_ids: 维度标签 ID，按显示顺序排列

        Returns:
            已落盘、带 id 的媒体库对象
        """
        last = self.session.execute(select(func.max(MediaLibrary.position))).scalar()
        library = MediaLibrary(
            name=name,
            card_style=card_style,
            media_types=",".join(media_types),
            icon=icon,
            position=0 if last is None else int(last) + 1,
        )
        self.session.add(library)
        self.session.flush()
        self._replace_library_roots(int(library.id), roots)
        self._replace_library_facets(int(library.id), facet_ids)
        return library

    def update_media_library(
        self,
        library_id: int,
        fields: Mapping[str, Any],
        facet_ids: Iterable[int] | None = None,
        roots: Iterable[str] | None = None,
    ) -> MediaLibrary | None:
        """修改媒体库。

        不做输入校验，由接口层负责。不提交事务。

        Args:
            library_id: 媒体库 ID
            fields: 要修改的字段，只认 name、card_style、media_types、icon、position；
                media_types 传类型列表
            facet_ids: 不为 None 时整体替换维度列表（空列表表示清空）
            roots: 不为 None 时整体替换范围目录

        Returns:
            修改后的媒体库对象，不存在时为 None
        """
        library = self.get_media_library(library_id)
        if library is None:
            return None
        for key in ("name", "card_style", "icon", "position"):
            if key in fields:
                setattr(library, key, fields[key])
        if "media_types" in fields:
            library.media_types = ",".join(fields["media_types"])
        if roots is not None:
            self._replace_library_roots(library_id, roots)
        if facet_ids is not None:
            self._replace_library_facets(library_id, facet_ids)
            library.changed_at = time.time()
        self.session.flush()
        return library

    def _classify_library_facets(self, library_id: int) -> tuple[list[int], dict[int, list[int]]]:
        """把媒体库的维度分成独占与共用两类。只读。

        独占维度是没有被别的媒体库引用的维度，共用维度是还有别的媒体库引用的维度。
        关联表里指向的标签如果已经不是维度（不是顶级标签，或 facet_kind 为空），
        两类都不算：它是普通标签，删库时不动。

        Args:
            library_id: 媒体库 ID

        Returns:
            (独占维度 ID 列表, {共用维度 ID: 还引用它的其他媒体库 ID，升序})，两者都按
            维度在库里的顺序；库不存在或没有维度时两者都为空
        """
        library_id = int(library_id)
        facet_ids = self.get_library_facets_map([library_id])[library_id]
        if not facet_ids:
            return [], {}
        others: dict[int, list[int]] = {}
        for tag_id, other_id in self.session.execute(
            select(MediaLibraryFacet.tag_id, MediaLibraryFacet.library_id)
            .where(MediaLibraryFacet.library_id != library_id, MediaLibraryFacet.tag_id.in_(facet_ids))
            .order_by(MediaLibraryFacet.library_id)
        ).all():
            others.setdefault(int(tag_id), []).append(int(other_id))
        facets = set(self.session.execute(
            select(Tag.id).where(
                Tag.id.in_(facet_ids),
                Tag.parent_id.is_(None), Tag.facet_kind.is_not(None), Tag.facet_kind != "",
            )
        ).scalars())
        exclusive = [facet_id for facet_id in facet_ids if facet_id in facets and facet_id not in others]
        shared = {facet_id: others[facet_id] for facet_id in facet_ids if facet_id in facets and facet_id in others}
        return exclusive, shared

    def get_exclusive_library_facets(self, library_id: int) -> list[int]:
        """只有这个媒体库在用的维度：它的维度里，没有被别的媒体库引用的那些。只读。

        删除媒体库时这些维度连同下面的标签一并删除（见 plan_media_library_deletion）。
        关联表里指向的标签如果已经不是维度（不是顶级标签，或 facet_kind 为空），
        不算在内：它是普通标签，不随库删除。

        Args:
            library_id: 媒体库 ID

        Returns:
            维度标签 ID，按它们在库里的维度顺序；库不存在或没有独占维度时为空列表
        """
        return self._classify_library_facets(library_id)[0]

    def _library_scope_queries(self, library_ids: Iterable[int]) -> dict[int, SearchQuery]:
        """把媒体库的范围写成搜索条件。只读。

        范围是范围目录（含子目录）之内、类型属于库收录的文件类型的文件，与媒体库视图
        列出条目时的范围一致（见 api.library._library_query）。范围目录为空的库查不到文件。

        Args:
            library_ids: 媒体库 ID

        Returns:
            {媒体库 ID: 搜索条件}；不存在的库不在结果里
        """
        ids = list(dict.fromkeys(int(library_id) for library_id in library_ids))
        if not ids:
            return {}
        types = {
            int(library_id): media_types
            for library_id, media_types in self.session.execute(
                select(MediaLibrary.id, MediaLibrary.media_types).where(MediaLibrary.id.in_(ids))
            ).all()
        }
        roots = self.get_library_roots_map(list(types))
        return {
            library_id: SearchQuery(roots=tuple(roots[library_id]), types=split_media_types(media_types))
            for library_id, media_types in types.items()
        }

    def _plan_shared_facet(
        self, facet_id: int, scope: SearchQuery, kept_scopes: list[SearchQuery]
    ) -> tuple[dict[int, list[int]], list[list[int]]]:
        """删除一个媒体库时，算出它与别的库共用的一个维度上要解除的关联和要删的取值。只读。

        维度子树（维度本身及全部后代）上的关联，文件在被删库的范围内、且不在任何一个
        仍引用这个维度的其他库的范围内时解除。取值（维度的直接子标签）的整棵子树因此
        失去了至少一条关联、且之后一条关联都不剩时，连同子树一并删除；本来就没有关联的
        取值不动。

        Args:
            facet_id: 共用维度 ID
            scope: 被删媒体库的范围
            kept_scopes: 仍引用这个维度的其他媒体库的范围

        Returns:
            (要解除的关联 {标签 ID: [文件 ID，升序]},
            要删除的取值子树，每项是 [取值 ID, 它的后代 ID 升序...]，按取值 ID 升序)
        """
        facet_id = int(facet_id)
        in_subtree = or_(FileTag.tag_id == facet_id, FileTag.tag_id.in_(self._descendant_ids_select(facet_id)))
        stmt = select(FileTag.tag_id, FileTag.file_id).where(
            in_subtree, FileTag.file_id.in_(self._scope_ids_select(scope, "deleting_scope"))
        )
        for index, kept in enumerate(kept_scopes):
            stmt = stmt.where(FileTag.file_id.not_in(self._scope_ids_select(kept, f"kept_scope_{index}")))
        removed: dict[int, list[int]] = {}
        for tag_id, file_id in self.session.execute(stmt.order_by(FileTag.tag_id, FileTag.file_id)).all():
            removed.setdefault(int(tag_id), []).append(int(file_id))
        if not removed:
            return removed, []

        # 把维度下的每个标签归到它所在的取值（维度的直接子标签）；历史数据里取值下面
        # 还可能有子标签，沿父标签往上找。层级里有环时找不到取值，不归入任何取值
        parents = {
            int(tag_id): (None if parent_id is None else int(parent_id))
            for tag_id, parent_id in self.session.execute(
                select(Tag.id, Tag.parent_id).where(Tag.id.in_(self._descendant_ids_select(facet_id)))
            ).all()
        }

        def value_of(tag_id: int) -> int | None:
            """标签所在的取值 ID；找不到时为 None。"""
            current, visited = tag_id, set()
            while current in parents and current not in visited:
                parent_id = parents[current]
                if parent_id == facet_id:
                    return current
                visited.add(current)
                current = parent_id
            return None

        members: dict[int, list[int]] = {}
        for tag_id in sorted(parents):
            value_id = value_of(tag_id) if tag_id != facet_id else None
            if value_id is not None:
                members.setdefault(value_id, []).append(tag_id)

        totals = {
            int(tag_id): int(count)
            for tag_id, count in self.session.execute(
                select(FileTag.tag_id, func.count())
                .where(FileTag.tag_id.in_(self._descendant_ids_select(facet_id)))
                .group_by(FileTag.tag_id)
            ).all()
        }
        cleared: list[list[int]] = []
        for value_id in sorted(members):
            subtree = [value_id, *(tag_id for tag_id in members[value_id] if tag_id != value_id)]
            lost = sum(len(removed.get(tag_id, ())) for tag_id in subtree)
            if lost and sum(totals.get(tag_id, 0) for tag_id in subtree) == lost:
                cleared.append(subtree)
        return removed, cleared

    def plan_media_library_deletion(self, library_id: int) -> LibraryDeletionPlan | None:
        """算出删除媒体库会删掉哪些标签、解除哪些文件关联。只读，不改任何数据。

        规则：

        - 只有这个库在用的维度（get_exclusive_library_facets）连同全部后代标签
          （取值，含历史数据里取值下面的子标签）一并删除，这些标签的文件关联全部删除，
          不论文件在不在这个库的范围里；
        - 与别的媒体库共用的维度本身保留。它的子树（维度本身及全部后代）上，文件在这个
          库的范围内、且不在任何一个仍引用该维度的其他库的范围内的关联解除。范围指
          范围目录（含子目录）之内、类型属于库收录的文件类型；
        - 共用维度下的取值，整棵子树因此失去了至少一条关联、且之后一条关联都不剩时，
          连同子树一并删除（它只服务于被删的库）；本来就没有关联的取值不动。

        删除（delete_media_library）与删除前的预览都用这份计划，两边结果一致。
        会话关闭了 autoflush，有挂起修改的调用方先 flush。

        Args:
            library_id: 媒体库 ID

        Returns:
            删除计划；媒体库不存在返回 None
        """
        library_id = int(library_id)
        if self.get_media_library(library_id) is None:
            return None
        exclusive, shared = self._classify_library_facets(library_id)

        tag_ids = list(exclusive)
        seen = set(exclusive)
        value_counts: list[int] = []
        for facet_id in exclusive:
            descendants = sorted(
                int(tag_id) for tag_id in self.session.execute(self._descendant_ids_select(facet_id)).scalars()
            )
            added = [tag_id for tag_id in descendants if tag_id not in seen]
            seen.update(added)
            tag_ids.extend(added)
            value_counts.append(len(added))

        unlinks: list[tuple[int, tuple[int, ...]]] = []
        cleared_values: list[int] = []
        unlinked: set[int] = set()
        if shared:
            scopes = self._library_scope_queries(
                [library_id, *(other_id for other_ids in shared.values() for other_id in other_ids)]
            )
            for facet_id, other_ids in shared.items():
                removed, cleared = self._plan_shared_facet(
                    facet_id, scopes[library_id], [scopes[other_id] for other_id in other_ids if other_id in scopes]
                )
                for tag_id in sorted(removed):
                    unlinks.append((tag_id, tuple(removed[tag_id])))
                    unlinked.update(removed[tag_id])
                for subtree in cleared:
                    cleared_values.append(subtree[0])
                    added = [tag_id for tag_id in subtree if tag_id not in seen]
                    seen.update(added)
                    tag_ids.extend(added)

        # 删掉的标签带走的关联（被清空的共用取值上的关联已在 unlinks 里，同一文件只计一次）
        for start in range(0, len(tag_ids), DEFAULT_BATCH_SIZE):
            chunk = tag_ids[start:start + DEFAULT_BATCH_SIZE]
            unlinked.update(
                int(file_id) for file_id in self.session.execute(
                    select(FileTag.file_id).where(FileTag.tag_id.in_(chunk)).distinct()
                ).scalars()
            )

        return LibraryDeletionPlan(
            library_id=library_id,
            facet_ids=tuple(exclusive),
            facet_value_counts=tuple(value_counts),
            kept_facet_ids=tuple(shared),
            cleared_value_ids=tuple(cleared_values),
            tag_ids=tuple(tag_ids),
            unlinks=tuple(unlinks),
            unlinked_files=len(unlinked),
        )

    def delete_media_library(
        self, library_id: int, batch_size: int = DEFAULT_BATCH_SIZE
    ) -> LibraryDeletion | None:
        """删除媒体库，连同只有它在用的维度，并解除共用维度上只属于它的文件关联。

        先在写锁下算出删除计划（plan_media_library_deletion），再照计划执行：

        - 删除库本身、它的范围目录、它与维度的关联；
        - 删除只有这个库在用的维度及其全部后代，以及这些标签的全部文件关联；
        - 解除共用维度子树上「在这个库范围内、不在其他引用该维度的库范围内」的文件关联，
          并删除因此失去全部关联的取值子树。

        与别的媒体库共用的维度本身、其他库范围内的关联、普通标签、文件本身都不动。
        不提交事务，由调用方统一 commit 或 rollback。

        Args:
            library_id: 媒体库 ID
            batch_size: 每条语句里标签 ID（或文件 ID）的个数上限

        Returns:
            删除结果（什么标签都没删时 tag_ids 为空）；媒体库不存在返回 None
        """
        # 会话关闭了 autoflush：先落盘挂起的修改
        self.session.flush()
        library = self.get_media_library(library_id)
        if library is None:
            return None
        library_id = int(library_id)

        # 第一条就是写语句（把排序位置原样写回）：事务与写锁从这里开始，后面计划里读到的
        # 范围、维度归属与文件关联不会在删除途中被别的连接改掉。没改到行说明库已被删掉
        touched = self.session.execute(
            update(MediaLibrary)
            .where(MediaLibrary.id == library_id)
            .values(position=MediaLibrary.position)
            .execution_options(synchronize_session=False)
        )
        if not touched.rowcount:
            return None

        # 计划要读本库的范围与别的库对维度的引用，必须在删掉本库的这些行之前算
        plan = self.plan_media_library_deletion(library_id)
        if plan is None:
            return None

        self.session.execute(delete(MediaLibraryRoot).where(MediaLibraryRoot.library_id == library_id))
        self.session.execute(delete(MediaLibraryFacet).where(MediaLibraryFacet.library_id == library_id))
        self.session.delete(library)
        self.session.flush()

        # 共用维度子树上只属于这个库的关联：按标签逐个、文件分批解除
        for tag_id, file_ids in plan.unlinks:
            for start in range(0, len(file_ids), batch_size):
                self.session.execute(
                    delete(FileTag)
                    .where(FileTag.tag_id == tag_id, FileTag.file_id.in_(file_ids[start:start + batch_size]))
                    .execution_options(synchronize_session=False)
                )

        # 维度带着子标签，不走 session.delete（ORM 会逐个加载并改写子标签）。
        # 父子跨批时父标签先删，子标签的 parent_id 被外键置空，仍按 id 在后一批删除
        tag_ids = list(plan.tag_ids)
        for start in range(0, len(tag_ids), batch_size):
            chunk = tag_ids[start:start + batch_size]
            self.session.execute(
                delete(FileTag).where(FileTag.tag_id.in_(chunk)).execution_options(synchronize_session=False)
            )
            # 带 fetch：会话里已加载的 Tag 对象一并移除，之后 session.get 才会返回 None
            self.session.execute(
                delete(Tag).where(Tag.id.in_(chunk)).execution_options(synchronize_session="fetch")
            )

        if tag_ids or plan.unlinks:
            self.session.flush()
            # 丢掉已加载的 tag.files、file.tags、tag.children 旧集合
            self.session.expire_all()
            self.clear_search_cache()
        return LibraryDeletion(
            facet_ids=plan.facet_ids, tag_ids=plan.tag_ids, unlinked_files=plan.unlinked_files
        )

    # ========== 媒体库：分面查询 ==========

    def _scope_ids_select(self, base_query: SearchQuery, name: str):
        """把搜索条件收成「范围内文件 id」的查询，供分面统计限定范围。

        包成具名子查询是为了隔离作用域：外层语句自己也用到 files 表时，
        里面的 files 不会被当成对外层的引用。

        Args:
            base_query: 限定范围的搜索条件；排序方式不影响范围，会被忽略
            name: 子查询别名，同一条语句内要唯一

        Returns:
            只有一列 id 的 select 语句
        """
        return select(self._scope_subquery(base_query, name).c.id)

    def _scope_subquery(self, base_query: SearchQuery, name: str):
        """把搜索条件收成只有一列 id 的具名子查询，可以放在 FROM 里驱动连接。

        Args:
            base_query: 限定范围的搜索条件；排序方式不影响范围，会被忽略
            name: 子查询别名，同一条语句内要唯一

        Returns:
            只有一列 id 的子查询
        """
        scope = replace(base_query, sort_by=None, sort_desc=False)
        return self._search_statement(scope).with_only_columns(File.id).subquery(name)

    def facet_value_counts(
        self, facet_ids: Iterable[int], base_query: SearchQuery
    ) -> dict[int, dict[int, int]]:
        """统计各维度下每个取值在给定范围内的文件数。

        取值是维度的直接子标签；带着取值的任意后代标签的文件也计入该取值，
        同一文件同时带取值与其后代时只计一次。

        结果按「维度、范围条件、数据版本号」逐个维度缓存（RISK-003），任何写入之后
        自动重新计算；缓存没有命中的维度一起查，取值下面没有更深层级的维度一条 SQL、
        有更深层级的维度另一条 SQL。

        Args:
            facet_ids: 维度标签 ID
            base_query: 限定文件范围的搜索条件

        Returns:
            {维度 ID: {取值 ID: 文件数}}，只含文件数大于 0 的取值；
            每个传入的维度都有键。每次返回新的字典，调用方可以修改
        """
        ids = list(dict.fromkeys(int(facet_id) for facet_id in facet_ids))
        result: dict[int, dict[int, int]] = {facet_id: {} for facet_id in ids}
        if not ids:
            return result

        # 每个维度单独缓存：取值墙只要一个维度，计数接口要全部维度，两边互相复用。
        # 版本号在查询之前读取，理由同 _cached_count
        use_cache = not has_pending_writes(self.session)
        generation = data_generation()
        scope_key = _count_key(base_query)
        keys = {facet_id: _count_cache_key(generation, "facet", f"{facet_id}:{scope_key}") for facet_id in ids}
        missing = []
        cache = get_query_cache()
        for facet_id in ids:
            packed = cache.get(keys[facet_id]) if use_cache else None
            if packed is None:
                missing.append(facet_id)
            else:
                result[facet_id] = _unpack_counts(packed)
        if not missing:
            return result

        computed = self._compute_facet_value_counts(missing, base_query)
        for facet_id in missing:
            result[facet_id] = computed[facet_id]
            if use_cache:
                _store_count(keys[facet_id], generation, _pack_counts(computed[facet_id]))
        return result

    def _compute_facet_value_counts(
        self, facet_ids: list[int], base_query: SearchQuery
    ) -> dict[int, dict[int, int]]:
        """执行分面计数查询，不经缓存。说明见 facet_value_counts。

        取值下面没有更深层级的维度（常见情形）直接按 tag_id 计数：file_tags 的主键是
        (file_id, tag_id)，一个文件对一个取值只有一条关联，不必去重。其余维度用递归
        CTE 把后代标签归到取值上，再按文件去重。范围大小决定统计方向，
        见 FACET_SCAN_BY_FILE_MAX。

        Args:
            facet_ids: 去重后的维度标签 ID，非空
            base_query: 限定文件范围的搜索条件

        Returns:
            {维度 ID: {取值 ID: 文件数}}，每个传入的维度都有键
        """
        result: dict[int, dict[int, int]] = {facet_id: {} for facet_id in facet_ids}
        by_file = self.count_search(base_query) <= FACET_SCAN_BY_FILE_MAX

        value = aliased(Tag)
        child = aliased(Tag)
        deep = set(self.session.execute(
            select(value.parent_id)
            .join(child, child.parent_id == value.id)
            .where(value.parent_id.in_(facet_ids))
            .distinct()
        ).scalars())

        flat = [facet_id for facet_id in facet_ids if facet_id not in deep]
        if flat:
            facet_of = dict(self.session.execute(
                select(Tag.id, Tag.parent_id).where(Tag.parent_id.in_(flat))
            ).all())
            for value_id, count in self.session.execute(self._flat_counts_statement(flat, base_query, by_file)):
                result[int(facet_of[value_id])][int(value_id)] = int(count)

        if deep:
            for facet_id, value_id, count in self.session.execute(
                self._deep_counts_statement(sorted(deep), base_query, by_file)
            ):
                result[int(facet_id)][int(value_id)] = int(count)
        return result

    def _flat_counts_statement(self, facet_ids: list[int], base_query: SearchQuery, by_file: bool):
        """取值下面没有更深层级时的分面计数语句，按取值（即 tag_id）分组。

        Args:
            facet_ids: 维度标签 ID
            base_query: 限定文件范围的搜索条件
            by_file: 为真时从范围内的文件出发，否则按 tag_id 顺序扫关联再检查范围

        Returns:
            输出 (取值 ID, 文件数) 的 select 语句
        """
        values = select(Tag.id).where(Tag.parent_id.in_(facet_ids))
        link = aliased(FileTag)
        if by_file:
            scope = self._scope_subquery(base_query, "facet_scope")
            return (
                select(link.tag_id, func.count())
                .select_from(scope)
                .join(link, link.file_id == scope.c.id)
                .where(_no_index(link.tag_id).in_(values))
                .group_by(link.tag_id)
            )
        return (
            select(link.tag_id, func.count())
            .where(
                link.tag_id.in_(values),
                _no_index(link.file_id).in_(self._scope_ids_select(base_query, "facet_scope")),
            )
            .group_by(link.tag_id)
        )

    def _deep_counts_statement(self, facet_ids: list[int], base_query: SearchQuery, by_file: bool):
        """取值下面还有层级时的分面计数语句：后代标签归到取值上，按文件去重。

        Args:
            facet_ids: 维度标签 ID
            base_query: 限定文件范围的搜索条件
            by_file: 统计方向，含义同 _flat_counts_statement

        Returns:
            输出 (维度 ID, 取值 ID, 文件数) 的 select 语句
        """
        # sub(facet_id, value_id, tag_id)：每个取值连同它的全部后代，UNION 去重防环
        seed = (
            select(Tag.parent_id.label("facet_id"), Tag.id.label("value_id"), Tag.id.label("tag_id"))
            .where(Tag.parent_id.in_(facet_ids))
            .cte("facet_sub", recursive=True)
        )
        child = aliased(Tag)
        sub = seed.union(
            select(seed.c.facet_id, seed.c.value_id, child.id).where(child.parent_id == seed.c.tag_id)
        )
        link = aliased(FileTag)
        columns = (sub.c.facet_id, sub.c.value_id, func.count(func.distinct(link.file_id)))
        if by_file:
            scope = self._scope_subquery(base_query, "facet_scope")
            stmt = (
                select(*columns)
                .select_from(scope)
                .join(link, link.file_id == scope.c.id)
                .join(sub, sub.c.tag_id == link.tag_id)
            )
        else:
            stmt = (
                select(*columns)
                .select_from(sub)
                .join(link, link.tag_id == sub.c.tag_id)
                .where(_no_index(link.file_id).in_(self._scope_ids_select(base_query, "facet_scope")))
            )
        return stmt.group_by(sub.c.facet_id, sub.c.value_id)

    def facet_value_covers(
        self, facet_id: int, base_query: SearchQuery, per_value: int = 4
    ) -> dict[int, list[int]]:
        """为一个维度下的每个取值挑几个文件做封面拼图。

        只挑能生成缩略图的图片与视频，按文件名自然序取前几个；带着取值的任意后代
        标签的文件也算该取值的文件。

        做法是沿文件名自然序索引从前往后扫范围内的文件，边扫边分给各取值，每个取值
        都挑够（个数取自 facet_value_counts）就停。把带取值的文件全部排一遍序要逐对
        调用 Python 实现的自然排序比较，大维度上要几秒；顺着索引扫通常几千行就能挑够，
        最坏（有取值只有很靠后的文件，或范围内只有音频）扫完整个范围。
        结果按「维度、范围条件、每个取值的张数、数据版本号」缓存，任何写入之后重新挑。

        Args:
            facet_id: 维度标签 ID
            base_query: 限定文件范围的搜索条件
            per_value: 每个取值最多返回的文件数

        Returns:
            {取值 ID: [文件 ID, ...]}，文件按自然序排列；没有可用文件的取值不在结果里。
            每次返回新的字典，调用方可以修改
        """
        packed = self._cached_count(
            "covers",
            f"{int(facet_id)}:{int(per_value)}:{_count_key(base_query)}",
            lambda: tuple(
                (value_id, tuple(file_ids))
                for value_id, file_ids in self._compute_facet_value_covers(facet_id, base_query, per_value).items()
            ),
        )
        return {value_id: list(file_ids) for value_id, file_ids in packed}

    def _compute_facet_value_covers(
        self, facet_id: int, base_query: SearchQuery, per_value: int
    ) -> dict[int, list[int]]:
        """挑封面拼图用的文件，不经缓存。说明见 facet_value_covers。

        Args:
            facet_id: 维度标签 ID
            base_query: 限定文件范围的搜索条件
            per_value: 每个取值最多返回的文件数

        Returns:
            {取值 ID: [文件 ID, ...]}，没有可用文件的取值不在结果里
        """
        if per_value <= 0:
            return {}
        # 每个取值要挑几个：范围内的文件数可能含音频，挑不够时扫到范围末尾为止
        wanted = {
            value_id: min(per_value, count)
            for value_id, count in self.facet_value_counts([facet_id], base_query)[facet_id].items()
            if count > 0
        }
        if not wanted:
            return {}

        # sub(value_id, tag_id)：每个取值连同它的全部后代，UNION 去重防环
        seed = (
            select(Tag.id.label("value_id"), Tag.id.label("tag_id"))
            .where(Tag.parent_id == facet_id)
            .cte("cover_sub", recursive=True)
        )
        child = aliased(Tag)
        sub = seed.union(select(seed.c.value_id, child.id).where(child.parent_id == seed.c.tag_id))
        value_of = {int(tag_id): int(value_id) for value_id, tag_id in self.session.execute(select(sub.c.value_id, sub.c.tag_id))}

        # files 上的条件都套一元加号，不能拿索引驱动查询：能免去排序的只剩按
        # idx_files_name_natural 顺序扫。否则没有统计信息的 SQLite 会按类型索引或
        # 范围里的 ID 取行，再把它们整体排一遍序
        link = aliased(FileTag)
        stmt = (
            select(File.id, link.tag_id)
            .join(link, link.file_id == File.id)
            .where(
                _no_index(File.id).in_(self._scope_ids_select(base_query, "cover_scope")),
                _no_index(File.type).in_(COVER_FILE_TYPES),
                _no_index(link.tag_id).in_(select(sub.c.tag_id)),
            )
            .order_by(File.name.collate(NATURAL_COLLATION), File.id)
        )

        covers: dict[int, list[int]] = {}
        remaining = len(wanted)
        # 经连接执行（不走 ORM 的结果加载）：ORM 会先取回全部行，提前停下就没有意义了；
        # 连接上的结果逐行向 SQLite 取，停下时后面的行根本不会算出来
        result = self.session.connection().execute(stmt)
        try:
            # 同一文件的几条关联相邻出现；它同时带取值与取值的后代时只算一次
            for file_id, tag_id in result:
                value_id = value_of.get(int(tag_id))
                need = wanted.get(value_id, 0)
                picked = covers.setdefault(value_id, []) if need else None
                if picked is None or len(picked) >= need or (picked and picked[-1] == file_id):
                    continue
                picked.append(int(file_id))
                if len(picked) == need:
                    remaining -= 1
                    if remaining == 0:
                        break
        finally:
            result.close()
        return {value_id: picked for value_id, picked in covers.items() if picked}

    def count_missing_facets(
        self, facet_ids: Iterable[int], roots: Iterable[str], types: Iterable[str]
    ) -> int:
        """统计范围内「至少缺一个维度」的文件数，即未整理的条目数。

        Args:
            facet_ids: 维度标签 ID；为空时没有可缺的维度，返回 0
            roots: 范围目录，取并集；为空时范围里没有文件
            types: 收录的文件类型

        Returns:
            未整理的文件数
        """
        ids = tuple(dict.fromkeys(int(facet_id) for facet_id in facet_ids))
        if not ids:
            return 0
        return self.count_search(SearchQuery(roots=tuple(roots), types=tuple(types), missing_facets=ids))

    def count_missing_by_facet(
        self, facet_ids: Iterable[int], roots: Iterable[str], types: Iterable[str]
    ) -> tuple[int, dict[int, int]]:
        """一次扫描同时统计未整理的总条目数与每个维度各缺多少条目。

        逐个文件算出它缺哪些维度（维度下没有任何后代标签关联），再汇总：
        总数与 count_missing_facets 口径一致（至少缺一个维度），分维度的数与
        逐个调用 count_missing_facets([维度]) 一致。结果按数据版本号缓存，
        写入提交后重新计算。

        Args:
            facet_ids: 维度标签 ID；为空时没有可缺的维度，返回 (0, {})
            roots: 范围目录，取并集；为空时范围里没有文件
            types: 收录的文件类型

        Returns:
            (至少缺一个维度的条目数, {维度 ID: 缺这个维度的条目数})
        """
        ids = tuple(dict.fromkeys(int(facet_id) for facet_id in facet_ids))
        if not ids:
            return 0, {}
        scope = SearchQuery(roots=tuple(roots), types=tuple(types))

        def compute() -> tuple[int, tuple[int, ...]]:
            """逐个文件算出缺哪些维度，再汇总成总数与分维度的数。

            Returns:
                (总数, 与 ids 一一对应的各维度缺失数)；缓存值必须不可变，所以用元组
            """
            files = self._search_statement(scope).with_only_columns(File.id).subquery("unsorted_scope")
            flags = []
            for index, facet_id in enumerate(ids):
                link = aliased(FileTag)
                # 每个维度只构造一次后代查询：CTE 以维度 ID 命名，同一语句里重复构造会重名。
                # 布尔结果按整数处理，否则 sum 的结果会被 SQLAlchemy 转成布尔值
                flags.append(type_coerce(~exists().where(
                    link.file_id == files.c.id,
                    _no_index(link.tag_id).in_(self._descendant_ids_select(facet_id)),
                ), Integer).label(f"m{index}"))
            # 先把每个文件的缺失标记物化（SQLite 3.35+）：否则 SQLite 会把子查询展开进外层，
            # 每个 NOT EXISTS 在「总数」与「本维度」两处各算一遍，10 万文件的库慢近一倍
            inner = select(*flags).select_from(files).cte("unsorted_flags").prefix_with("MATERIALIZED")
            cols = [inner.c[f"m{index}"] for index in range(len(ids))]
            stmt = select(
                func.coalesce(func.sum(case((or_(*[col == 1 for col in cols]), 1), else_=0)), 0),
                *[func.coalesce(func.sum(col), 0) for col in cols],
            )
            row = self.session.execute(stmt).one()
            return int(row[0]), tuple(int(count) for count in row[1:])

        total, counts = self._cached_count(
            "missing-by-facet", _count_key(replace(scope, missing_facets=ids)), compute
        )
        return total, dict(zip(ids, counts))

    # ========== 媒体库：媒体信息与取值指派 ==========

    def get_media_meta_map(self, file_ids: Iterable[int]) -> dict[int, MediaMeta]:
        """批量读取文件的媒体信息。

        Args:
            file_ids: 文件 ID

        Returns:
            {文件 ID: MediaMeta}，没有媒体信息的文件不在结果里
        """
        ids = [int(file_id) for file_id in file_ids]
        if not ids:
            return {}
        rows = self.session.execute(select(MediaMeta).where(MediaMeta.file_id.in_(ids))).scalars()
        return {int(row.file_id): row for row in rows}

    def set_media_meta(self, file_id: int, fields: Mapping[str, Any]) -> MediaMeta | None:
        """写入文件的片名、年份、封面与封面来源。

        只修改 fields 里出现的键；字符串去掉首尾空白，空串视为没有。
        封面图片与封面来源互斥，规则收在这里，接口与读取工作区数据包共用：
        fields 里出现 cover_path 键（含 None，即恢复默认）时清掉 cover_mode
        （同一次没有一并给出 cover_mode 时）；cover_mode 为 'thumbnail' 时清掉 cover_path。
        写完后四项都没有时删除这一行。不提交事务。

        Args:
            file_id: 文件 ID，调用方需保证文件存在
            fields: 要修改的键，只认 title、year、cover_path、cover_mode

        Returns:
            写入后的 MediaMeta；四项都为空（行已删除或本来就没有）时为 None

        Raises:
            ValueError: cover_mode 不是 None 或 'thumbnail'，或同时给了非空的 cover_path 与 cover_mode
        """
        meta = self.session.get(MediaMeta, file_id)
        values = {
            "title": meta.title if meta is not None else None,
            "year": meta.year if meta is not None else None,
            "cover_path": meta.cover_path if meta is not None else None,
            "cover_mode": meta.cover_mode if meta is not None else None,
        }
        for key in values:
            if key not in fields:
                continue
            value = fields[key]
            if isinstance(value, str):
                value = value.strip() or None
            values[key] = value

        if values["cover_mode"] is not None and values["cover_mode"] not in COVER_MODES:
            raise ValueError(f"不支持的封面来源: {values['cover_mode']}")
        if "cover_path" in fields and "cover_mode" in fields:
            # 同时给出两项：只能是「改用截图（cover_path 为空）」或「指定图片（cover_mode 为空）」
            if values["cover_path"] is not None and values["cover_mode"] is not None:
                raise ValueError("封面图片与封面来源不能同时指定")
        elif "cover_path" in fields:
            # 指定了封面图片或恢复默认：都回到「按图片」的封面来源
            values["cover_mode"] = None
        if values["cover_mode"] == COVER_MODE_THUMBNAIL:
            values["cover_path"] = None

        if all(value is None for value in values.values()):
            if meta is not None:
                self.session.delete(meta)
                self.session.flush()
            self.clear_search_cache()
            return None

        if meta is None:
            meta = MediaMeta(file_id=file_id, **values)
            self.session.add(meta)
        else:
            for key, value in values.items():
                setattr(meta, key, value)
        self.session.flush()
        self.clear_search_cache()
        return meta

    def rename_cover_paths(self, changes: Iterable[tuple[Path, Path]]) -> None:
        """在改名事务中同步指向这些文件的手动封面。

        Args:
            changes: 已成功改名的原路径、目标路径对。
        """
        paths = {old.as_posix(): new.as_posix() for old, new in changes}
        for model in (MediaMeta, Tag, FolderCover):
            for row in self.session.scalars(select(model).where(model.cover_path.in_(paths.keys()))):
                row.cover_path = paths[row.cover_path]

    def resolve_media_covers(
        self, files: Iterable[File], meta_map: Mapping[int, MediaMeta]
    ) -> dict[int, str]:
        """为一批文件找封面图片。

        封面来源为 'thumbnail'（固定用文件自身缩略图）的文件不返回封面，
        即使同时留有 cover_path 或能找到同名图片也一样。其余文件依次尝试：
        手动指定的封面；同目录里主文件名相同的已入库图片；
        该目录只有一个视频时，名为 poster、cover、folder 的已入库图片。
        后两条只对非图片文件生效（图片自己就是画面），其中目录封面只给视频用。
        只查 files 表，不访问磁盘。

        Args:
            files: 文件行对象
            meta_map: get_media_meta_map 的结果

        Returns:
            {文件 ID: 封面路径}，找不到封面的文件不在结果里
        """
        covers: dict[int, str] = {}
        pending: list[File] = []
        for file in files:
            meta = meta_map.get(int(file.id))
            if meta is not None and meta.cover_mode == COVER_MODE_THUMBNAIL:
                # 固定用自身缩略图：不下发封面路径，卡片自然用文件自己的缩略图
                continue
            if meta is not None and meta.cover_path:
                covers[int(file.id)] = str(meta.cover_path)
            elif file.type != "image" and file.parent_dir is not None:
                pending.append(file)
        if not pending:
            return covers

        def stem_of(name: str) -> str:
            """主文件名，转成与 SQLite lower() 一致的小写。

            文件名不含路径分隔符，按 PurePosixPath(name).stem 的规则直接切片：
            去掉最后一个点及其后的部分，点在开头或结尾时整个名字就是主文件名。
            """
            dot = name.rfind(".")
            return _ascii_lower(name[:dot] if 0 < dot < len(name) - 1 else name)

        directories = list({str(file.parent_dir) for file in pending})
        wanted_stems = {stem_of(str(file.name)) for file in pending} | set(DIRECTORY_COVER_STEMS)
        candidates = [f"{stem}.{ext}" for stem in wanted_stems for ext in IMAGE_EXTENSIONS]
        # {目录: {主文件名: 图片路径}}，同名不同扩展名时取文件名靠前的一张
        images: dict[str, dict[str, str]] = {}
        for start in range(0, len(candidates), 5000):
            rows = self.session.execute(
                select(File.parent_dir, File.name, File.path)
                .where(
                    File.parent_dir.in_(directories),
                    File.type == "image",
                    func.lower(File.name).in_(candidates[start:start + 5000]),
                )
                .order_by(File.name.asc(), File.id.asc())
            )
            for parent_dir, name, path in rows:
                images.setdefault(str(parent_dir), {}).setdefault(stem_of(str(name)), str(path))
        if not images:
            return covers

        video_counts = dict(self.session.execute(
            select(File.parent_dir, func.count())
            .where(File.parent_dir.in_(list(images)), File.type == "video")
            .group_by(File.parent_dir)
        ).all())
        for file in pending:
            in_directory = images.get(str(file.parent_dir))
            if not in_directory:
                continue
            path = in_directory.get(stem_of(str(file.name)))
            if path is None and file.type == "video" and video_counts.get(str(file.parent_dir)) == 1:
                path = next(
                    (in_directory[stem] for stem in DIRECTORY_COVER_STEMS if stem in in_directory), None
                )
            if path is not None:
                covers[int(file.id)] = path
        return covers

    # ========== 媒体库：媒体截图 ==========

    def list_media_stills(self, file_id: int) -> list[MediaStill]:
        """按先后顺序列出文件的截图。

        Args:
            file_id: 文件 ID

        Returns:
            截图行，按 position、id 升序
        """
        return list(self.session.execute(
            select(MediaStill)
            .where(MediaStill.file_id == int(file_id))
            .order_by(MediaStill.position.asc(), MediaStill.id.asc())
        ).scalars())

    def get_media_still(self, file_id: int, still_id: int) -> MediaStill | None:
        """取一张截图，同时校验它属于该文件。

        Args:
            file_id: 文件 ID
            still_id: 截图 ID

        Returns:
            截图行；不存在或不属于该文件时为 None
        """
        still = self.session.get(MediaStill, int(still_id))
        if still is None or int(still.file_id) != int(file_id):
            return None
        return still

    def add_media_still(self, file_id: int, path: str) -> tuple[MediaStill, bool]:
        """给文件登记一张截图，排在最后。不提交事务。

        同一文件同一张图只登记一次：已登记过时返回已有的行。

        Args:
            file_id: 文件 ID，调用方需保证文件存在
            path: 图片路径（POSIX 形式）

        Returns:
            (截图行, 是否新登记)
        """
        existing = self.session.execute(
            select(MediaStill).where(MediaStill.file_id == int(file_id), MediaStill.path == path)
        ).scalar_one_or_none()
        if existing is not None:
            return existing, False
        last = self.session.execute(
            select(func.max(MediaStill.position)).where(MediaStill.file_id == int(file_id))
        ).scalar()
        still = MediaStill(file_id=int(file_id), path=path, position=(int(last) + 1) if last is not None else 0)
        self.session.add(still)
        self.session.flush()
        return still, True

    def delete_media_still(self, file_id: int, still_id: int) -> str | None:
        """删除文件的一张截图。不提交事务，也不删图片文件。

        Args:
            file_id: 文件 ID
            still_id: 截图 ID

        Returns:
            被删截图的图片路径，供提交后回收；截图不存在或不属于该文件时为 None
        """
        still = self.get_media_still(file_id, still_id)
        if still is None:
            return None
        path = str(still.path)
        self.session.delete(still)
        self.session.flush()
        return path

    def reorder_media_stills(self, file_id: int, ordered_ids: Iterable[int]) -> list[MediaStill]:
        """按给定顺序重排文件的截图。不提交事务。

        Args:
            file_id: 文件 ID
            ordered_ids: 截图 ID 的新顺序，必须恰好是该文件现有的全部截图

        Returns:
            重排后的截图行

        Raises:
            ValueError: ID 有重复、缺漏或混入了别的文件的截图
        """
        ids = [int(still_id) for still_id in ordered_ids]
        stills = {int(still.id): still for still in self.list_media_stills(file_id)}
        if len(ids) != len(set(ids)) or set(ids) != set(stills):
            raise ValueError("截图顺序必须恰好包含该文件的全部截图")
        for position, still_id in enumerate(ids):
            stills[still_id].position = position
        self.session.flush()
        return [stills[still_id] for still_id in ids]

    def find_facet_value(self, facet_id: int, name: str) -> Tag | None:
        """在维度下按名称精确查找取值。

        维度下只有一层取值，所以只看维度的直接子标签；历史数据里更深层的同名
        标签不算。

        Args:
            facet_id: 维度标签 ID
            name: 取值名称

        Returns:
            同名的取值；有多个时取 id 最小者，没有时为 None
        """
        stmt = (
            select(Tag)
            .where(Tag.parent_id == facet_id, Tag.name == name)
            .order_by(Tag.id.asc())
            .limit(1)
        )
        return self.session.execute(stmt).scalars().first()

    def assign_facet_values(
        self, file_ids: Iterable[int], facet_id: int, names: Iterable[str]
    ) -> FacetAssignResult:
        """按名称给一批文件加上某个维度的取值。

        名称去掉首尾空白、去空、去重后逐个处理：维度下已有同名取值就复用，
        没有就在维度下新建，颜色与作用域沿用维度的。已有的关联不会重复
        写入，不存在的文件 ID 被忽略。不可交叉的维度一次只能给一个名称，加上后
        替换文件在该维度下原有的取值。不提交事务。

        Args:
            file_ids: 文件 ID
            facet_id: 维度标签 ID
            names: 取值名称

        Returns:
            本次用到的取值标签（顺序与去重后的名称一致），以及被替换掉的关联

        Raises:
            ValueError: 维度标签不存在、不是浏览维度，或不可交叉的维度一次给了多个名称
        """
        facet = self.session.get(Tag, facet_id)
        if facet is None:
            raise ValueError("维度标签不存在")
        if not self.is_facet(facet):
            raise ValueError(f"「{facet.name}」不是浏览维度")
        cleaned = list(dict.fromkeys(name.strip() for name in names if name and name.strip()))
        if self.is_single_value_facet(facet) and len(cleaned) > 1:
            raise ValueError(f"「{facet.name}」的取值不可交叉，一次只能加一个取值")
        tags: list[Tag] = []
        for name in cleaned:
            tag = self.find_facet_value(facet_id, name)
            if tag is None:
                tag = self.create_tag(
                    TagSpec(name=name, color=facet.color),
                    workspace=facet.workspace,
                    parent_id=facet_id,
                )
                self.session.flush()
            tags.append(tag)

        wanted = list(dict.fromkeys(int(file_id) for file_id in file_ids))
        result = AttachResult()
        if wanted and tags:
            existing_files = list(self.session.execute(
                select(File.id).where(File.id.in_(wanted))
            ).scalars())
            result = self.attach_tags_to_files(existing_files, [int(tag.id) for tag in tags])
        return FacetAssignResult(tags, result.removed_tag_ids, result.replaced_files)
