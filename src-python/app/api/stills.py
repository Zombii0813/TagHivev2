"""媒体截图 API

文件详情的截图行：一个文件可以挂多张截图（或其他信息图），按 position 排序。
图片按内容哈希存进应用数据目录 stills/（与封面共用校验与命名规则），
数据库 media_stills 只记路径；不同文件可以共用同一张图。

只有两处写文件系统：上传时写进 stills/；另存为时把已登记的截图复制到
用户在保存对话框里选定的路径。删除截图在提交之后按引用计数回收图片
（媒体封面、标签头像或封面、目录封面、媒体截图四列都没人用了才删）。

取原图的接口以 /preview 结尾，<img> 可以用 ?session= 携带凭据（见 security.py），
它只返回库里登记过的路径，不接受任意路径参数。
"""

from __future__ import annotations

import os
import uuid
import shutil
from mimetypes import guess_type
from pathlib import Path
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from ..db import Repo
from ..db.models import MediaStill
from ..services import cover_store
from .models import MediaStillDTO, MediaStillOrderDTO, MediaStillSaveAsDTO, MediaStillSavedDTO
from .routes import get_repo
from .threaded import threaded
from .uploads import read_image_body

router = APIRouter(prefix="/api/files", tags=["stills"])

# URL 只带文件 ID 与截图 ID，截图 ID 在删除后可能被复用，同一 URL 不保证同一张图；
# 因此每次都向服务端重新验证（FileResponse 自带 ETag/Last-Modified，未变时回 304）
STILL_CACHE_CONTROL = "private, no-cache"


def _to_still_dto(still: MediaStill) -> MediaStillDTO:
    """把截图行转成 DTO。

    Args:
        still: MediaStill 行

    Returns:
        MediaStillDTO
    """
    return MediaStillDTO(
        id=int(still.id),
        file_id=int(still.file_id),
        path=str(still.path),
        position=int(still.position or 0),
        created_at=still.created_at,
    )


def _require_file(repo: Repo, file_id: int) -> None:
    """确认文件存在。

    Args:
        repo: 数据访问层
        file_id: 文件 ID

    Raises:
        HTTPException: 文件不存在（404）
    """
    if repo.get_file_by_id(file_id) is None:
        raise HTTPException(status_code=404, detail="File not found")


def _require_still(repo: Repo, file_id: int, still_id: int) -> MediaStill:
    """取属于该文件的截图。

    Args:
        repo: 数据访问层
        file_id: 文件 ID
        still_id: 截图 ID

    Returns:
        截图行

    Raises:
        HTTPException: 截图不存在或不属于该文件（404）
    """
    still = repo.get_media_still(file_id, still_id)
    if still is None:
        raise HTTPException(status_code=404, detail="Still not found")
    return still


@router.get("/{file_id}/stills", response_model=List[MediaStillDTO])
@threaded
def list_stills(
    file_id: int,
    repo: Repo = Depends(get_repo),
):
    """列出文件的截图，按先后顺序

    Raises:
        HTTPException: 文件不存在（404）
    """
    _require_file(repo, file_id)
    return [_to_still_dto(still) for still in repo.list_media_stills(file_id)]


@router.post("/{file_id}/stills", response_model=MediaStillDTO, status_code=201)
async def upload_still(
    file_id: int,
    request: Request,
    response: Response,
    repo: Repo = Depends(get_repo),
):
    """给文件添加一张截图，排在最后

    请求体是图片的原始字节（与封面上传相同，不用 multipart）。服务端校验是
    JPEG/PNG/WebP/GIF/BMP 图片后按内容哈希存进 stills/；同一文件已登记过这张图时
    不重复登记，返回已有的截图且状态码为 200，新登记时为 201。

    Args:
        file_id: 文件 ID
        request: 原始请求，按流读取请求体，超过上限立即中止
        response: 用来改写状态码
        repo: 数据访问层

    Returns:
        MediaStillDTO

    Raises:
        HTTPException: 文件不存在（404）、请求体为空（400）、超过大小上限（413）、
            不是支持的图片（415）
    """
    # 先确认文件存在，不为不存在的文件写图
    await run_in_threadpool(_require_file, repo, file_id)
    raw = await read_image_body(request)
    try:
        saved = await run_in_threadpool(cover_store.save_uploaded_still, raw)
    except cover_store.CoverUploadError as exc:
        raise HTTPException(status_code=415, detail=str(exc)) from exc
    path = saved.as_posix()

    def register() -> tuple[MediaStill | None, bool]:
        """登记截图并提交；文件在这期间被删掉时回收刚存的图。"""
        if repo.get_file_by_id(file_id) is None:
            repo.session.rollback()
            cover_store.release_uploaded_still(repo.session, path)
            return None, False
        still, created = repo.add_media_still(file_id, path)
        repo.session.commit()
        return still, created

    still, created = await run_in_threadpool(register)
    if still is None:
        raise HTTPException(status_code=404, detail="File not found")
    if not created:
        response.status_code = 200
    return _to_still_dto(still)


