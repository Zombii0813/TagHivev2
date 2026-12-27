"""API 路由"""

from __future__ import annotations

from ..utils.file_names import validate_name

from ..utils.paths import path_prefix, path_range_prefix, is_within, normalized_path
from ..utils.ignore import should_ignore

import errno
import os
import time
from pathlib import Path
import shutil
from typing import List, Mapping
from mimetypes import guess_type

from fastapi import APIRouter, Body, Depends, HTTPException
from fastapi.responses import FileResponse
from .preview import PreviewResponse
from sqlalchemy.orm import Session, selectinload

from sqlalchemy import delete, select
from ..db import get_session, Repo
from ..db.repo import COVER_MODE_FILE_TYPES, _ascii_lower
from ..utils.file_types import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
from ..db.models import File, Tag, FileTag, MediaLibraryFacet
from ..db.session import NATURAL_COLLATION, natural_sort_key
from ..db.sorting import file_order
from ..core.search import SearchQuery
from ..core.indexer import build_file_meta
from ..services.scan_service import ScanService
from ..services.file_operations import trash_path, filesystem_transaction, serialized_filesystem
from ..services.cover_store import release_uploaded_cover
from .websocket import schedule_folder_tree_changed, schedule_libraries_changed
from .threaded import threaded
from .models import (
    FileDTO,
    FileDeleteResultDTO,
    FileImportRequestDTO,
    FileImportResultDTO,
    FileResolveRequestDTO,
    FileResolveResultDTO,
    FileSummaryDTO,
    MediaInfoDTO,
    TagDTO,
    TagCreateDTO,
    TagUpdateDTO,
    TagMergeRequestDTO,
    FacetMultiValueFilesDTO,
    FacetIssueSampleDTO,
    FacetIssuesDTO,
    FacetTidyResultDTO,
    MediaMetaUpdateDTO,
    SearchQueryDTO,
    SearchResultDTO,
    FileTagsUpdateDTO,
    ScanProgressDTO,
    WorkspaceDTO,
    FolderTreeDTO,
    FolderNodeDTO,
    FolderContentsDTO,
    ChildDirDTO,
    ChildDirCoverDTO,
    FolderInfoDTO,
    FolderCreateRequestDTO,
    FolderCreateResultDTO,
    FolderDeleteRequestDTO,
    FolderCoverRequestDTO,
    FolderCoverClearRequestDTO,
    FileRenameRequestDTO,
    FileMoveRequestDTO,
    FileCopyRequestDTO,
    FileBatchResultDTO,
    FolderMoveRequestDTO,
    FolderCopyRequestDTO,
    TagExportRequestDTO,
    TagExportResultDTO,
    ImportPreviewRequestDTO,
    ExportedTagDTO,
    FileMatchEntryDTO,
    ImportPreviewDTO,
    ImportRelocateRequestDTO,
    ImportCommitRequestDTO,
    ImportSummaryDTO,
)

router = APIRouter(prefix="/api")

# 标签名在同一父标签下唯一；新建、改名、移动撞名时统一返回这句
SIBLING_NAME_CONFLICT = "同级已存在同名标签"


def _build_unique_target_path(target_dir: Path, source_name: str) -> Path:
    """为导入文件生成不冲突的目标路径"""
    candidate = target_dir / source_name
    if not candidate.exists():
        return candidate

    stem = Path(source_name).stem
    suffix = Path(source_name).suffix
    counter = 1

    while True:
        candidate = target_dir / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def _workspace_tags_to_keep(tags, target_workspace: str | None):
    """跨工作区移动时挑出文件应保留的标签。

    标签的作用域入库时是 POSIX 写法，而前端传来的工作区路径来自系统对话框，
    在 Windows 上是反斜杠写法。两边都经 normalized_path 规范化（分隔符、大小写、
    结尾斜杠）后再比较，否则同一工作区内的移动也会被当成跨工作区，剥掉全部标签。

    Args:
        tags: 文件当前挂着的标签。
        target_workspace: 目标所在的工作区根；为空表示不做清理。

    Returns:
        需要保留的标签列表；target_workspace 为空时返回 None，表示原样保留。
    """
    if not target_workspace:
        return None
    target = normalized_path(target_workspace)
    return [t for t in tags if t.workspace is None or normalized_path(t.workspace) == target]


def _ensure_path_within_root(path: Path, root: Path) -> None:
    """确保路径位于指定根目录内。"""
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Path is outside workspace root") from exc


def _parse_roots(value: str) -> list[str]:
    """解析显式工作区范围，空数组表示无可见工作区。"""
    import json
    try:
        roots = json.loads(value)
        if not isinstance(roots, list) or not all(isinstance(root, str) for root in roots):
            raise ValueError("roots must be an array of paths")
        return [Path(root).as_posix() for root in roots]
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid workspace roots") from exc


# ========== 依赖注入 ==========

def get_db():
    """为路由提供会话，在开始发送响应前归还连接。"""
    db = get_session()
    try:
        yield db
    finally:
        db.close()


def get_repo(db: Session = Depends(get_db, scope="function")) -> Repo:
    """限路由函数内使用，避免暂停播放或多次拖动进度条时每个流都占用连接。"""
    return Repo(db)


# ========== 文件相关 API ==========

def _to_file_summary(
    row,
    tag_ids: List[int] | None = None,
    meta=None,
    cover_path: str | None = None,
) -> FileSummaryDTO:
    """把 File 行转为文件摘要 DTO。

    收敛所有构造点，避免新增字段时漏改某处（媒体元数据随列表下发，
    前端据此免去一次探测请求）。

    Args:
        row: File ORM 行对象。
        tag_ids: 显式指定标签 ID；为 None 时取自 row.tags。
            复制文件等场景副本不携带原标签，显式传 [] 以表达该语义。
        meta: 该文件的 MediaMeta 行；没有或不需要媒体信息时为 None。
        cover_path: 已解析好的封面路径（手动指定的，或同目录里按约定找到的）。

    Returns:
        FileSummaryDTO。
    """
    return FileSummaryDTO(
        id=row.id,
        name=row.name,
        path=row.path,
        type=row.type,
        size=row.size,
        modified_at=row.modified_at,
        duration=row.duration,
        width=row.width,
        height=row.height,
        bitrate=row.bitrate,
        tag_ids=tag_ids if tag_ids is not None else [t.id for t in row.tags],
        title=meta.title if meta is not None else None,
        year=meta.year if meta is not None else None,
        cover_path=cover_path,
        cover_custom=bool(meta is not None and meta.cover_path),
        cover_mode=meta.cover_mode if meta is not None else None,
    )


def _to_media_summaries(
    files: list, repo: Repo, tag_ids: Mapping[int, List[int]] | None = None
) -> List[FileSummaryDTO]:
    """把一批文件转成带片名、年份与封面的摘要，顺序与传入一致。

    Args:
        files: File ORM 行对象列表。
        repo: 数据访问层。
        tag_ids: 已经查好的 {文件 ID: [标签 ID]}；为 None 时取自各行的 tags 关系。

    Returns:
        文件摘要 DTO 列表。
    """
    meta_map = repo.get_media_meta_map([f.id for f in files])
    covers = repo.resolve_media_covers(files, meta_map)
    return [
        _to_file_summary(
            f,
            tag_ids=tag_ids.get(f.id, []) if tag_ids is not None else None,
            meta=meta_map.get(f.id),
            cover_path=covers.get(f.id),
        )
        for f in files
    ]


# 浏览维度的类型：person 用头像墙浏览，category 用封面拼图墙浏览
FACET_KINDS = ("person", "category")
FACET_NOT_TOP_LEVEL = "只有顶级标签可以设为浏览维度"
FACET_MULTI_NOT_FACET = "只有浏览维度可以设置取值能否交叉"
MEDIA_YEAR_MIN, MEDIA_YEAR_MAX = 1800, 2200


def _normalize_facet_kind(value: str | None) -> str | None:
    """校验浏览维度类型。

    Args:
        value: 请求里的 facet_kind；None 与空串都表示「不是浏览维度」。

    Returns:
        person、category 或 None。

    Raises:
        HTTPException: 取值不在允许范围内（400）。
    """
    kind = (value or "").strip() or None
    if kind is not None and kind not in FACET_KINDS:
        raise HTTPException(status_code=400, detail="facet_kind 只能是 person 或 category")
    return kind


def _normalize_cover_path(value: str | None) -> str | None:
    """校验头像或封面路径。

    Args:
        value: 请求里的路径；None 与空串都表示「没有」。

    Returns:
        POSIX 形式的路径，或 None。

    Raises:
        HTTPException: 路径非空但不是存在的本地文件（400）。
    """
    raw = (value or "").strip()
    if not raw:
        return None
    cover = Path(raw)
    if not cover.is_file():
        raise HTTPException(status_code=400, detail="封面图片不存在")
    return cover.as_posix()


def _validate_media_year(value: int | None) -> int | None:
    """校验年份。

    Args:
        value: 请求里的年份。

    Returns:
        原值。

    Raises:
        HTTPException: 年份不在 1800–2200 之间（400）。
    """
    if value is not None and not MEDIA_YEAR_MIN <= value <= MEDIA_YEAR_MAX:
        raise HTTPException(
            status_code=400,
            detail=f"年份只能是 {MEDIA_YEAR_MIN} 到 {MEDIA_YEAR_MAX} 之间的整数",
        )
    return value


def _to_search_query(query: SearchQueryDTO) -> SearchQuery:
    """把搜索请求 DTO 转成内部的搜索条件。

    收敛转换点：DTO 里的列表在这里统一转成元组（SearchQuery 不可变且用作缓存键），
    分页与 with_media_meta 这类只影响输出的字段不进入搜索条件。

    Args:
        query: 搜索请求 DTO 或它的子类。

    Returns:
        SearchQuery。
    """
    return SearchQuery(
        text=query.text,
        root=query.root,
        roots=tuple(query.roots) if query.roots is not None else None,
        types=tuple(query.types) if query.types else (),
        tags=tuple(query.tags) if query.tags else (),
        match_all_tags=query.match_all_tags,
        sort_by=query.sort_by,
        sort_desc=query.sort_desc,
        use_fts=query.use_fts,
        tag_groups=tuple(tuple(group) for group in query.tag_groups) if query.tag_groups else (),
        missing_facets=tuple(query.missing_facets) if query.missing_facets else (),
        include_title=query.include_title,
    )


def _build_search_result(query: SearchQueryDTO, repo: Repo) -> SearchResultDTO:
    """构建搜索结果（SQL 层分页，不全量加载）"""
    search_query = _to_search_query(query)

    limit = query.limit or 500
    offset = query.offset

    # 两条独立 SQL：COUNT(*) 获取总数（按数据版本号缓存），LIMIT/OFFSET 获取当页文件行
    total = repo.count_search(search_query)
    ordered = repo.search_page_files(search_query, offset=offset, limit=limit)

    # 转换为 DTO。摘要只要标签 ID，直接查关联表，不为每页几千条关联构造标签对象
    tag_ids = repo.get_tag_ids_map(f.id for f in ordered)
    if query.with_media_meta:
        # 媒体库：带上片名、年份与封面
        file_dtos = _to_media_summaries(ordered, repo, tag_ids)
    else:
        file_dtos = [_to_file_summary(f, tag_ids=tag_ids.get(f.id, [])) for f in ordered]

    return SearchResultDTO(
        files=file_dtos,
        total=total,
        has_more=offset + limit < total,
    )


@router.get("/files", response_model=SearchResultDTO)
@threaded
def search_files_get(
    query: SearchQueryDTO,
    repo: Repo = Depends(get_repo),
):
    """搜索文件 (GET)"""
    return _build_search_result(query, repo)


