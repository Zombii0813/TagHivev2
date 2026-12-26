"""媒体库 API

媒体库是标签的一种浏览视图：一组范围目录（可以分属不同的工作区）、一组有序的
浏览维度、卡片样式和收录的文件类型。媒体库不属于任何工作区，名称全局唯一。
文件与人物、分类的关联仍只存在 file_tags 里，这里不保存第二份。
删除媒体库时，只有它在用的维度连同下面的标签及其文件关联一并删除；与别的媒体库
共用的维度保留，但它下面在这个库范围内、且不在其他引用该维度的库范围内的文件关联
解除，因此失去全部关联的取值一并删除。普通标签和文件本身都不动。删除前可以先取
删除预览，预览与实际删除用同一份计划。

除 POST /cover-upload 只把上传的封面图写进应用数据目录的 covers/（按内容哈希命名，
不写工作区里的任何文件）外，本模块的接口都是请求内的同步查询，不写文件系统，
也不发网络请求。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable, List

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool

from ..core.search import SearchQuery
from ..db import Repo
from ..db.models import File, MediaLibrary, Tag
from ..db.repo import split_media_types
from ..services import cover_store
from ..utils.paths import MAX_LIBRARY_ROOTS, outermost_roots
from .models import (
    AssignValuesRequestDTO,
    AssignValuesResultDTO,
    ChildDirCoverDTO,
    CoverUploadDTO,
    FacetValueDTO,
    FacetWallDTO,
    LibraryDeleteFacetDTO,
    LibraryDeletePreviewDTO,
    LibraryDeleteResultDTO,
    LibraryFacetCountsDTO,
    LibraryFacetCountsRequestDTO,
    LibraryKeptFacetDTO,
    LibrarySummaryDTO,
    LibrarySummaryRequestDTO,
    MediaLibraryCreateDTO,
    MediaLibraryDTO,
    MediaLibraryUpdateDTO,
)
from .routes import _to_tag_dto, get_repo
from .threaded import threaded
from .uploads import read_image_body

router = APIRouter(prefix="/api/library")

# 卡片样式（封面宽:高）：poster 2:3 海报、frame 16:9 画面、portrait 3:4 竖版、landscape 4:3 横版、square 1:1 方形
CARD_STYLES = ("poster", "frame", "portrait", "landscape", "square")
# 媒体库可以收录的文件类型
LIBRARY_MEDIA_TYPES = ("video", "image", "audio")
LIBRARY_NAME_CONFLICT = "已存在同名媒体库"
# 带盘符或 UNC 前缀的 Windows 绝对路径（工作区路径都是这种写法，在其他平台上跑测试时也认）
_WINDOWS_ABSOLUTE = re.compile(r"^[A-Za-z]:[\\/]|^[\\/]{2}[^\\/]")
# \\?\ 与 \\.\ 这类设备路径前缀：文件表里不是这种写法，存下来的范围匹配不到任何文件
_DEVICE_PREFIX = re.compile(r"^[\\/]{2}[?.][\\/]")
# 盘符根（D:/）：规范化时保留它的尾斜杠
_DRIVE_ROOT = re.compile(r"^[A-Za-z]:/$")


def _is_absolute(raw: str) -> bool:
    """判断范围目录是不是完整的绝对路径。

    Windows 上只认带盘符或 UNC 前缀的写法（「/目录」会落到 sidecar 当前所在的盘）。

    Args:
        raw: 去掉首尾空白的路径

    Returns:
        是绝对路径时为 True
    """
    if _WINDOWS_ABSOLUTE.match(raw):
        return True
    return os.name != "nt" and raw.startswith("/")


def _to_library_dto(library: MediaLibrary, roots: Iterable[str], facet_ids: Iterable[int]) -> MediaLibraryDTO:
    """把 MediaLibrary 行转为 DTO。

    Args:
        library: MediaLibrary ORM 行对象。
        roots: 该库的范围目录，按设置里的顺序。
        facet_ids: 该库的维度标签 ID，按显示顺序排列。

    Returns:
        MediaLibraryDTO。
    """
    return MediaLibraryDTO(
        id=library.id,
        name=library.name,
        roots=list(roots),
        card_style=library.card_style,
        media_types=list(split_media_types(library.media_types)),
        icon=library.icon,
        position=library.position,
        facet_ids=list(facet_ids),
    )


def _library_dto(repo: Repo, library: MediaLibrary) -> MediaLibraryDTO:
    """读出一个库的范围目录与维度，转成 DTO。

    Args:
        repo: 数据访问层。
        library: MediaLibrary ORM 行对象。

    Returns:
        MediaLibraryDTO。
    """
    library_id = int(library.id)
    return _to_library_dto(
        library,
        repo.get_library_roots_map([library_id])[library_id],
        repo.get_library_facets_map([library_id])[library_id],
    )


def _get_library_or_404(repo: Repo, library_id: int) -> MediaLibrary:
    """取媒体库，不存在时返回 404。

    Args:
        repo: 数据访问层。
        library_id: 媒体库 ID。

    Returns:
        MediaLibrary ORM 行对象。

    Raises:
        HTTPException: 媒体库不存在（404）。
    """
    library = repo.get_media_library(library_id)
    if library is None:
        raise HTTPException(status_code=404, detail="媒体库不存在")
    return library


def _clean_name(value: str | None) -> str:
    """校验媒体库名称。

    Args:
        value: 请求里的名称。

    Returns:
        去掉首尾空白后的名称。

    Raises:
        HTTPException: 名称为空（400）。
    """
    name = (value or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="媒体库名称不能为空")
    return name


def _ensure_unique_name(repo: Repo, name: str, exclude_id: int | None = None) -> None:
    """媒体库名称全局唯一。

    Args:
        repo: 数据访问层。
        name: 待使用的名称。
        exclude_id: 修改时排除自己。

    Raises:
        HTTPException: 已有同名媒体库（409）。
    """
    for library in repo.list_media_libraries():
        if library.name == name and library.id != exclude_id:
            raise HTTPException(status_code=409, detail=LIBRARY_NAME_CONFLICT)


def _clean_card_style(value: str | None) -> str:
    """校验卡片样式。

    Args:
        value: 请求里的 card_style。

    Returns:
        CARD_STYLES 中的一种。

    Raises:
        HTTPException: 取值不在允许范围内（400）。
    """
    if value not in CARD_STYLES:
        raise HTTPException(status_code=400, detail="card_style 只能是 " + "、".join(CARD_STYLES))
    return value


def _clean_media_types(values: Iterable[str] | None) -> list[str]:
    """校验收录的文件类型。

    Args:
        values: 请求里的 media_types。

    Returns:
        去重后的类型列表，保持传入顺序。

    Raises:
        HTTPException: 含不认识的类型，或一个类型都没有（400）。
    """
    types = list(dict.fromkeys(values or []))
    if not types:
        raise HTTPException(status_code=400, detail="至少要收录一种文件类型")
    if any(media_type not in LIBRARY_MEDIA_TYPES for media_type in types):
        raise HTTPException(status_code=400, detail="media_types 只能包含 video、image、audio")
    return types


def _clean_roots(values: Iterable[str] | None) -> list[str]:
    """校验范围目录：至少一个，都是绝对路径，不含上级目录跳转。

    范围目录由界面从工作区（及其子目录）里挑，后端不知道有哪些工作区，
    这里只保证路径本身合法。转成 POSIX 形式，去掉重复的；某个目录已经在
    另一个范围目录之内时只留外层的那个（范围取并集，内层的是多余的）。

    Args:
        values: 请求里的 roots。

    Returns:
        整理后的范围目录，保持传入顺序。

    Raises:
        HTTPException: 没有范围目录、个数超限，或某个路径不是绝对路径、含 ..（400）。
    """
    cleaned: list[str] = []
    for value in values or []:
        raw = (value or "").strip()
        if not raw:
            continue
        candidate = Path(raw)
        if ".." in candidate.parts:
            raise HTTPException(status_code=400, detail="范围目录不能含有上级目录（..）")
        if not _is_absolute(raw) or _DEVICE_PREFIX.match(raw):
            raise HTTPException(status_code=400, detail="范围目录必须是完整的绝对路径")
        posix = candidate.as_posix()
        # 与前端、工作区路径的写法一致：不带尾斜杠（UNC 共享根 as_posix 会带一个），盘符根除外
        cleaned.append(posix if _DRIVE_ROOT.match(posix) else posix.rstrip("/"))
    if not cleaned:
        raise HTTPException(status_code=400, detail="至少要选一个范围目录")

    # 保持用户挑选的先后：同一个目录出现多次时按第一次出现的位置
    kept = outermost_roots(cleaned)
    if len(kept) > MAX_LIBRARY_ROOTS:
        raise HTTPException(status_code=400, detail=f"范围目录最多 {MAX_LIBRARY_ROOTS} 个")
    return kept


def _clean_facets(repo: Repo, facet_ids: Iterable[int] | None) -> list[int]:
    """校验维度列表。

    Args:
        repo: 数据访问层。
        facet_ids: 请求里的维度标签 ID。

    Returns:
        去重后的维度 ID，保持传入顺序。

    Raises:
        HTTPException: 有标签不存在、不是顶级标签、没有被设为浏览维度，
            或不是全局标签（400）。
    """
    ids = list(dict.fromkeys(int(facet_id) for facet_id in (facet_ids or [])))
    try:
        repo.validate_library_facets(ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return ids


def _library_query(
    roots: Iterable[str],
    library: MediaLibrary,
    tag_groups: Iterable[Iterable[int]] | None = None,
    text: str | None = None,
    types: Iterable[str] | None = None,
) -> SearchQuery | None:
    """由媒体库的范围与当前条件组成搜索条件。

    与前端 composeLibraryQuery 组出的条件一致（范围目录同样按设置里的顺序），
    两边的计数缓存才能共用。

    Args:
        roots: 媒体库的范围目录；为空时范围里没有文件。
        library: 媒体库。
        tag_groups: 交叉条件，组间「且」、组内「或」。
        text: 搜索词，同时匹配文件名与片名。
        types: 进一步限定的文件类型；None 表示用媒体库收录的全部类型。

    Returns:
        搜索条件；限定的类型与媒体库收录的类型没有交集时返回 None
        （此时不可能有结果）。
    """
    library_types = split_media_types(library.media_types)
    if types is not None:
        wanted = set(types)
        library_types = tuple(media_type for media_type in library_types if media_type in wanted)
        if not library_types:
            return None
    return SearchQuery(
        roots=tuple(roots),
        types=library_types,
        text=text or None,
        tag_groups=tuple(tuple(int(tag_id) for tag_id in group) for group in (tag_groups or ())),
        include_title=True,
    )


@router.post("/assign-values", response_model=AssignValuesResultDTO)
@threaded
def assign_values(
    payload: AssignValuesRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """按名称给一批文件加上某个维度的取值

    维度下已有同名取值就复用，没有就在维度下新建（取值与维度一样是全局标签）。
    名称去掉首尾空白、去空、去重；已有的关联不会重复写入。不可交叉的维度一次
    只能给一个名称（多于一个返回 400），加上后替换文件在该维度下原有的取值，
    被替换掉的标签与文件数在 removed_tag_ids、replaced_files 里报出。
    """
    facet = repo.session.get(Tag, payload.facet_id)
    if not repo.is_facet(facet):
        raise HTTPException(status_code=400, detail="facet_id 不是浏览维度")

    try:
        outcome = repo.assign_facet_values(payload.file_ids, payload.facet_id, payload.names)
        repo.session.commit()
    except ValueError as exc:
        repo.session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        repo.session.rollback()
        raise
    repo.clear_all_caches()

    file_ids = list(dict.fromkeys(payload.file_ids))
    files = repo.session.execute(
        select(func.count()).select_from(File).where(File.id.in_(file_ids))
    ).scalar() if file_ids else 0
    return AssignValuesResultDTO(
        tags=[_to_tag_dto(tag, repo.get_tag_file_count(tag.id)) for tag in outcome.tags],
        files=files or 0,
        removed_tag_ids=list(outcome.removed_tag_ids),
        replaced_files=outcome.replaced_files,
    )


@router.post("/cover-upload", response_model=CoverUploadDTO)
async def upload_cover(request: Request):
    """上传一张封面图片，存进应用数据目录的 covers/ 并返回它的路径

    请求体是图片的原始字节（不用 multipart，避免引入 python-multipart 依赖）。
    服务端用 Pillow 校验是 JPEG/PNG/WebP/GIF/BMP 图片，按内容哈希命名保存，同一张图
    只存一份；文件名由服务端生成，不会写到 covers/ 以外。拿到路径后照常写进文件的
    cover_path（PUT /api/files/{id}/media-meta）或标签的 cover_path（PUT /api/tags/{id}）。

    Args:
        request: 原始请求，按流读取请求体，超过上限立即中止

    Returns:
        CoverUploadDTO，path 为保存后的图片路径（POSIX 形式）

    Raises:
        HTTPException: 请求体为空（400）、超过大小上限（413）、不是支持的图片（415）
    """
    raw = await read_image_body(request)
    try:
        path = await run_in_threadpool(cover_store.save_uploaded_cover, raw)
    except cover_store.CoverUploadError as exc:
        raise HTTPException(status_code=415, detail=str(exc)) from exc
    return CoverUploadDTO(path=path.as_posix())


@router.get("", response_model=List[MediaLibraryDTO])
@threaded
def list_libraries(
    repo: Repo = Depends(get_repo),
):
    """列出全部媒体库，按侧栏顺序排列（媒体库不属于任何工作区）"""
    libraries = repo.list_media_libraries()
    ids = [int(library.id) for library in libraries]
    roots = repo.get_library_roots_map(ids)
    facets = repo.get_library_facets_map(ids)
    return [_to_library_dto(library, roots[library.id], facets[library.id]) for library in libraries]


@router.post("", response_model=MediaLibraryDTO)
@threaded
def create_library(
    spec: MediaLibraryCreateDTO,
    repo: Repo = Depends(get_repo),
):
    """新建媒体库

    范围是一个或多个目录（工作区根或其下的目录，可以分属不同的工作区）；
    维度必须是已设为浏览维度的全局顶级标签；媒体库名称全局唯一。
    """
    name = _clean_name(spec.name)
    roots = _clean_roots(spec.roots)
    card_style = _clean_card_style(spec.card_style)
    media_types = _clean_media_types(spec.media_types)
    facet_ids = _clean_facets(repo, spec.facet_ids)
    _ensure_unique_name(repo, name)

    library = repo.create_media_library(
        name=name,
        roots=roots,
        card_style=card_style,
        media_types=media_types,
        icon=(spec.icon or "").strip() or None,
        facet_ids=facet_ids,
    )
    repo.session.commit()
    return _to_library_dto(library, roots, facet_ids)


@router.put("/{library_id}", response_model=MediaLibraryDTO)
@threaded
def update_library(
    library_id: int,
    update: MediaLibraryUpdateDTO,
    repo: Repo = Depends(get_repo),
):
    """修改媒体库

    只修改请求里出现的字段。roots 整体替换范围目录，facet_ids 整体替换维度列表，
    顺序即显示顺序；icon 显式传 null 表示清除。
    """
    library = _get_library_or_404(repo, library_id)

    fields: dict = {}
    if update.name is not None:
        fields["name"] = _clean_name(update.name)
        _ensure_unique_name(repo, fields["name"], exclude_id=library_id)
    if update.card_style is not None:
        fields["card_style"] = _clean_card_style(update.card_style)
    if update.media_types is not None:
        fields["media_types"] = _clean_media_types(update.media_types)
    if "icon" in update.model_fields_set:
        fields["icon"] = (update.icon or "").strip() or None
    if update.position is not None:
        fields["position"] = update.position
    roots = _clean_roots(update.roots) if update.roots is not None else None
    facet_ids = _clean_facets(repo, update.facet_ids) if update.facet_ids is not None else None

    repo.update_media_library(library_id, fields, facet_ids, roots)
    repo.session.commit()
    return _library_dto(repo, library)


@router.delete("/{library_id}", response_model=LibraryDeleteResultDTO)
@threaded
def delete_library(
    library_id: int,
    repo: Repo = Depends(get_repo),
):
    """删除媒体库（不可撤销）

    只有这个库在用的维度（没有别的媒体库引用它）随库一并删除，连同它下面的全部
    标签（取值及取值的后代）和这些标签的文件关联。与别的媒体库共用的维度保留，
    它下面在这个库范围内（范围目录含子目录、收录的文件类型）、且不在任何一个仍引用
    该维度的其他库范围内的文件关联解除；取值因此失去全部关联时连同子树一并删除，
    本来就没有关联的取值不动。文件本身不动。

    deleted_facet_ids 是一并删除的独占维度，按它们在库里的维度顺序；deleted_tag_ids 是
    实际删除的全部标签：独占维度在前，然后是它们的全部后代，最后是共用维度下被清空的
    取值子树；unlinked_files 是失去至少一条维度相关关联的文件数。结果与删除前
    GET /api/library/{id}/delete-preview 的预览一致。整个过程在一个事务里，失败时什么都不改。
    """
    try:
        deletion = repo.delete_media_library(library_id)
        if deletion is not None:
            repo.session.commit()
    except Exception:
        repo.session.rollback()
        raise
    if deletion is None:
        raise HTTPException(status_code=404, detail="媒体库不存在")
    if deletion.tag_ids or deletion.unlinked_files:
        repo.clear_all_caches()
    return LibraryDeleteResultDTO(
        success=True,
        deleted_facet_ids=list(deletion.facet_ids),
        deleted_tag_ids=list(deletion.tag_ids),
        unlinked_files=deletion.unlinked_files,
    )


@router.get("/{library_id}/delete-preview", response_model=LibraryDeletePreviewDTO)
@threaded
def get_delete_preview(
    library_id: int,
    repo: Repo = Depends(get_repo),
):
    """删除媒体库前的预览（只读，不改任何数据）

    与实际删除用同一份删除计划：deleted_facets 是随库删除的独占维度及各自随之删除的
    后代标签数，kept_facets 是与别的媒体库共用、保留下来的维度，两者都按库里的维度
    顺序；deleted_values 是将删除的非维度标签总数（独占维度的后代加上共用维度下被清空
    的取值子树）；unlinked_files 是将失去至少一条维度相关关联的文件数。
    """
    plan = repo.plan_media_library_deletion(library_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="媒体库不存在")
    names = {int(tag.id): tag.name for tag in repo.get_tags_by_ids([*plan.facet_ids, *plan.kept_facet_ids])}
    return LibraryDeletePreviewDTO(
        deleted_facets=[
            LibraryDeleteFacetDTO(id=facet_id, name=names.get(facet_id, ""), values=values)
            for facet_id, values in zip(plan.facet_ids, plan.facet_value_counts)
        ],
        kept_facets=[
            LibraryKeptFacetDTO(id=facet_id, name=names.get(facet_id, "")) for facet_id in plan.kept_facet_ids
        ],
        deleted_values=plan.deleted_values,
        unlinked_files=plan.unlinked_files,
    )


@router.get("/{library_id}/wall", response_model=FacetWallDTO)
@threaded
def get_facet_wall(
    library_id: int,
    facet_id: int,
    repo: Repo = Depends(get_repo),
):
    """取值墙：一个维度下有内容的全部取值及各自的条目数

    取值按条目数降序返回。分类维度附带封面拼图用的文件（ID，以及路径、大小与修改时间，
    前端据此在缩略图生成好之后自动换上）；人物维度用头像，不附带。total 是这个媒体库的条目总数。
    """
    library = _get_library_or_404(repo, library_id)
    if facet_id not in repo.get_library_facets_map([library_id])[library_id]:
        raise HTTPException(status_code=400, detail="这个维度不属于该媒体库")

    base_query = _library_query(repo.get_library_roots_map([library_id])[library_id], library)
    counts = repo.facet_value_counts([facet_id], base_query)[facet_id]
    facet = repo.session.get(Tag, facet_id)
    covers: dict[int, list[int]] = {}
    if counts and facet is not None and facet.facet_kind == "category":
        covers = repo.facet_value_covers(facet_id, base_query)

    # 拼图文件的路径、大小与修改时间一次查齐（每个取值最多 4 个）
    cover_ids = {file_id for ids in covers.values() for file_id in ids}
    cover_info: dict[int, ChildDirCoverDTO] = {}
    if cover_ids:
        rows = repo.session.execute(
            select(File.id, File.path, File.size, File.modified_at).where(File.id.in_(cover_ids))
        ).all()
        cover_info = {
            int(row.id): ChildDirCoverDTO(id=row.id, path=row.path, size=row.size or 0, modified_at=row.modified_at)
            for row in rows
        }

    values = [
        FacetValueDTO(
            tag_id=value_id,
            count=count,
            cover_file_ids=covers.get(value_id, []),
            cover_files=[cover_info[file_id] for file_id in covers.get(value_id, []) if file_id in cover_info],
        )
        for value_id, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]
    return FacetWallDTO(
        library_id=library_id,
        facet_id=facet_id,
        total=repo.count_search(base_query),
        values=values,
    )


@router.post("/{library_id}/summary", response_model=LibrarySummaryDTO)
@threaded
def get_library_summary(
    library_id: int,
    payload: LibrarySummaryRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """媒体库计数：当前条件下的条目数、未整理的条目数、各维度各取值的条目数

    facets 只列出当前条件下仍有内容的取值。界面目前只用不带条件的整库计数（维度条、
    取值页头的总数，以及交叉筛选条芯片上固定不变的数字与排序）；unsorted 不受当前条件影响。
    unsorted_facets 给未整理清单的维度芯片用（每个维度各缺多少条目），与 unsorted 在同一次
    扫描里算出，同样不受当前条件影响。
    """
    library = _get_library_or_404(repo, library_id)
    facet_ids = repo.get_library_facets_map([library_id])[library_id]
    roots = repo.get_library_roots_map([library_id])[library_id]
    unsorted, unsorted_facets = repo.count_missing_by_facet(
        facet_ids, roots, split_media_types(library.media_types)
    )

    query = _library_query(roots, library, payload.tag_groups, payload.text, payload.types)
    if query is None:
        return LibrarySummaryDTO(
            total=0,
            unsorted=unsorted,
            unsorted_facets=unsorted_facets,
            facets={facet_id: {} for facet_id in facet_ids},
        )
    return LibrarySummaryDTO(
        total=repo.count_search(query),
        unsorted=unsorted,
        unsorted_facets=unsorted_facets,
        facets=repo.facet_value_counts(facet_ids, query),
    )


@router.post("/{library_id}/facet-counts", response_model=LibraryFacetCountsDTO)
@threaded
def get_library_facet_counts(
    library_id: int,
    payload: LibraryFacetCountsRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """分面计数：不同维度按各自的条件统计各取值的条目数（只读）

    交叉筛选条用它决定每一行还列哪些取值：取值页所在的取值收窄每一行，附加条件只
    收窄别的维度，所以各维度的条件不同，一个 scope 是「这些维度按这组条件统计」。范围是库的
    范围目录与收录类型，条件语义同搜索的 tag_groups；带着取值任意后代标签的文件
    计入该取值。不属于这个库的维度跳过；同一维度出现在多个 scope 里时以第一个为准。

    Args:
        library_id: 媒体库 ID
        payload: 各组条件与要统计的维度
        repo: 数据访问层

    Returns:
        LibraryFacetCountsDTO，facets 里每个被统计的维度都有键，只含条目数大于 0 的取值

    Raises:
        HTTPException: 媒体库不存在（404）
    """
    library = _get_library_or_404(repo, library_id)
    known = set(repo.get_library_facets_map([library_id])[library_id])
    roots = repo.get_library_roots_map([library_id])[library_id]
    facets: dict[int, dict[int, int]] = {}
    for scope in payload.scopes:
        # 去重并保持请求里的顺序；已经在前面的 scope 里统计过的维度不再算
        wanted = [
            facet_id for facet_id in dict.fromkeys(scope.facet_ids)
            if facet_id in known and facet_id not in facets
        ]
        if not wanted:
            continue
        query = _library_query(roots, library, scope.tag_groups, payload.text, payload.types)
        if query is None:
            # 限定的类型与库收录的类型没有交集：不可能有结果
            facets.update({facet_id: {} for facet_id in wanted})
            continue
        facets.update(repo.facet_value_counts(wanted, query))
    return LibraryFacetCountsDTO(facets=facets)