@router.delete("/{file_id}/stills/{still_id}")
@threaded
def delete_still(
    file_id: int,
    still_id: int,
    repo: Repo = Depends(get_repo),
):
    """删除文件的一张截图

    提交之后，图片如果已经没有任何地方在用（包括被设为封面），随之删除。

    Raises:
        HTTPException: 截图不存在或不属于该文件（404）
    """
    path = repo.delete_media_still(file_id, still_id)
    if path is None:
        raise HTTPException(status_code=404, detail="Still not found")
    repo.session.commit()
    cover_store.release_uploaded_still(repo.session, path)
    return {"success": True}


@router.put("/{file_id}/stills/order", response_model=List[MediaStillDTO])
@threaded
def reorder_stills(
    file_id: int,
    payload: MediaStillOrderDTO,
    repo: Repo = Depends(get_repo),
):
    """按给定顺序重排文件的截图

    Raises:
        HTTPException: 文件不存在（404）；ids 不是该文件的全部截图（400）
    """
    _require_file(repo, file_id)
    try:
        stills = repo.reorder_media_stills(file_id, payload.ids)
    except ValueError as exc:
        repo.session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    repo.session.commit()
    return [_to_still_dto(still) for still in stills]


@router.get("/{file_id}/stills/{still_id}/preview")
@threaded
def get_still_image(
    file_id: int,
    still_id: int,
    repo: Repo = Depends(get_repo),
):
    """取截图原图（看大图用）

    路径以 /preview 结尾，<img> 可以用 ?session= 携带凭据；只返回库里登记过的路径。
    截图 ID 删除后可能被复用，响应要求每次重新验证（no-cache，靠 ETag/Last-Modified 回 304）。

    Raises:
        HTTPException: 截图不存在、不属于该文件，或图片已不在磁盘上（404）
    """
    still = _require_still(repo, file_id, still_id)
    source = Path(str(still.path))
    if not source.is_file():
        raise HTTPException(status_code=404, detail="Still image not found on disk")
    media_type, _ = guess_type(source.name)
    return FileResponse(
        path=str(source),
        media_type=media_type or "application/octet-stream",
        headers={"Cache-Control": STILL_CACHE_CONTROL},
    )


def _copy_atomically(source: Path, target: Path) -> None:
    """把文件复制到目标路径：先写同目录的临时文件，再原子替换，失败时删掉临时文件。

    Args:
        source: 源文件
        target: 目标文件（已存在时覆盖，覆盖已由保存对话框向用户确认）
    """
    temporary = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
    try:
        shutil.copyfile(source, temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _validate_save_target(raw: str) -> Path:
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


@router.post("/{file_id}/stills/{still_id}/save-as", response_model=MediaStillSavedDTO)
@threaded
def save_still_as(
    file_id: int,
    still_id: int,
    payload: MediaStillSaveAsDTO,
    repo: Repo = Depends(get_repo),
):
    """把截图复制到用户在保存对话框里选定的路径

    源图由服务端按截图 ID 解析，不经前端搬运字节。目标必须是绝对路径、
    父目录存在且不是目录；写入先落到同目录的临时文件再原子替换。

    Returns:
        MediaStillSavedDTO，path 为写入的路径（POSIX 形式）

    Raises:
        HTTPException: 截图不存在或图片已不在磁盘上（404）；目标路径不合法（400）；
            写入失败（500）
    """
    still = _require_still(repo, file_id, still_id)
    source = Path(str(still.path))
    if not source.is_file():
        raise HTTPException(status_code=404, detail="Still image not found on disk")
    target = _validate_save_target(payload.target)
    try:
        _copy_atomically(source, target)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"保存失败: {exc}") from exc
    return MediaStillSavedDTO(path=target.as_posix())