@router.post("/files", response_model=SearchResultDTO)
@threaded
def search_files_post(
    query: SearchQueryDTO,
    repo: Repo = Depends(get_repo),
):
    """搜索文件 (POST)"""
    return _build_search_result(query, repo)


@router.get("/files/{file_id}", response_model=FileDTO)
@threaded
def get_file(
    file_id: int,
    repo: Repo = Depends(get_repo),
):
    """获取文件详情"""
    file = repo.get_file_by_id(file_id)
    if not file:
        raise HTTPException(status_code=404, detail="File not found")

    tags = [TagDTO.from_orm(t) for t in file.tags]

    return FileDTO(
        id=file.id,
        path=file.path,
        name=file.name,
        ext=file.ext,
        size=file.size,
        type=file.type,
        hash=file.hash,
        modified_at=file.modified_at,
        created_at=file.created_at,
        updated_at=file.updated_at,
        tags=tags,
    )


@router.post("/files/resolve", response_model=FileResolveResultDTO)
@threaded
def resolve_files_by_paths(
    payload: FileResolveRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """按路径解析已入库文件，用于拖拽外部文件时快速匹配。"""
    normalized_paths = [Path(path).as_posix() for path in payload.paths if path]
    files = repo.get_files_by_paths(normalized_paths)
    file_map = {str(file.path): file for file in files}

    resolved_files = []
    missing_paths: list[str] = []

    for path in normalized_paths:
        file = file_map.get(path)
        if file is None:
            missing_paths.append(path)
            continue

        resolved_files.append(_to_file_summary(file))

    return FileResolveResultDTO(files=resolved_files, missing_paths=missing_paths)


@router.post("/files/import", response_model=FileImportResultDTO)
@threaded
def import_files_to_directory(
    payload: FileImportRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """将外部文件移动到目标目录并立即入库。"""
    target_dir = Path(payload.target_dir)
    if not target_dir.exists() or not target_dir.is_dir():
        raise HTTPException(status_code=400, detail="Target directory not found")

    with filesystem_transaction(repo) as changes:
        imported_files: list[FileSummaryDTO] = []

        for raw_path in payload.paths:
            if not raw_path:
                continue

            source_path = Path(raw_path)
            if not source_path.exists() or not source_path.is_file():
                raise HTTPException(status_code=400, detail=f"Invalid file path: {raw_path}")

            source_existing = repo.get_file_by_path(str(source_path))
            destination_path = _build_unique_target_path(target_dir, source_path.name)

            try:
                changes.append((source_path, destination_path))
                moved_path = Path(shutil.move(str(source_path), str(destination_path)))
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"Failed to move file: {raw_path} -> {exc}") from exc

            meta = build_file_meta(moved_path)
            existing = repo.get_file_by_path(str(moved_path))
            file_row = repo.upsert_file(
                meta,
                existing_id=(source_existing.id if source_existing else (existing.id if existing else None)),
            )

            imported_files.append(_to_file_summary(file_row))


    # 文件结构/数量变化，失效 folder_tree 缓存
    from ..core.query_cache import get_query_cache
    get_query_cache().invalidate_pattern("folder:tree:")
    schedule_folder_tree_changed()
    return FileImportResultDTO(files=imported_files, target_dir=target_dir.as_posix())


@router.put("/files/{file_id}/tags")
@threaded
def update_file_tags(
    file_id: int,
    update: FileTagsUpdateDTO,
    repo: Repo = Depends(get_repo),
):
    """更新文件标签

    浏览维度本身不能加给文件（返回 400）。文件原来就带着的维度关联（历史数据）
    不算新加：replace 模式下随请求保留或移除，不影响改别的标签。
    新加的是不可交叉维度的取值时，替换文件在该维度下原有的取值；响应的 tag_ids
    是文件现在的全部标签，removed_tag_ids 是被替换掉的。
    """
    file = repo.get_file_by_id(file_id)
    if not file:
        raise HTTPException(status_code=404, detail="File not found")

    tags = repo.get_tags_by_ids(update.tag_ids)
    tag_map = {t.id: t for t in tags}
    wanted = [tag_map[tid] for tid in dict.fromkeys(update.tag_ids) if tid in tag_map]

    removed: list[int] = []
    try:
        if update.mode == "replace":
            # 先拿掉请求里没有的，再补上缺的：原有的标签不经过「新加」的校验
            wanted_ids = {tag.id for tag in wanted}
            for tag in [t for t in file.tags if t.id not in wanted_ids]:
                repo.remove_tag_from_file(file, tag)
            removed = repo.attach_tags(file, wanted)
        elif update.mode == "add":
            removed = repo.attach_tags(file, wanted)
        elif update.mode == "remove":
            for tag in wanted:
                repo.remove_tag_from_file(file, tag)
        repo.session.commit()
    except ValueError as exc:
        repo.session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "tag_ids": sorted(int(t.id) for t in file.tags), "removed_tag_ids": removed}


@router.put("/files/{file_id}/media-meta", response_model=FileSummaryDTO)
@threaded
def update_media_meta(
    file_id: int,
    payload: MediaMetaUpdateDTO,
    repo: Repo = Depends(get_repo),
):
    """修改文件的片名、年份、封面、封面来源

    只修改请求里出现的字段，显式传 null 或空串表示清空；四项都清空后
    该文件不再保留媒体信息。返回更新后的文件摘要。

    cover_mode 传 'thumbnail' 表示固定用视频自身截图作封面（只允许视频，否则 400），
    同时清掉手动封面；它与非空的 cover_path 不能同时给（400）。传 cover_path
    （含 null，即恢复默认）会把封面来源改回默认。封面被更换、清除或改用截图后，
    原来那张如果是上传进数据目录 covers/ 或 stills/ 的图、且已经没有任何地方在用，随之删除。
    """
    file = repo.get_file_by_id(file_id)
    if not file:
        raise HTTPException(status_code=404, detail="File not found")

    fields: dict = {}
    if "title" in payload.model_fields_set:
        fields["title"] = payload.title
    if "year" in payload.model_fields_set:
        fields["year"] = _validate_media_year(payload.year)
    if "cover_mode" in payload.model_fields_set:
        if payload.cover_mode is not None and file.type not in COVER_MODE_FILE_TYPES:
            raise HTTPException(status_code=400, detail="只有视频可以使用自身截图作封面")
        if (
            payload.cover_mode is not None
            and "cover_path" in payload.model_fields_set
            and (payload.cover_path or "").strip()
        ):
            raise HTTPException(status_code=400, detail="不能同时指定封面图片和使用视频截图")
        fields["cover_mode"] = payload.cover_mode
    if "cover_path" in payload.model_fields_set:
        fields["cover_path"] = _normalize_cover_path(payload.cover_path)

    old_meta = repo.get_media_meta_map([file_id]).get(file_id)
    old_cover = old_meta.cover_path if old_meta else None
    try:
        updated = repo.set_media_meta(file_id, fields)
    except ValueError as exc:
        repo.session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    repo.session.commit()
    new_cover = updated.cover_path if updated is not None else None
    if old_cover and old_cover != new_cover:
        release_uploaded_cover(repo.session, old_cover)
    return _to_media_summaries([file], repo)[0]


@router.get("/files/{file_id}/media-info", response_model=MediaInfoDTO)
@threaded
def get_file_media_info(
    file_id: int,
    refresh: bool = False,
    repo: Repo = Depends(get_repo),
):
    """获取视频/音频的时长、分辨率与比特率（惰性探测 + 落库缓存）。

    扫描阶段不做媒体探测（逐文件解封装在万级文件量下开销过大），首次查看文件详情时
    才实际探测并把结果写回 files 表；后续命中缓存直接返回。探测失败也会打标记，
    避免对损坏或不受支持的文件反复重试。

    Args:
        file_id: 文件 ID。
        refresh: 为 true 时忽略缓存强制重新探测。

    Returns:
        MediaInfoDTO；非媒体文件或探测不到时各字段为 None。

    Raises:
        HTTPException: 文件记录不存在（404）。
    """
    from app.utils.media_info import extract_media_info, is_media_file, is_readable

    file_row = repo.get_file_by_id(file_id)
    if not file_row:
        raise HTTPException(status_code=404, detail="File not found")

    # 命中缓存：已探测过且非强制刷新
    if file_row.media_probed and not refresh:
        return MediaInfoDTO(
            file_id=file_id,
            duration=file_row.duration,
            width=file_row.width,
            height=file_row.height,
            bitrate=file_row.bitrate,
        )

    file_path = Path(file_row.path)
    # 结束只读事务，慢盘访问和 PyAV 探测期间不占用连接。写回时会自动开启新事务。
    repo.session.rollback()
    # 非媒体文件或文件已不在磁盘上：直接返回空结果，不落库（避免掩盖后续文件恢复）
    if not is_media_file(file_path) or not file_path.exists():
        return MediaInfoDTO(file_id=file_id)

    info = extract_media_info(file_path)
    # 暂时读不了（被其他程序独占、磁盘断开）：不落库，之后还能再读
    if info.is_empty and not is_readable(file_path):
        return MediaInfoDTO(file_id=file_id)
    repo.update_media_info(
        file_id,
        duration=info.duration,
        width=info.width,
        height=info.height,
        bitrate=info.bitrate,
    )
    repo.session.commit()

    return MediaInfoDTO(
        file_id=file_id,
        duration=info.duration,
        width=info.width,
        height=info.height,
        bitrate=info.bitrate,
    )


@router.get("/files/{file_id}/preview")
@threaded
def get_file_preview(
    file_id: int,
    repo: Repo = Depends(get_repo),
):
    """获取文件预览（用于视频播放）"""
    file = repo.get_file_by_id(file_id)
    if not file:
        raise HTTPException(status_code=404, detail="File not found")

    file_path = Path(file.path)
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    # 猜测 MIME 类型
    mime_type, _ = guess_type(file.path)

    # 根据文件扩展名设置默认 MIME 类型
    if not mime_type:
        ext = file.ext.lower() if file.ext else ''
        mime_mapping = {
            '.mp4': 'video/mp4',
            '.webm': 'video/webm',
            '.ogg': 'video/ogg',
            '.ogv': 'video/ogg',
            '.mov': 'video/quicktime',
            '.avi': 'video/x-msvideo',
            '.mkv': 'video/x-matroska',
            '.flv': 'video/x-flv',
            '.f4v': 'video/x-f4v',
            '.m4v': 'video/x-m4v',
            '.3gp': 'video/3gpp',
            '.wmv': 'video/x-ms-wmv',
            '.asf': 'video/x-ms-asf',
            '.mpg': 'video/mpeg',
            '.mpeg': 'video/mpeg',
            '.m2v': 'video/mpeg',
            '.ts': 'video/mp2t',
            '.m2ts': 'video/mp2t',
            '.mts': 'video/mp2t',
            '.vob': 'video/mpeg',
        }
        mime_type = mime_mapping.get(ext, 'application/octet-stream')

    response = PreviewResponse if os.name == "nt" else FileResponse
    return response(
        path=str(file_path),
        media_type=mime_type,
        filename=file.name,
        headers={
            "Accept-Ranges": "bytes",
        }
    )


@router.get("/files/{file_id}/transcode")
@threaded
def transcode_file(
    file_id: int,
    repo: Repo = Depends(get_repo),
):
    """把浏览器无法原生播放的视频进程内转封装/转码为 fragmented MP4 流式返回。

    用于 .ts / .rmvb / .wmv / .vob 等非原生格式的在线播放：H.264+AAC 源走流拷贝
    （几乎零开销），其余实时转码为 libx264/aac。前端对非原生格式改用此端点。
    """
    from fastapi.responses import StreamingResponse
    from app.utils.video_stream import stream_fmp4

    file = repo.get_file_by_id(file_id)
    if not file:
        raise HTTPException(status_code=404, detail="File not found")

    file_path = Path(file.path)
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="File not found on disk")

    try:
        generator = stream_fmp4(file_path)
    except RuntimeError as exc:
        # PyAV 缺失或无视频流：415 Unsupported Media Type
        raise HTTPException(status_code=415, detail=str(exc))

    return StreamingResponse(
        generator,
        media_type="video/mp4",
        headers={
            # fMP4 渐进式流不支持任意 Range，显式声明 none 避免浏览器发 Range 请求
            "Accept-Ranges": "none",
            "Cache-Control": "no-store",
        },
    )


def _name_stem_key(name: str) -> str:
    """取文件名的主文件名并转小写，用于同名封面匹配。

    规则与 Repo.resolve_media_covers 一致：去掉最后一个点及其后的部分，
    点在开头或结尾时整个名字就是主文件名；只把 ASCII 字母转小写，与 SQLite lower() 一致。

    Args:
        name: 不含路径的文件名

    Returns:
        小写化的主文件名
    """
    dot = name.rfind(".")
    return _ascii_lower(name[:dot] if 0 < dot < len(name) - 1 else name)


def _name_extension(name: str) -> str:
    """取文件名的小写扩展名（不含点），没有扩展名时返回空串。

    Args:
        name: 不含路径的文件名

    Returns:
        小写扩展名
    """
    dot = name.rfind(".")
    return name[dot + 1:].lower() if 0 < dot < len(name) - 1 else ""


def _companion_cover_images(source: Path, *, deleting: bool) -> list[Path]:
    """以磁盘为准，找出同目录下同主文件名的图片，排除源文件自身。

    Args:
        source: 源文件路径，删除时视频已移出原位。
        deleting: 删除时保留其他同名视频共用的图片，读目录失败时跳过；
            重命名时必须能完整列出同名图片。

    Returns:
        按文件名排序的同名图片路径。
    """
    stem = _name_stem_key(source.name)
    images: list[Path] = []
    try:
        entries = list(os.scandir(source.parent))
    except OSError:
        if deleting:
            return []
        raise
    for entry in entries:
        if _name_stem_key(entry.name) != stem or Path(entry.path) == source:
            continue
        try:
            # is_file() 会跟随符号链接判断目标类型；目录（含指向目录的链接、联接）一律跳过
            if not entry.is_file():
                continue
        except OSError:
            if deleting:
                continue
            raise
        extension = _name_extension(entry.name)
        if extension in IMAGE_EXTENSIONS:
            images.append(Path(entry.path))
        elif deleting and extension in VIDEO_EXTENSIONS:
            # 还有别的同名视频：图片仍是它的封面，保留
            return []
    return sorted(images, key=lambda path: path.name)


@router.delete("/files/{file_id}", response_model=FileDeleteResultDTO)
@threaded
@serialized_filesystem
def delete_file(
    file_id: int,
    with_cover: bool = False,
    repo: Repo = Depends(get_repo),
):
    """删除文件（移至回收站）。

    Args:
        file_id: 文件 ID
        with_cover: 为真且目标是视频时，连带把同目录下同主文件名的图片（视频封面）移入回收站；
            同目录还有别的同名视频时保留图片。封面移入回收站失败不影响视频的删除，
            失败的图片保留索引并在 cover_failures 里报出
        repo: 数据访问对象

    Returns:
        删除结果，含连带删除的封面信息

    Raises:
        HTTPException: 文件不存在（404）或视频本身移入回收站失败（409）
    """
    file = repo.get_file_by_id(file_id)
    if not file:
        raise HTTPException(status_code=404, detail="File not found")
    file_path = Path(file.path)
    is_video = file.type == "video"
    parent_dir = file.parent_dir
    if file_path.exists():
        try:
            trash_path(file_path)
        except Exception as exc:
            raise HTTPException(status_code=409, detail=f"移至回收站失败，索引已保留: {exc}") from exc

    removed_ids: list[int] = [file_id]
    result = FileDeleteResultDTO()
    if with_cover and is_video:
        images = _companion_cover_images(file_path, deleting=True)
        indexed: dict[str, int] = {}
        if images and parent_dir is not None:
            from sqlalchemy import func

            # 已入库的同名图片：同目录、按小写文件名匹配（与 SQLite lower() 一致）
            rows = repo.session.execute(
                select(File.id, File.name).where(
                    File.parent_dir == parent_dir,
                    func.lower(File.name).in_([_ascii_lower(image.name) for image in images]),
                )
            ).all()
            indexed = {_ascii_lower(str(name)): int(row_id) for row_id, name in rows}
        for image in images:
            try:
                trash_path(image)
            except Exception:
                result.cover_failures.append(image.as_posix())
                continue
            result.removed_covers.append(image.as_posix())
            image_id = indexed.get(_ascii_lower(image.name))
            if image_id is not None:
                result.removed_cover_ids.append(image_id)
                removed_ids.append(image_id)

    # 删除数据库记录（视频与连带删除的封面同一次提交）
    repo.delete_files(removed_ids)
    repo.session.commit()
    # 文件数量变化，失效 folder_tree 缓存
    from ..core.query_cache import get_query_cache
    get_query_cache().invalidate_pattern("folder:tree:")
    schedule_folder_tree_changed()
    return result


def _rename_with_retry(source: Path, target: Path) -> None:
    """等待 Windows 释放刚断开的预览句柄，其他错误立即上抛。

    Args:
        source: 原文件路径。
        target: 同目录下的新路径。
    """
    for delay in (0.05, 0.1, 0.2, 0.4):
        try:
            source.rename(target)
            return
        except OSError as exc:
            if getattr(exc, "winerror", None) != 32:
                raise
            time.sleep(delay)
    source.rename(target)


def _rename_plan(source: Path, target: Path, with_cover: bool) -> list[tuple[Path, Path]]:
    """在改动磁盘前检查整组目标，防止改名覆盖其他文件。

    Args:
        source: 原文件路径。
        target: 校验过文件名的目标路径。
        with_cover: 是否同步改名同目录同名图片。

    Returns:
        以主文件开头的原路径、目标路径对。
    """
    plan = [(source, target)]
    if with_cover and source.stem != target.stem:
        for image in _companion_cover_images(source, deleting=False):
            dest = image.with_name(target.stem + image.suffix)
            if dest.name != image.name:
                plan.append((image, dest))

    targets: set[Path] = set()
    for old, new in plan:
        if new in targets or (os.path.lexists(new) and not (
            os.name == "nt" and old == new and old.samefile(new)
        )):
            raise HTTPException(status_code=400, detail=f"目标文件已存在或重名：{new.name}")
        targets.add(new)
    return plan


@router.put("/files/{file_id}/rename", response_model=FileSummaryDTO)
@threaded
@serialized_filesystem
def rename_file(
    file_id: int,
    payload: FileRenameRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """重命名文件（磁盘 + 数据库）"""
    try:
        new_name = validate_name(payload.new_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    file = repo.get_file_by_id(file_id)
    if not file:
        raise HTTPException(status_code=404, detail="File not found")

    old_path = Path(file.path)
    new_path = old_path.parent / new_name

    with filesystem_transaction(repo) as changes:
        try:
            source = old_path
            plan = _rename_plan(old_path, new_path, payload.with_cover)
            for source, target in plan:
                _rename_with_retry(source, target)
                # 只补偿已完成的改名，不能误删其他进程刚创建的同名文件。
                changes.append((source, target))
                row = file if source == old_path else repo.get_file_by_path(source.as_posix())
                if row is not None:
                    repo.upsert_file(build_file_meta(target), existing_id=row.id)
            if payload.with_cover:
                repo.rename_cover_paths(plan)
        except OSError as exc:
            if getattr(exc, "winerror", None) == 32:
                raise HTTPException(status_code=409, detail=f"「{source.name}」仍被占用，关闭占用它的程序后重试") from exc
            raise HTTPException(status_code=500, detail=f"Failed to rename file: {exc}") from exc

    # 重命名仅改变文件名，不影响目录结构本身，但 folder_tree 节点文件计数无变化；
    # 仍然失效，避免 file_count 缓存与实际不一致（旧文件名/新文件名属同一目录）
    from ..core.query_cache import get_query_cache
    get_query_cache().invalidate_pattern("folder:tree:")

    return _to_media_summaries([file], repo)[0] if payload.with_cover else _to_file_summary(file)


def move_files_to_dir(
    repo: Repo,
    file_ids: List[int],
    target_dir: Path,
    target_workspace: str | None,
) -> list[FileSummaryDTO]:
    """把已入库文件移动到指定目录，保留文件 id 与标签（/api/files/move 与外部粘贴移动共用）。

    跨工作区移动时，源文件原本携带的、属于其它工作区的标签关联会被解除。不存在的记录、
    磁盘上已不存在的文件、本来就在目标目录里的文件都跳过。

    Args:
        repo: 独占当前请求的数据库仓储
        file_ids: 待移动文件 ID 列表
        target_dir: 目标目录
        target_workspace: 目标目录所在的工作区根；为空表示不做工作区标签清理

    Returns:
        实际移动了的文件摘要

    Raises:
        HTTPException: 目标目录不存在（400）、移动失败（500，原始异常挂在 __cause__ 上）
    """
    if not target_dir.exists() or not target_dir.is_dir():
        raise HTTPException(status_code=400, detail="Target directory not found")

    target_workspace = (target_workspace or "").strip() or None

    with filesystem_transaction(repo) as changes:
        moved_files: list[FileSummaryDTO] = []

        for file_id in file_ids:
            file = repo.get_file_by_id(file_id)
            if not file:
                continue

            source_path = Path(file.path)
            if not source_path.exists():
                continue

            # 目标路径与源路径相同时跳过
            if source_path.parent.resolve() == target_dir.resolve():
                continue

            dest_path = _build_unique_target_path(target_dir, source_path.name)

            try:
                changes.append((source_path, dest_path))
                shutil.move(str(source_path), str(dest_path))
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"Failed to move file: {exc}") from exc

            meta = build_file_meta(dest_path)
            file_row = repo.upsert_file(meta, existing_id=file.id)

            # 跨工作区移动时清理不属于目标工作区的标签关联
            kept_tags = _workspace_tags_to_keep(file_row.tags, target_workspace)
            if kept_tags is not None and len(kept_tags) != len(file_row.tags):
                file_row.tags = kept_tags

            moved_files.append(_to_file_summary(file_row))


    # 文件结构/数量变化，失效 folder_tree 缓存
    from ..core.query_cache import get_query_cache
    get_query_cache().invalidate_pattern("folder:tree:")
    schedule_folder_tree_changed()
    return moved_files


@router.post("/files/move", response_model=FileBatchResultDTO)
@threaded
def move_files(
    payload: FileMoveRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """将文件移动到指定目录（支持跨工作区）

    跨工作区移动时，源文件原本携带的、属于其它工作区的标签关联会被解除；
    目标工作区下不存在的标签则会被剥离，避免出现"文件出现在新工作区却被旧工作区标签反向匹配"的语义混乱。
    """
    target_dir = Path(payload.target_dir)
    moved_files = move_files_to_dir(repo, payload.file_ids, target_dir, payload.target_workspace)
    return FileBatchResultDTO(files=moved_files, target_dir=target_dir.as_posix())


@router.post("/files/copy", response_model=FileBatchResultDTO)
@threaded
def copy_files(
    payload: FileCopyRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """复制文件到指定目录（副本入库，不含原标签）"""
    target_dir = Path(payload.target_dir)
    if not target_dir.exists() or not target_dir.is_dir():
        raise HTTPException(status_code=400, detail="Target directory not found")

    with filesystem_transaction(repo) as changes:
        copied_files: list[FileSummaryDTO] = []

        for file_id in payload.file_ids:
            file = repo.get_file_by_id(file_id)
            if not file:
                continue

            source_path = Path(file.path)
            if not source_path.exists():
                continue

            dest_path = _build_unique_target_path(target_dir, source_path.name)

            try:
                changes.append((None, dest_path))
                shutil.copy2(str(source_path), str(dest_path))
            except Exception as exc:
                raise HTTPException(status_code=500, detail=f"Failed to copy file: {exc}") from exc

            meta = build_file_meta(dest_path)
            # 副本作为全新记录入库（不传 existing_id）
            file_row = repo.upsert_file(meta)
            copied_files.append(_to_file_summary(file_row, tag_ids=[]))


    # 文件结构/数量变化，失效 folder_tree 缓存
    from ..core.query_cache import get_query_cache
    get_query_cache().invalidate_pattern("folder:tree:")
    schedule_folder_tree_changed()
    return FileBatchResultDTO(files=copied_files, target_dir=target_dir.as_posix())


# ========== 标签相关 API ==========

def _free_sibling_name(name: str, label: str, taken) -> str:
    """给提升后要改名的标签找一个同级没人用的名字：「名字（原父标签名）」，重了再加序号。

    Args:
        name: 原名
        label: 区分用的标签名（被删除的父标签）
        taken: 判断某个名字在目的层级是否已被占用的函数

    Returns:
        不冲突的新名字
    """
    candidate = f"{name}（{label}）"
    number = 2
    while taken(candidate):
        candidate = f"{name}（{label}）{number}"
        number += 1
    return candidate


def _to_tag_dto(tag, file_count: int = 0) -> TagDTO:
    """把 Tag 行转为标签 DTO。

    收敛构造点，新增字段时只改这一处。

    Args:
        tag: Tag ORM 行对象。
        file_count: 该标签关联的文件数，由调用方按各自的口径算好。

    Returns:
        TagDTO。
    """
    return TagDTO(
        id=tag.id,
        name=tag.name,
        color=tag.color,
        icon=tag.icon,
        description=tag.description,
        parent_id=tag.parent_id,
        created_at=tag.created_at,
        file_count=file_count,
        facet_kind=tag.facet_kind,
        facet_multi=tag.facet_multi is not False,
        cover_path=tag.cover_path,
        workspace=tag.workspace,
    )


@router.get("/tags", response_model=List[TagDTO])
@threaded
def list_tags(
    root: str | None = None,
    roots: str | None = None,
    repo: Repo = Depends(get_repo),
):
    """获取所有标签

    Args:
        root: 可选的工作目录路径，用于过滤标签的工作空间
    """
    tags = repo.list_tags(root=root)
    if roots is not None and not root:
        from sqlalchemy import or_, func
        scopes = _parse_roots(roots)
        tags = [tag for tag in tags if tag.workspace is None or tag.workspace in scopes]
        condition = or_(*(path_prefix(File.path, scope) for scope in scopes)) if scopes else False
        counts = dict(repo.session.execute(select(FileTag.tag_id, func.count()).join(File).where(condition).group_by(FileTag.tag_id)).all())
        for tag in tags:
            tag._file_count = counts.get(tag.id, 0)
    # 使用动态属性 _file_count（由 list_tags 方法设置）
    return [_to_tag_dto(tag, getattr(tag, '_file_count', 0)) for tag in tags]


@router.post("/tags", response_model=TagDTO)
@threaded
def create_tag(
    spec: TagCreateDTO,
    repo: Repo = Depends(get_repo),
):
    """创建标签

    标签按工作目录隔离；同一父标签下名称唯一，不同父标签下可以同名
    （例如「导演 › 周星驰」与「演员 › 周星驰」）。子标签与父标签同属一个作用域，
    请求里的 workspace 只对顶级标签有效。
    facet_kind 非空表示把它设为媒体库的浏览维度，只有顶级标签可以设；媒体库可以
    跨工作区，所以维度一律建成全局标签。维度下只有一层取值，取值下面不能再建子标签。
    facet_multi 只能和 facet_kind 一起传，表示维度的取值能否交叉，省略时为可交叉；
    普通标签带 facet_multi 返回 400。
    """
    from ..core.tag_manager import TagSpec

    facet_kind = _normalize_facet_kind(spec.facet_kind)
    if facet_kind and spec.parent_id:
        raise HTTPException(status_code=400, detail=FACET_NOT_TOP_LEVEL)
    if spec.facet_multi is not None and not facet_kind:
        raise HTTPException(status_code=400, detail=FACET_MULTI_NOT_FACET)
    cover_path = _normalize_cover_path(spec.cover_path)

    parent_id = spec.parent_id or None
    workspace = Path(spec.workspace).as_posix() if spec.workspace else None
    parent = repo.session.get(Tag, parent_id) if parent_id is not None else None
    if parent is not None:
        workspace = parent.workspace
    if facet_kind:
        workspace = None

    try:
        repo.validate_tag_parent(parent_id, workspace)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    # 只在同一父标签下查重
    if repo.get_sibling_tag(spec.name, workspace, parent_id) is not None:
        raise HTTPException(status_code=409, detail=SIBLING_NAME_CONFLICT)

    tag = repo.create_tag(TagSpec(
        name=spec.name,
        color=spec.color,
        icon=spec.icon,
        description=spec.description,
    ), workspace=workspace, parent_id=parent_id)
    tag.facet_kind = facet_kind
    tag.facet_multi = spec.facet_multi is not False if facet_kind else True
    tag.cover_path = cover_path
    repo.session.commit()

    return _to_tag_dto(tag, 0)


@router.get("/tags/{tag_id}", response_model=TagDTO)
@threaded
def get_tag(
    tag_id: int,
    repo: Repo = Depends(get_repo),
):
    """获取标签详情"""
    tags = repo.get_tags_by_ids([tag_id])
    if not tags:
        raise HTTPException(status_code=404, detail="Tag not found")

    tag = tags[0]
    return _to_tag_dto(tag, len(tag.files))


@router.get("/tags/{tag_id}/multi-value-files", response_model=FacetMultiValueFilesDTO)
@threaded
def get_multi_value_files(
    tag_id: int,
    repo: Repo = Depends(get_repo),
):
    """统计在这个维度下有两个及以上取值的文件数，供切换为不可交叉前提示

    历史数据里取值下面更深的标签归到所属取值上，同一取值子树只算一个。

    Args:
        tag_id: 维度标签 ID
        repo: 数据访问层

    Returns:
        文件数

    Raises:
        HTTPException: 标签不存在（404），或不是浏览维度（400）
    """
    tag = repo.session.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="Tag not found")
    if not repo.is_facet(tag):
        raise HTTPException(status_code=400, detail="不是浏览维度")
    return FacetMultiValueFilesDTO(files=repo.count_multi_value_files(tag_id))


@router.put("/tags/{tag_id}", response_model=TagDTO)
@threaded
def update_tag(
    tag_id: int,
    update: TagUpdateDTO,
    repo: Repo = Depends(get_repo),
):
    """更新标签

    parent_id、facet_kind、cover_path 三个字段省略时不改，显式传 null 表示清除。
    facet_kind 被清除时，这个标签同时从所有媒体库的维度列表里移除，facet_multi
    恢复为可交叉。facet_multi 省略或传 null 都不改，只有维度可以设（否则 400）；
    切换为不可交叉时不删除任何已有关联，之后给文件加新取值时才替换。

    浏览维度的约束：设为维度的标签不能直接挂着文件、下面不能有不止一层子标签；
    维度与取值是全局标签，所以设为维度、或挪到某个维度下面成为取值时，
    标签（连同子标签）改为全局标签。反过来，全局标签挪到某个工作区的标签下面时，
    子树挂着的文件都在那个工作区里才行，标签（连同子标签）随之改为那个工作区的标签。
    父级只在真的变了时才按层级规则校验，历史数据里不合规的标签照样能改名、改颜色。
    头像或封面被更换、清除后，原来那张如果是上传进数据目录 covers/ 的图、且已经
    没有任何地方在用，随之删除。
    """
    tags = repo.get_tags_by_ids([tag_id])
    if not tags:
        raise HTTPException(status_code=404, detail="Tag not found")

    tag = tags[0]
    # 先完成全部校验再赋值：校验失败时不留下改了一半的对象
    parent_changed = "parent_id" in update.model_fields_set
    new_parent = (update.parent_id or None) if parent_changed else tag.parent_id
    parent_moved = new_parent != tag.parent_id
    new_name = update.name if update.name is not None else tag.name
    kind_changed = "facet_kind" in update.model_fields_set
    new_kind = _normalize_facet_kind(update.facet_kind) if kind_changed else tag.facet_kind
    cover_changed = "cover_path" in update.model_fields_set
    if new_kind and new_parent is not None:
        raise HTTPException(status_code=400, detail=FACET_NOT_TOP_LEVEL)
    multi_changed = "facet_multi" in update.model_fields_set and update.facet_multi is not None
    if multi_changed and not new_kind:
        raise HTTPException(status_code=400, detail=FACET_MULTI_NOT_FACET)

    # 新的作用域：成为维度、或挪到维度下面成为取值时改为全局，其余不变
    new_scope = tag.workspace
    if new_kind:
        new_scope = None
    elif parent_moved and new_parent is not None:
        target_parent = repo.session.get(Tag, new_parent)
        if repo.is_facet(target_parent):
            new_scope = None
        elif tag.workspace is None and target_parent is not None and target_parent.workspace is not None:
            # 全局标签挪进工作区的标签树：文件都在那个工作区里才能改作用域
            outside = repo.count_subtree_files_outside(tag.id, target_parent.workspace)
            if outside:
                raise HTTPException(
                    status_code=400,
                    detail=f"「{tag.name}」是全局标签，有 {outside} 个文件不在工作区「{target_parent.workspace}」里，"
                    "不能挪进这个工作区的标签树",
                )
            new_scope = target_parent.workspace
    try:
        if parent_moved:
            repo.validate_tag_parent(new_parent, new_scope, tag.id)
        if new_kind and not tag.facet_kind:
            repo.check_facet_candidate(tag)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    new_cover = _normalize_cover_path(update.cover_path) if cover_changed else tag.cover_path
    if new_name != tag.name or parent_moved or new_scope != tag.workspace:
        sibling = repo.get_sibling_tag(new_name, new_scope, new_parent)
        if sibling is not None and sibling.id != tag.id:
            raise HTTPException(status_code=409, detail=SIBLING_NAME_CONFLICT)

    if update.name is not None:
        tag.name = update.name
    if update.color is not None:
        tag.color = update.color
    if update.icon is not None:
        tag.icon = update.icon
    if update.description is not None:
        tag.description = update.description
    if parent_changed:
        tag.parent_id = new_parent
    if kind_changed:
        tag.facet_kind = new_kind
        if new_kind is None:
            # 不再是浏览维度：同一事务内从所有媒体库的维度列表里移除；
            # 取值能否交叉恢复默认，免得以后再设为维度时沿用旧设置
            repo.session.execute(delete(MediaLibraryFacet).where(MediaLibraryFacet.tag_id == tag.id))
            tag.facet_multi = True
    if multi_changed:
        # 切换为不可交叉时不删除已有关联，多值残留留给用户处理
        tag.facet_multi = bool(update.facet_multi)
    old_cover = tag.cover_path
    if cover_changed:
        tag.cover_path = new_cover
    if new_scope != tag.workspace:
        repo.move_subtree_to_scope(tag.id, new_scope)

    repo.session.commit()
    if cover_changed and old_cover and old_cover != new_cover:
        # 换下来的头像或封面若是上传图、且已没人在用，随之删除
        release_uploaded_cover(repo.session, old_cover)

    return _to_tag_dto(tag, len(tag.files))


@router.post("/tags/delete")
@threaded
def delete_tags_atomic(payload: dict = Body(...), repo: Repo = Depends(get_repo)):
    """在一个事务内删除标签并提升子层级，或删除全部后代。

    promote 模式下，被提升的子标签若与目的层级的标签同名（标签名在同一父标签下
    唯一），两者合并：文件关联取并集，子标签改挂过去。合并的每一对列在响应的
    merged 中，形如 [[被合并的标签 id, 保留的标签 id], ...]。合并会违反浏览维度的
    限制时（例如同名的是维度，而被提升的标签挂着文件），不合并，改名为「名字（原父
    标签名）」后提升，列在 renamed 中，形如 [[标签 id, 新名字], ...]。
    """
    ids = payload.get("ids", [])
    if not isinstance(ids, list) or not all(isinstance(value, int) for value in ids):
        raise HTTPException(status_code=400, detail="Invalid tag ids")
    mode = payload.get("mode", "promote")
    if mode not in ("promote", "descendants"):
        raise HTTPException(status_code=400, detail="Invalid deletion mode")
    tags = list(repo.session.scalars(select(Tag)))
    by_id = {tag.id: tag for tag in tags}
    deleted = set(ids) & by_id.keys()
    merges: list[tuple[int, int]] = []
    renamed: list[list] = []
    if mode == "descendants":
        while True:
            expanded = deleted | {tag.id for tag in tags if tag.parent_id in deleted}
            if expanded == deleted:
                break
            deleted = expanded
    else:
        # 改动层级之前记下每个标签原来的深度，用于给合并排序
        original_parent = {tag.id: tag.parent_id for tag in tags}

        def original_depth(tag_id: int) -> int:
            """标签在改动前的层级深度，顶级为 0。"""
            depth, seen, current = 0, {tag_id}, original_parent.get(tag_id)
            while current is not None and current not in seen:
                seen.add(current)
                depth += 1
                current = original_parent.get(current)
            return depth

        # 同级名称占用表：只登记不会被删除的标签
        occupied = {
            (tag.workspace, tag.parent_id, tag.name): tag.id
            for tag in tags if tag.id not in deleted
        }
        for tag in tags:
            if tag.id in deleted or tag.parent_id not in deleted:
                continue
            parent_id = tag.parent_id
            visited = {tag.id}
            while parent_id in deleted:
                if parent_id in visited:
                    raise HTTPException(status_code=400, detail="Cyclic tag hierarchy")
                visited.add(parent_id)
                parent_id = by_id[parent_id].parent_id
            key = (tag.workspace, parent_id, tag.name)
            occupant = occupied.get(key)
            if occupant is not None and occupant != tag.id:
                repo.session.flush()
                if repo.merge_blocker(tag, by_id[occupant]) is None:
                    # 目的层级已有同名标签：不提升，稍后并入那个标签
                    merges.append((tag.id, occupant))
                    continue
                # 同名的是维度（或在维度下面），并进去会违反维度的限制：改名后提升
                workspace, target_parent = tag.workspace, parent_id
                tag.name = _free_sibling_name(
                    tag.name,
                    by_id[original_parent[tag.id]].name,
                    lambda name: (workspace, target_parent, name) in occupied,
                )
                renamed.append([tag.id, tag.name])
                key = (tag.workspace, parent_id, tag.name)
            tag.parent_id = parent_id
            occupied[key] = tag.id
    repo.session.flush()
    for tag in tags:
        if tag.id in deleted:
            tag.parent_id = None
    repo.session.flush()
    # 待删标签此时已脱离层级，合并不会波及它们。
    # 先合并原层级更深的目标：合并会连带并掉 source 子树里的同名标签，
    # 若子树里还有别的合并目标，必须先处理完。
    merges.sort(key=lambda pair: original_depth(pair[1]), reverse=True)
    try:
        for source_id, target_id in merges:
            repo.merge_tags(source_id, target_id)
    except ValueError as exc:
        repo.session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    for tag_id in deleted:
        repo.delete_tag(tag_id)
    repo.session.commit()
    repo.clear_all_caches()
    return {
        "success": True,
        "deleted_ids": sorted(deleted),
        "merged": [[source_id, target_id] for source_id, target_id in merges],
        "renamed": renamed,
    }


@router.delete("/tags/{tag_id}")
@threaded
def delete_tag(
    tag_id: int,
    repo: Repo = Depends(get_repo),
):
    """删除标签

    它的直接子标签变成顶级标签。标签名在同一父标签下唯一，所以子标签与已有的
    顶级标签同名时并入那个标签，合并的每一对列在响应的 merged 中，形如
    [[被合并的标签 id, 保留的标签 id], ...]。合并会违反浏览维度的限制时改名为
    「名字（原父标签名）」后提升，列在 renamed 中，形如 [[标签 id, 新名字], ...]。
    """
    merged: list[list[int]] = []
    renamed: list[list] = []
    tag = repo.session.get(Tag, tag_id)
    if tag is not None:
        children = list(repo.session.scalars(
            select(Tag).where(Tag.parent_id == tag_id).order_by(Tag.id.asc())
        ))
        try:
            for child in children:
                twin = repo.get_sibling_tag(child.name, child.workspace, None)
                if twin is None or twin.id == tag_id:
                    # 顶级没有同名标签（或同名的正是即将删除的这一个）：直接提升
                    child.parent_id = None
                    repo.session.flush()
                elif repo.merge_blocker(child, twin) is not None:
                    # 同名的是维度，并进去会违反维度的限制：改名后提升
                    workspace = child.workspace
                    child.name = _free_sibling_name(
                        child.name,
                        tag.name,
                        lambda name: repo.get_sibling_tag(name, workspace, None) is not None,
                    )
                    child.parent_id = None
                    repo.session.flush()
                    renamed.append([child.id, child.name])
                else:
                    repo.merge_tags(child.id, twin.id)
                    merged.append([child.id, twin.id])
        except ValueError as exc:
            repo.session.rollback()
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        # 丢掉可能已加载的 children 集合，免得 ORM 按旧集合去改子标签
        repo.session.expire(tag)
    repo.delete_tag(tag_id)
    repo.session.commit()
    repo.clear_all_caches()
    return {"success": True, "merged": merged, "renamed": renamed}


@router.post("/tags/{tag_id}/merge")
@threaded
def merge_tag(
    tag_id: int,
    payload: TagMergeRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """把一个标签合并到另一个标签

    路径里的标签（source）并入 target_id：文件关联取并集，子标签改挂过去
    （同名的子标签递归合并），然后 source 被删除。
    """
    try:
        files = repo.merge_tags(tag_id, payload.target_id)
        repo.session.commit()
    except ValueError as exc:
        repo.session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    repo.clear_all_caches()
    return {"success": True, "target_id": payload.target_id, "files": files}


# 下面两个接口用两段固定路径，免得被上面的 GET /tags/{tag_id} 匹配
@router.get("/tags/facets/issues", response_model=FacetIssuesDTO)
@threaded
def get_facet_issues(repo: Repo = Depends(get_repo)):
    """检查不合浏览维度规则的历史数据（只读）

    查两类，都是加上维度约束之前留下的：

    - 直接挂在维度上的文件关联（维度本身不能加给文件），数量在 facet_links；
    - 取值下面的子标签，含更深的（维度下只有一层取值），个数在 deep_tags，
      它们直接挂着的文件关联数在 deep_links。

    每类带回最多 5 个示例：维度的示例是维度名与它挂着的关联数；子标签的示例名字
    写成「维度 › 取值 › 子标签」，取值是它将并入的那一个。两类都没有时全部为 0。
    """
    issues = repo.find_facet_issues()
    return FacetIssuesDTO(
        facet_links=issues.facet_links,
        deep_tags=issues.deep_tags,
        deep_links=issues.deep_links,
        facet_link_samples=[
            FacetIssueSampleDTO(name=sample.name, count=sample.count) for sample in issues.facet_link_samples
        ],
        deep_tag_samples=[
            FacetIssueSampleDTO(name=sample.name, count=sample.count) for sample in issues.deep_tag_samples
        ],
    )


@router.post("/tags/facets/tidy", response_model=FacetTidyResultDTO)
@threaded
def tidy_facets(repo: Repo = Depends(get_repo)):
    """一次性整理不合浏览维度规则的历史数据（不可撤销）

    两条规则，与导入标签包时一致：

    - 直接挂在维度上的文件关联：移除。
    - 取值下面的子标签（含更深的）：并入所属取值，文件关联改挂到取值上并去重，
      子标签删除。合并的每一对列在响应的 merged 中，形如
      [[被并入的标签 id, 取值 id], ...]。

    整个过程在一个事务里，失败时什么都不改。媒体库里各取值的数量整理前后相同。
    重复执行是安全的：没有可整理的数据时返回的数量全为 0、merged 为空。
    """
    try:
        result = repo.tidy_facet_issues()
        repo.session.commit()
    except Exception:
        repo.session.rollback()
        raise
    repo.clear_all_caches()
    return FacetTidyResultDTO(
        facet_links_removed=result.facet_links_removed,
        deep_tags_merged=result.deep_tags_merged,
        deep_links_moved=result.deep_links_moved,
        merged=[[source_id, target_id] for source_id, target_id in result.merged],
    )


@router.post("/tags/batch-assign")
@threaded
def batch_assign_tags(
    file_ids: List[int],
    tag_ids: List[int],
    repo: Repo = Depends(get_repo),
):
    """批量为文件添加标签

    浏览维度本身不能加给文件，请求里有维度时整批返回 400，什么都不写。
    标签是不可交叉维度的取值时，把这些文件在该维度下设为这个取值，原有的其他取值
    被替换（removed_tag_ids、replaced_files 报出被替换的标签与文件数）；同一个
    不可交叉维度一次给两个取值返回 400。
    """
    try:
        result = repo.attach_tags_to_files(file_ids, tag_ids)
        repo.session.commit()
    except ValueError as exc:
        repo.session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "success": True,
        "files": len(file_ids),
        "tags": len(tag_ids),
        "removed_tag_ids": list(result.removed_tag_ids),
        "replaced_files": result.replaced_files,
    }


@router.post("/tags/batch-unassign")
@threaded
def batch_unassign_tag(
    file_ids: List[int] = Body(...),
    tag_id: int = Body(...),
    repo: Repo = Depends(get_repo),
):
    """批量从文件移除单个标签

    用于「批量管理标签」对话框：用户在已有标签上点 × 时调用。
    一次只移除一个标签；如需移除多个调用方多次发起请求。
    """
    affected = repo.detach_tag_from_files(file_ids, tag_id)
    repo.session.commit()
    return {"success": True, "files": len(file_ids), "affected": affected}


# ========== 工作区扫描 API ==========

@router.post("/workspace/scan")
@threaded
def scan_workspace(
    workspace: WorkspaceDTO,
    repo: Repo = Depends(get_repo),
):
    """扫描工作区 - 立即返回，实际扫描通过 WebSocket 进行"""
    root = Path(workspace.path)
    if not root.exists():
        raise HTTPException(status_code=400, detail="Path does not exist")

    # 立即返回，不等待扫描完成
    # 实际扫描应通过 WebSocket 进行以获得实时进度
    return ScanProgressDTO(
        status="started",
        count=0,
        message="Scan started via WebSocket",
    )


@router.get("/workspace/stats")
@threaded
def get_workspace_stats(
    roots: str | None = None,
    repo: Repo = Depends(get_repo),
):
    """获取工作区统计"""
    from sqlalchemy import func

    from sqlalchemy import or_
    scopes = _parse_roots(roots) if roots is not None else None
    condition = True if scopes is None else (or_(*(path_prefix(File.path, scope) for scope in scopes)) if scopes else False)
    total_files = repo.session.scalar(select(func.count()).select_from(File).where(condition)) or 0
    tag_condition = True if scopes is None else (Tag.workspace.in_(scopes) | Tag.workspace.is_(None))
    total_tags = repo.session.scalar(select(func.count()).select_from(Tag).where(tag_condition)) or 0
    type_stats = repo.session.execute(select(File.type, func.count()).where(condition).group_by(File.type)).all()

    return {
        "total_files": total_files,
        "total_tags": total_tags,
        "type_distribution": {t: c for t, c in type_stats},
    }


# ========== 文件夹树 API ==========

def _build_folder_tree(root_path: str, repo: Repo) -> tuple[List[FolderNodeDTO], int]:
    """构建文件夹树结构，返回 (子文件夹列表, 根目录直接文件数)"""
    root = Path(root_path)
    if not root.exists() or not root.is_dir():
        return [], 0

    folder_map: dict[str, FolderNodeDTO] = {}
    root_children: list[FolderNodeDTO] = []
    root_direct_file_count = 0

    for current_root, dir_names, file_names in os.walk(root):
        current_path = Path(current_root)
        # 目录名按 Windows 资源管理器规则排序（符号 < 数字 < 字母，数字按数值）
        dir_names.sort(key=natural_sort_key)

        direct_file_count = 0
        for file_name in file_names:
            try:
                if (current_path / file_name).is_file():
                    direct_file_count += 1
            except OSError:
                continue

        if current_path == root:
            root_direct_file_count = direct_file_count
        else:
            current_node = folder_map[current_path.as_posix()]
            current_node.file_count = direct_file_count
            current_node.direct_file_count = direct_file_count

        for dir_name in dir_names:
            child_path = current_path / dir_name
            child_node = FolderNodeDTO(
                name=dir_name,
                path=child_path.as_posix(),
                file_count=0,
                children=[],
                is_expanded=False,
            )
            folder_map[child_node.path] = child_node

            if current_path == root:
                root_children.append(child_node)
            else:
                folder_map[current_path.as_posix()].children.append(child_node)

    # 递归累计子文件夹的文件数（file_count 含各级子目录，direct_file_count 保持当前层级）
    def calc_total_files(node: FolderNodeDTO) -> int:
        total = node.file_count
        for child in node.children:
            total += calc_total_files(child)
        node.file_count = total
        return total

    for node in root_children:
        calc_total_files(node)

    return root_children, root_direct_file_count


@router.get("/folders/tree", response_model=FolderTreeDTO)
@threaded
def get_folder_tree(
    root: str,
    repo: Repo = Depends(get_repo),
):
    """获取文件夹树结构（带缓存，文件变更时由 WebSocket 失效）"""
    root_path = Path(root)
    if not root_path.exists():
        raise HTTPException(status_code=404, detail="Root path not found")

    cached = repo.get_folder_tree_cached(root)
    return FolderTreeDTO(
        root_path=cached["root_path"],
        folders=cached["folders"],
        total_folders=cached["total_folders"],
        root_file_count=cached["root_file_count"],
    )


@router.get("/folders/contents", response_model=FolderContentsDTO)
@threaded
def get_folder_contents(
    path: str,
    offset: int = 0,
    limit: int = 500,
    sort_by: str = "name",
    sort_desc: bool = False,
    include_dirs: bool = False,
    repo: Repo = Depends(get_repo),
):
    """获取指定文件夹的直接子文件（SQL 层过滤，不加载深层文件）

    include_dirs 为真时（explorer 浏览模式），额外返回当前层的直接子目录，
    并为每个子目录附带其内部（含深层）前若干个可缩略图文件的 id，供前端拼九宫格封面。
    """
    from sqlalchemy import func, asc, desc as sa_desc

    folder_path = Path(path)
    if not folder_path.exists():
        raise HTTPException(status_code=404, detail="Folder not found")

    folder_posix = folder_path.as_posix().rstrip("/")
    # 直接子文件命中 parent_dir 索引：O(直接子文件数) 而非 O(深层全部文件数)
    base_where = [File.parent_dir == folder_posix]

    # COUNT
    count_stmt = select(func.count()).select_from(File).where(*base_where)
    total = repo.session.execute(count_stmt).scalar() or 0

    # 数据查询（LIMIT/OFFSET 在 SQL 层）
    data_stmt = (
        select(File)
        .options(selectinload(File.tags))
        .where(*base_where)
        .order_by(*file_order(sort_by, sort_desc))
        .offset(offset)
        .limit(limit)
    )
    page_files = list(repo.session.execute(data_stmt).scalars())

    file_dtos = [
        _to_file_summary(f)
        for f in page_files
    ]

    # explorer 浏览模式：派生当前层的直接子目录 + 每个目录的封面文件 id
    dir_dtos: List[ChildDirDTO] = []
    if include_dirs:
        dir_dtos = _build_child_dirs(folder_path, folder_posix, repo)

    return FolderContentsDTO(
        path=path,
        files=file_dtos,
        total=total,
        has_more=offset + limit < total,
        dirs=dir_dtos,
    )


# 每个目录卡片最多取的封面缩略图数量（九宫格实际用前 4 张拼 2x2）
_COVER_LIMIT = 4


def _build_child_dirs(
    folder_path: Path, folder_posix: str, repo: Repo
) -> List[ChildDirDTO]:
    """派生指定目录的直接子目录，并为每个子目录附带封面文件。

    子目录来源于文件系统扫描（与目录树同源，可包含空目录）；
    封面取子目录内（含深层）前 _COVER_LIMIT 个 image/video 文件，带 id、路径、大小与修改时间
    （cover_file_ids 是同一批文件的 id，为兼容保留）。

    Args:
        folder_path: 目标目录的 Path 对象
        folder_posix: 目标目录的 POSIX 路径（已去尾部斜杠）
        repo: 数据库仓储

    Returns:
        按资源管理器规则排序的子目录 DTO 列表
    """
    from sqlalchemy import func

    # 1) 文件系统扫描直接子目录（含空目录），按资源管理器规则排序
    try:
        child_names = sorted(
            (e.name for e in os.scandir(folder_path) if e.is_dir()),
            key=natural_sort_key,
        )
    except OSError:
        return []
    if not child_names:
        return []

    child_paths = [(folder_path / name).as_posix() for name in child_names]

    # 2) 每个子目录的直接子文件数（一次分组查询）
    count_rows = repo.session.execute(
        select(File.parent_dir, func.count())
        .where(File.parent_dir.in_(child_paths))
        .group_by(File.parent_dir)
    ).all()
    count_map: dict[str, int] = {pd: c for pd, c in count_rows}

    # 3) 每个目录在 SQL 内限制为四张封面，避免物化所有深层媒体。
    #    连同路径、大小与修改时间一起取：前端按路径对应 thumbnail_ready 事件，缩略图生成后自动换上
    cover_rows = {
        path: repo.session.execute(
            select(File.id, File.path, File.size, File.modified_at)
            .where(File.type.in_(("image", "video")), path_prefix(File.path, path))
            .order_by(File.path, File.id).limit(_COVER_LIMIT)
        ).all()
        for path in child_paths
    }

    # 4) 批量查询用户自定义封面（优先于拼图）
    custom_covers = repo.get_folder_covers(child_paths)

    dirs: List[ChildDirDTO] = []
    for name, p in zip(child_names, child_paths):
        rows = cover_rows.get(p, [])
        dirs.append(ChildDirDTO(
            name=name,
            path=p,
            file_count=count_map.get(p, 0),
            cover_file_ids=[row.id for row in rows],
            cover_files=[
                ChildDirCoverDTO(id=row.id, path=row.path, size=row.size or 0, modified_at=row.modified_at)
                for row in rows
            ],
            cover_path=custom_covers.get(p),
        ))
    return dirs


@router.post("/folders/cover")
@threaded
def set_folder_cover(
    payload: FolderCoverRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """设置目录的自定义封面（explorer 模式）。

    cover_path 可为该目录内的文件、任意本地图片/视频，或粘贴裁剪后上传进 covers/ 的图
    （POST /api/library/cover-upload 返回的路径）；仅校验其存在。换下来的旧封面如果是
    上传图且已无人引用，提交后删掉。
    """
    cover = Path(payload.cover_path)
    if not cover.exists() or not cover.is_file():
        raise HTTPException(status_code=404, detail="Cover file not found")

    folder_posix = Path(payload.folder_path).as_posix().rstrip("/")
    cover_posix = cover.as_posix()
    workspace = (
        Path(payload.workspace).as_posix().rstrip("/") if payload.workspace else None
    )
    old_cover = repo.get_folder_covers([folder_posix]).get(folder_posix)
    repo.set_folder_cover(folder_posix, cover_posix, workspace)
    if old_cover and old_cover != cover_posix:
        release_uploaded_cover(repo.session, old_cover)
    return {"folder_path": folder_posix, "cover_path": cover_posix}


@router.get("/folders/info", response_model=FolderInfoDTO)
@threaded
def get_folder_info(path: str, repo: Repo = Depends(get_repo)):
    """获取目录详情（资源管理器模式下详情栏显示目录时用）。

    只在用户选中某个目录卡片时请求：一次 scandir 数直接子目录，两次聚合查询数已入库的文件
    （直接子文件走 idx_files_parent_dir，含子目录的统计走 idx_files_path 的区间，都不整表扫描）。
    不要把子目录数塞进 _build_child_dirs，那会拖慢每次进入目录。

    Args:
        path: 目录路径。
        repo: 数据库仓储。

    Returns:
        直接子目录数、直接子文件数、含子目录的已入库文件数与总大小、目录本身的修改时间。

    Raises:
        HTTPException: 目录不存在时 404。
    """
    from sqlalchemy import func

    folder = Path(path)
    if not folder.is_dir():
        raise HTTPException(status_code=404, detail="Folder not found")
    posix = folder.as_posix().rstrip("/")
    try:
        with os.scandir(folder) as entries:
            dir_count = sum(1 for entry in entries if entry.is_dir())
    except OSError:
        dir_count = 0
    file_count = repo.session.execute(
        select(func.count()).select_from(File).where(File.parent_dir == posix)
    ).scalar() or 0
    # 子树统计用区间条件走 idx_files_path：LIKE 前缀用不上索引，每次都要整表扫描。
    # 路径来自目录卡片（_build_child_dirs 由入库根目录派生），与入库路径大小写一致
    deep_count, deep_size = repo.session.execute(
        select(func.count(), func.coalesce(func.sum(File.size), 0)).where(path_range_prefix(File.path, posix))
    ).one()
    try:
        mtime: float | None = folder.stat().st_mtime
    except OSError:
        mtime = None
    return FolderInfoDTO(
        path=posix,
        dir_count=dir_count,
        file_count=file_count,
        deep_file_count=deep_count or 0,
        deep_size=deep_size or 0,
        modified_at=mtime,
    )


@router.post("/folders/cover/clear")
@threaded
def clear_folder_cover(
    payload: FolderCoverClearRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """清除目录的自定义封面，恢复为自动九宫格；旧封面是已无人引用的上传图时提交后删掉。"""
    folder_posix = Path(payload.folder_path).as_posix().rstrip("/")
    old_cover = repo.get_folder_covers([folder_posix]).get(folder_posix)
    repo.clear_folder_cover(folder_posix)
    release_uploaded_cover(repo.session, old_cover)
    return {"folder_path": folder_posix}


@router.post("/folders/create", response_model=FolderCreateResultDTO)
@threaded
def create_folder(
    payload: FolderCreateRequestDTO,
):
    """在工作区内创建新目录。"""
    root_path = Path(payload.root_path)
    parent_path = Path(payload.parent_path)

    if not root_path.exists() or not root_path.is_dir():
        raise HTTPException(status_code=404, detail="Workspace root not found")

    if not parent_path.exists() or not parent_path.is_dir():
        raise HTTPException(status_code=404, detail="Parent folder not found")

    _ensure_path_within_root(parent_path, root_path)

    try:
        folder_name = validate_name(payload.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    target_path = parent_path / folder_name
    _ensure_path_within_root(target_path, root_path)

    if target_path.exists():
        raise HTTPException(status_code=409, detail="Folder already exists")

    try:
        target_path.mkdir(parents=False, exist_ok=False)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"Failed to create folder: {exc}") from exc

    # 文件夹结构变化，失效 folder_tree 缓存
    from ..core.query_cache import get_query_cache
    get_query_cache().invalidate_pattern("folder:tree:")
    schedule_folder_tree_changed(root_path.as_posix())

    return FolderCreateResultDTO(name=target_path.name, path=target_path.as_posix())


@router.post("/folders/delete")
@threaded
@serialized_filesystem
def delete_folder(
    payload: FolderDeleteRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """删除目录及其下所有文件（物理删除 + DB 清理）。

    落在其中的媒体库范围目录从库里去掉，媒体库保留。
    """
    root_path = Path(payload.root_path)
    folder_path = Path(payload.folder_path)

    if not root_path.exists() or not root_path.is_dir():
        raise HTTPException(status_code=404, detail="Workspace root not found")

    if not folder_path.exists() or not folder_path.is_dir():
        raise HTTPException(status_code=404, detail="Folder not found")

    _ensure_path_within_root(folder_path, root_path)

    # 收集该目录下所有 DB 文件记录（路径前缀匹配）
    folder_posix = folder_path.as_posix().rstrip("/")
    files_in_folder = repo.session.query(File).filter(
        path_prefix(File.path, folder_posix, include_self=True)
    ).all()
    files_in_folder = [f for f in files_in_folder if is_within(f.path, folder_path)]
    file_ids = [f.id for f in files_in_folder]
    try:
        trash_path(folder_path)
    except Exception as exc:
        raise HTTPException(status_code=409, detail=f"移至回收站失败，索引已保留: {exc}") from exc
    if file_ids:
        repo.delete_files(file_ids)
    # 落在被删目录里的媒体库范围目录一并去掉（媒体库本身保留），与索引清理同一次提交
    changed_libraries = repo.drop_library_roots_within(folder_path)
    repo.session.commit()

    # 文件夹结构变化，失效 folder_tree 缓存
    from ..core.query_cache import get_query_cache
    get_query_cache().invalidate_pattern("folder:tree:")
    schedule_folder_tree_changed(root_path.as_posix())
    schedule_libraries_changed(changed_libraries)

    return {"deleted": folder_path.as_posix(), "files_removed": len(file_ids)}


def _build_unique_target_dir(target_parent: Path, folder_name: str) -> Path:
    """为移动/复制的文件夹生成不冲突的目标目录路径。

    与 _build_unique_target_path 类似，但针对目录（无扩展名）。
    """
    candidate = target_parent / folder_name
    if not candidate.exists():
        return candidate
    counter = 1
    while True:
        candidate = target_parent / f"{folder_name} ({counter})"
        if not candidate.exists():
            return candidate
        counter += 1


def _is_same_or_subpath(target: Path, source: Path) -> bool:
    """判断 target 是否等于 source 或位于 source 之内（防止把目录移入自身/子孙）。"""
    try:
        target.resolve().relative_to(source.resolve())
        return True
    except ValueError:
        return False


class _DiskFullAbort(Exception):
    """跨盘移动目录时目标盘写满。

    故意不继承 OSError：shutil.copytree 会把逐文件的 OSError 收集起来继续复制剩下的文件，
    最后包成 shutil.Error 抛出，errno 就丢了；抛这个异常能让 copytree 立即中断。

    Attributes:
        error: 写满时 copy2 抛出的原始 OSError（errno 为 ENOSPC）
    """

    def __init__(self, error: OSError) -> None:
        """记下原始异常。

        Args:
            error: 写满时的原始 OSError
        """
        super().__init__(str(error))
        self.error = error


def _copy_for_move(src: str, dst: str, *, follow_symlinks: bool = True) -> str:
    """跨盘移动目录时逐文件复制用的 copy_function（替代默认的 shutil.copy2）。

    复制失败时删掉写了一半的目标文件，免得失败回滚把残缺副本当成完整文件拷回源目录；
    目标盘写满时抛 _DiskFullAbort 立即中断整个 copytree。

    Args:
        src: 源文件
        dst: 目标文件
        follow_symlinks: 透传给 shutil.copy2

    Returns:
        目标文件路径

    Raises:
        _DiskFullAbort: 目标盘空间不足
        OSError: 其他复制失败
    """
    try:
        return shutil.copy2(src, dst, follow_symlinks=follow_symlinks)
    except OSError as exc:
        try:
            if os.path.isfile(dst) and not os.path.islink(dst):
                os.unlink(dst)
        except OSError:
            pass
        if exc.errno == errno.ENOSPC:
            raise _DiskFullAbort(exc) from exc
        raise


def move_folder_into(
    repo: Repo,
    source_path: Path,
    target_parent: Path,
    target_workspace: str | None,
    index_root: Path | None = None,
) -> tuple[Path, list[FileSummaryDTO]]:
    """把整个文件夹移动到指定父目录（/api/folders/move 与外部粘贴移动共用）。

    同步更新该目录下所有文件记录的路径（保留文件 id 与标签关联）；跨工作区移动时剥离
    不属于目标工作区的标签。落在该目录里的媒体库范围目录随之改写到新位置。目标父目录里
    已有同名项目时改名为「名称 (1)」。

    Args:
        repo: 独占当前请求的数据库仓储
        source_path: 待移动的源文件夹
        target_parent: 目标父目录
        target_workspace: 目标所在的工作区根；为空表示不做工作区标签清理
        index_root: 给出时，移动后把新位置里还没入库的文件也一并入库（扫描本来就忽略的
            路径不入库，按相对这个目录的路径判断）；为空时只改写已入库文件的路径

    Returns:
        (移动后的目录, 移动后已入库文件的摘要)

    Raises:
        HTTPException: 源或目标目录不存在、目录移进自身或子孙目录（400），移动失败（500，
            原始异常挂在 __cause__ 上）
    """
    if not source_path.exists() or not source_path.is_dir():
        raise HTTPException(status_code=400, detail="Source folder not found")
    if not target_parent.exists() or not target_parent.is_dir():
        raise HTTPException(status_code=400, detail="Target directory not found")

    # 防止把目录移入其自身或子孙目录
    if _is_same_or_subpath(target_parent, source_path):
        raise HTTPException(status_code=400, detail="Cannot move a folder into itself or its subfolder")

    target_workspace = (target_workspace or "").strip() or None

    dest_path = _build_unique_target_dir(target_parent, source_path.name)
    source_posix = source_path.as_posix().rstrip("/")

    # 先收集 DB 中该目录下所有文件记录（路径前缀匹配）
    files_in_folder = repo.session.query(File).filter(
        path_prefix(File.path, source_posix, include_self=True)
    ).all()
    files_in_folder = [f for f in files_in_folder if is_within(f.path, source_path)]
    old_paths = {f.id: f.path for f in files_in_folder}

    with filesystem_transaction(repo) as changes:
        # 物理移动整棵目录
        try:
            changes.append((source_path, dest_path))
            # 同盘是一次改名；跨盘时 shutil.move 走 copytree + rmtree，用自定义复制函数让写满立即中断
            shutil.move(str(source_path), str(dest_path), copy_function=_copy_for_move)
        except _DiskFullAbort as abort:
            # __cause__ 挂原始的 ENOSPC OSError，外部粘贴移动据此报 507
            raise HTTPException(status_code=500, detail=f"Failed to move folder: {abort.error}") from abort.error
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to move folder: {exc}") from exc

        dest_posix = dest_path.as_posix().rstrip("/")
        moved_files: list[FileSummaryDTO] = []
        indexed_paths: set[str] = set()

        for file in files_in_folder:
            old_path = old_paths[file.id]
            # 把旧路径的 source 前缀替换为 dest 前缀（按 / 边界，避免误伤）
            if old_path == source_posix:
                new_path = dest_posix
            else:
                new_path = dest_posix + old_path[len(source_posix):]

            meta = build_file_meta(Path(new_path))
            file_row = repo.upsert_file(meta, existing_id=file.id)
            indexed_paths.add(normalized_path(new_path))

            # 跨工作区移动时清理不属于目标工作区的标签关联
            kept_tags = _workspace_tags_to_keep(file_row.tags, target_workspace)
            if kept_tags is not None and len(kept_tags) != len(file_row.tags):
                file_row.tags = kept_tags

            moved_files.append(_to_file_summary(file_row))

        if index_root is not None:
            # 原来没入库的文件（工作区外的目录、还没扫描到的文件）作为新记录入库
            for current_root, dir_names, file_names in os.walk(dest_path):
                dir_names[:] = [
                    name for name in dir_names
                    if not should_ignore(Path(current_root) / name, index_root)
                ]
                for fname in file_names:
                    fpath = Path(current_root) / fname
                    if normalized_path(fpath) in indexed_paths or should_ignore(fpath, index_root):
                        continue
                    try:
                        meta = build_file_meta(fpath)
                    except Exception:
                        continue
                    file_row = repo.upsert_file(meta)
                    moved_files.append(_to_file_summary(file_row, tag_ids=[]))

        # 媒体库的范围目录跟着搬：与文件路径在同一个事务里改写，失败时一起回滚
        changed_libraries = repo.relocate_library_roots(source_posix, dest_posix)

    from ..core.query_cache import get_query_cache
    get_query_cache().invalidate_pattern("folder:tree:")
    schedule_folder_tree_changed()
    schedule_libraries_changed(changed_libraries)
    return dest_path, moved_files


@router.post("/folders/move", response_model=FileBatchResultDTO)
@threaded
def move_folder(
    payload: FolderMoveRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """将整个文件夹移动到指定父目录（支持跨工作区）。

    会同步更新该目录下所有文件记录的路径（保留文件 id 与标签关联）；跨工作区移动时，
    剥离不属于目标工作区的标签，语义与单文件移动一致。落在该目录里的媒体库范围目录
    随之改写到新位置。
    """
    dest_path, moved_files = move_folder_into(
        repo, Path(payload.source_path), Path(payload.target_dir), payload.target_workspace
    )
    return FileBatchResultDTO(files=moved_files, target_dir=dest_path.as_posix())


@router.post("/folders/copy", response_model=FileBatchResultDTO)
@threaded
def copy_folder(
    payload: FolderCopyRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """复制整个文件夹到指定父目录（副本入库，不含原标签）。"""
    source_path = Path(payload.source_path)
    target_parent = Path(payload.target_dir)

    if not source_path.exists() or not source_path.is_dir():
        raise HTTPException(status_code=400, detail="Source folder not found")
    if not target_parent.exists() or not target_parent.is_dir():
        raise HTTPException(status_code=400, detail="Target directory not found")

    if _is_same_or_subpath(target_parent, source_path):
        raise HTTPException(status_code=400, detail="Cannot copy a folder into itself or its subfolder")

    dest_path = _build_unique_target_dir(target_parent, source_path.name)

    with filesystem_transaction(repo) as changes:
        # 物理复制整棵目录
        try:
            changes.append((None, dest_path))
            shutil.copytree(str(source_path), str(dest_path))
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to copy folder: {exc}") from exc

        copied_files: list[FileSummaryDTO] = []

        # 递归遍历副本目录，把所有文件作为全新记录入库
        for current_root, _dirs, file_names in os.walk(dest_path):
            for fname in file_names:
                fpath = Path(current_root) / fname
                try:
                    meta = build_file_meta(fpath)
                except Exception:
                    continue
                file_row = repo.upsert_file(meta)
                copied_files.append(_to_file_summary(file_row, tag_ids=[]))


    from ..core.query_cache import get_query_cache
    get_query_cache().invalidate_pattern("folder:tree:")
    schedule_folder_tree_changed()
    return FileBatchResultDTO(files=copied_files, target_dir=dest_path.as_posix())


# ========== 健康检查 ==========

@router.get("/health")
@threaded
def health_check():
    """健康检查"""
    from ..security import INSTANCE_ID
    from ..version import get_app_version
    return {"status": "ok", "version": get_app_version(), "instance_id": INSTANCE_ID}


# ========== 标签导入导出 ==========

from ..services.pack_images import PackFile
from ..services.tag_transfer import (
    ExportPayload,
    ImportPlan,
    ThpackFormatError,
    commit_import,
    export_workspace,
    facet_tree_depths,
    import_scope,
    match_files,
    order_tags_parent_first,
    parse_thpack,
    save_pack_images,
    TAG_CONFLICT_SKIP,
)
from ..services.import_session import get_import_store


def _entry_to_dto(entry) -> FileMatchEntryDTO:
    """将 FileMatchEntry 序列化为 DTO"""
    ef = entry.exported
    return FileMatchEntryDTO(
        rel_path=ef.rel_path,
        name=ef.name,
        size=ef.size,
        mtime=ef.mtime,
        tag_export_ids=list(ef.tag_export_ids),
        candidate_file_ids=list(entry.candidates),
        thumbnail=ef.thumbnail,
    )


def _becomes_facet(repo: Repo, existing: Tag | None, facet_kind: str | None) -> bool:
    """推算一个顶级标签导入后是不是维度（与 commit_import 复用或新建时的处理一致）。

    Args:
        repo: 数据访问层
        existing: 同级同名的本地标签，没有时为 None（导入会新建）
        facet_kind: 包里这个标签的维度类型

    Returns:
        导入后是维度时为 True
    """
    if existing is not None:
        if existing.facet_kind:
            return True
        if not facet_kind:
            return False
        try:
            repo.check_facet_candidate(existing)
        except ValueError:
            return False
        return True
    return bool(facet_kind)


def _build_preview_dto(token: str, payload: ExportPayload, target_workspace: str, repo: Repo, match_result) -> ImportPreviewDTO:
    """构建预览 DTO，并标注与目标 workspace 中现有标签的同级同名冲突

    标签名只在同一父标签下唯一，所以冲突按「从根到叶的路径」判断：顶级标签
    与现有的顶级标签比；子标签只有在它的父标签对上了现有标签时，才在那个
    父标签下找同名者，否则它会随新建的父标签一起新建，不算冲突。

    维度下只能有一层：与 commit_import 的规则一致，父标签导入后是取值的标签
    （以及更深的）并入那个取值，标成 merged_into_value，不算冲突。按默认的
    「复用」裁决推算谁是维度：包里带 facet_kind 的顶级标签新建时是维度，复用
    本地标签时看本地是不是维度、或满足约束能补成维度。

    Args:
        token: 导入会话令牌
        payload: 解析后的标签包
        target_workspace: 目标工作区路径
        repo: 数据访问层
        match_result: 文件匹配结果

    Returns:
        导入预览 DTO，tags 保持标签包里的原顺序
    """
    workspace_posix = Path(target_workspace).as_posix()
    # 维度树（根带 facet_kind）导入后是全局标签，在全局作用域里比对
    depths = facet_tree_depths(payload.tags)
    resolved: dict[str, Tag | None] = {}
    # 导入后的身份：facet（维度）、value（取值）、merged（并入取值）；普通标签没有键
    roles: dict[str, str] = {}
    for et in order_tags_parent_first(payload.tags):
        scope = import_scope(et, depths, workspace_posix)
        parent_role = roles.get(et.parent_export_id) if et.parent_export_id else None
        if parent_role in ("value", "merged"):
            roles[et.export_id] = "merged"
            resolved[et.export_id] = None
            continue
        if et.parent_export_id and et.parent_export_id in resolved:
            parent = resolved[et.parent_export_id]
            existing = repo.get_sibling_tag(et.name, scope, int(parent.id)) if parent is not None else None
            if parent_role == "facet":
                roles[et.export_id] = "value"
        else:
            # 父标签不在包里的，导入时落在顶级
            existing = repo.get_sibling_tag(et.name, scope, None)
            if _becomes_facet(repo, existing, et.facet_kind):
                roles[et.export_id] = "facet"
        resolved[et.export_id] = existing

    tag_dtos: list[ExportedTagDTO] = []
    for et in payload.tags:
        existing = resolved.get(et.export_id)
        tag_dtos.append(
            ExportedTagDTO(
                export_id=et.export_id,
                name=et.name,
                color=et.color,
                icon=et.icon,
                description=et.description,
                parent_export_id=et.parent_export_id,
                facet_kind=et.facet_kind,
                facet_multi=et.facet_multi,
                conflict=existing is not None,
                existing_tag_id=int(existing.id) if existing is not None else None,
                merged_into_value=roles.get(et.export_id) == "merged",
            )
        )

    return ImportPreviewDTO(
        token=token,
        schema_version=payload.schema_version,
        exported_at=payload.exported_at,
        source_workspace=payload.source_workspace,
        target_workspace=workspace_posix,
        tags=tag_dtos,
        unique=[_entry_to_dto(e) for e in match_result.unique],
        multiple=[_entry_to_dto(e) for e in match_result.multiple],
        unmatched=[_entry_to_dto(e) for e in match_result.unmatched],
    )


def validate_save_target(raw: str) -> Path:
    """校验保存对话框给出的目标路径。

    Args:
        raw: 请求里的目标路径

    Returns:
        目标路径

    Raises:
        HTTPException: 不是绝对路径、父目录不存在或目标是目录（400）
    """
    value = (raw or "").strip()
    if not value:
        raise HTTPException(status_code=400, detail="没有指定保存位置")
    target = Path(value)
    if not target.is_absolute():
        raise HTTPException(status_code=400, detail="保存位置必须是绝对路径")
    if not target.parent.is_dir():
        raise HTTPException(status_code=400, detail="保存位置所在的目录不存在")
    if target.is_dir():
        raise HTTPException(status_code=400, detail="保存位置是一个目录")
    return target


@router.post("/tags/export", response_model=TagExportResultDTO)
@threaded
def export_tags(
    payload: TagExportRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """把指定 workspace 的标签树、文件标记关联、媒体库与各处的封面、照片导出成标签包"""
    if not payload.workspace:
        raise HTTPException(status_code=400, detail="workspace 不能为空")
    target = validate_save_target(payload.target)
    try:
        summary = export_workspace(
            repo,
            payload.workspace,
            target,
            payload.tag_ids,
            include_thumbnails=payload.include_thumbnails,
            tag_order=payload.tag_order,
        )
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"标签包写入失败：{exc.strerror or exc}") from exc
    return TagExportResultDTO(path=str(target), images=summary.images, images_failed=summary.images_failed)


@router.post("/tags/import/preview", response_model=ImportPreviewDTO)
@threaded
def import_preview(
    request: ImportPreviewRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """解析本机的 .thpack 并返回预览（标签冲突 + 文件匹配三类清单）"""
    if not request.workspace:
        raise HTTPException(status_code=400, detail="workspace 不能为空")
    path = Path(request.path)
    if not path.is_absolute():
        raise HTTPException(status_code=400, detail="标签包路径必须是绝对路径")
    try:
        pack = PackFile.of(path)
        with open(path, "rb") as source:
            payload = parse_thpack(source)
        # 父子关系有环的包在预览阶段就拒绝，不留下无法提交的导入会话
        order_tags_parent_first(payload.tags)
    except ThpackFormatError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"标签包读取失败：{exc.strerror or exc}") from exc

    match_result = match_files(repo, payload, request.workspace)
    token = get_import_store().create(payload, match_result, pack, request.workspace)
    return _build_preview_dto(token, payload, request.workspace, repo, match_result)


@router.post("/tags/import/relocate", response_model=ImportPreviewDTO)
@threaded
def import_relocate(
    request: ImportRelocateRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """对未匹配项进行重定位

    - mode='manual': 将 rel_path 锁定到指定的本地 file_id
    - mode='skip_all': 清空未匹配列表（视为全部跳过）
    """
    store = get_import_store()
    entry = store.get(request.token)
    if entry is None:
        raise HTTPException(status_code=404, detail="导入会话已失效，请重新导入")

    match = entry.match

    if request.mode == "manual":
        if not request.rel_path or request.file_id is None:
            raise HTTPException(status_code=400, detail="manual 模式需要 rel_path 与 file_id")
        target = next(
            (e for e in match.unmatched if e.exported.rel_path == request.rel_path),
            None,
        )
        if target is None:
            raise HTTPException(status_code=404, detail="该未匹配条目不存在")
        target.candidates = [int(request.file_id)]
        match.unmatched.remove(target)
        match.unique.append(target)
    elif request.mode == "skip_all":
        match.unmatched = []
    else:
        raise HTTPException(status_code=400, detail=f"未知的 mode: {request.mode}")

    store.update_match(request.token, match)
    return _build_preview_dto(
        request.token, entry.payload, entry.target_workspace, repo, match
    )


@router.post("/tags/import/commit", response_model=ImportSummaryDTO)
@threaded
def import_commit(
    request: ImportCommitRequestDTO,
    repo: Repo = Depends(get_repo),
):
    """按用户裁决执行导入：单事务写入标签、文件标签关联、媒体信息、媒体库与封面"""
    store = get_import_store()
    entry, state = store.claim(request.token)
    if state == "busy":
        raise HTTPException(status_code=409, detail="这次导入正在提交，请等待完成")
    if entry is None:
        raise HTTPException(status_code=404, detail="导入会话已失效，请重新导入")
    try:
        summary = _commit_claimed_import(request, entry, repo)
    except BaseException:
        # 提交失败时放回会话，用户可以改正裁决后重试
        store.release(request.token)
        raise
    store.discard(request.token)
    repo.invalidate_tags_cache()

    return ImportSummaryDTO(
        tags_created=summary.tags_created,
        tags_reused=summary.tags_reused,
        files_linked=summary.files_linked,
        files_skipped=summary.files_skipped,
        libraries_created=summary.libraries_created,
        meta_written=summary.meta_written,
        facet_links_dropped=summary.facet_links_dropped,
        single_value_skipped=summary.single_value_skipped,
        covers_written=summary.covers_written,
        stills_written=summary.stills_written,
        images_failed=summary.images_failed,
    )


def _commit_claimed_import(request: ImportCommitRequestDTO, entry, repo: Repo):
    """按用户裁决把已占用的导入会话写入数据库（单事务）。

    Args:
        request: 提交请求，含标签与文件的裁决。
        entry: 已由 ImportSessionStore.claim 占用的会话。
        repo: 数据访问层。

    Returns:
        commit_import 的统计结果。

    Raises:
        HTTPException: 裁决不合法或标签包已不可用（400），图片写入失败（500）。
    """
    plan = ImportPlan(workspace=entry.target_workspace)
    for td in request.tag_decisions:
        plan.tag_strategy[td.export_id] = td.strategy
        if td.strategy == "rename" and td.new_name:
            plan.rename_map[td.export_id] = td.new_name
    for fd in request.file_decisions:
        plan.file_decisions[fd.rel_path] = list(fd.file_ids)

    # 对预览中已自动归类为「唯一命中」但用户未在 file_decisions 显式裁决的，
    # 默认视为关联（用户在 UI 中通常不会逐条点 unique 项）。
    user_decided = set(plan.file_decisions.keys())
    for e in entry.match.unique:
        if e.exported.rel_path not in user_decided:
            plan.file_decisions[e.exported.rel_path] = list(e.candidates)

    try:
        # 先存图片再写库：图多时要一阵子，不能一直占着写锁
        images = save_pack_images(entry.pack, entry.payload, plan)
    except ThpackFormatError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"图片写入失败：{exc.strerror or exc}") from exc

    try:
        summary = commit_import(repo, entry.payload, plan, images)
        repo.session.commit()
    except ValueError as exc:
        repo.session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        repo.session.rollback()
        raise
    return summary
