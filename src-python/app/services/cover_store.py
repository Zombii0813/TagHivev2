"""上传图片（封面与媒体截图）的存取与回收

用户上传的封面图存进应用数据目录的 covers/，媒体截图存进 stills/，都按内容命名
（同一张图只存一份）；只写应用自己的数据目录，不碰工作区里的文件。
不放进 thumbnails/：那里会被缩略图清理按文件年龄删掉。

两个目录里的图可以互相引用（截图可以设为封面），所以回收时统一数四处引用：
媒体信息的封面（media_meta.cover_path）、标签头像或封面（tags.cover_path）、
目录封面（folder_covers.cover_path）、媒体截图（media_stills.path）。
更换封面、删除截图后，旧图如果已经没有任何地方在用，就删掉；回收必须在提交事务
之后调用，否则还会数到旧行。启动时另有一次清扫，处理文件被删除后级联掉的引用
留下的孤儿图。只删 covers/、stills/ 下按哈希命名的文件，工作区里的图片绝不删除。
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import time
import uuid
from pathlib import Path

from PIL import Image, UnidentifiedImageError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import settings
from ..db.models import FolderCover, MediaMeta, MediaStill, Tag
from ..utils.paths import normalized_path

logger = logging.getLogger(__name__)

# Pillow 识别出的格式 → 保存时的扩展名；MPO 是相机里常见的多帧 JPEG，按 JPEG 存
ALLOWED_FORMATS = {"JPEG": "jpg", "MPO": "jpg", "PNG": "png", "WEBP": "webp", "GIF": "gif", "BMP": "bmp"}
# 单张上传图的大小上限
MAX_COVER_BYTES = 20 * 1024 * 1024
# 上传图的文件名：内容哈希的前 32 位加扩展名；只有这种名字的文件才会被自动回收
_UPLOADED_NAME = re.compile(r"^[0-9a-f]{32}\.(jpg|png|webp|gif|bmp)$")


# 引用上传图的四列：(模型, 列)；回收与清扫都按这四列计数，漏掉一列就会误删在用的图
_REFERENCE_COLUMNS = (
    (MediaMeta, MediaMeta.cover_path),
    (Tag, Tag.cover_path),
    (FolderCover, FolderCover.cover_path),
    (MediaStill, MediaStill.path),
)
# 启动清扫的宽限期（秒）：上传封面是先上传、再写引用，两步之间的新图暂时无人引用
SWEEP_MIN_AGE_SECONDS = 3600


class CoverUploadError(ValueError):
    """上传的内容不能用作封面（不是图片、格式不支持等）"""


def covers_dir() -> Path:
    """上传封面图所在的目录。

    每次调用都读 settings，测试里可以 monkeypatch settings.covers_dir。

    Returns:
        <data_dir>/covers 的路径（不保证已存在）
    """
    return Path(settings.covers_dir)


def stills_dir() -> Path:
    """媒体截图所在的目录。

    每次调用都读 settings，测试里可以 monkeypatch settings.stills_dir。

    Returns:
        <data_dir>/stills 的路径（不保证已存在）
    """
    return Path(settings.stills_dir)


def managed_dirs() -> list[Path]:
    """存放上传图的全部目录：封面目录与截图目录。

    Returns:
        [covers_dir(), stills_dir()]
    """
    return [covers_dir(), stills_dir()]


def save_uploaded_cover(raw: bytes, target_dir: Path | None = None) -> Path:
    """校验上传的图片并按内容哈希存进封面目录。

    同一份内容只存一份：目标文件已存在时直接返回它。写入先落到同目录的临时文件，
    再原子替换，不会留下半张图。

    Args:
        raw: 图片的原始字节
        target_dir: 存放目录；不传时用 covers_dir()

    Returns:
        保存后的图片路径

    Raises:
        CoverUploadError: 不是能识别的图片，或格式不在支持范围内
    """
    if not raw:
        raise CoverUploadError("图片是空的")
    try:
        with Image.open(io.BytesIO(raw)) as image:
            image_format = image.format
            image.verify()
    except Image.DecompressionBombError as exc:
        # 像素多到不正常：DecompressionBombError 不是 OSError，要单独列出
        raise CoverUploadError("图片尺寸过大，不能用作封面") from exc
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as exc:
        raise CoverUploadError("不是能识别的图片") from exc

    extension = ALLOWED_FORMATS.get(image_format or "")
    if extension is None:
        raise CoverUploadError("只支持 JPG、PNG、WebP、GIF、BMP 图片")

    directory = target_dir or covers_dir()
    directory.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(raw).hexdigest()[:32]
    target = directory / f"{digest}.{extension}"
    if target.is_file():
        # 刷新修改时间：重新上传一张早已存在、暂时无人引用的图时，让它回到清扫宽限期内
        try:
            os.utime(target)
        except OSError:
            pass
        return target

    temporary = directory / f".{target.name}.{uuid.uuid4().hex}.tmp"
    try:
        temporary.write_bytes(raw)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def is_uploaded_cover(path: str | None, target_dir: Path | None = None) -> bool:
    """判断路径是不是上传到封面目录里的图（按哈希命名、就在封面目录下）。

    Args:
        path: 封面路径
        target_dir: 封面目录；不传时用 covers_dir()

    Returns:
        是上传图时为 True
    """
    if not path:
        return False
    candidate = Path(path)
    if not _UPLOADED_NAME.match(candidate.name):
        return False
    return normalized_path(candidate.parent) == normalized_path(target_dir or covers_dir())


def save_uploaded_still(raw: bytes) -> Path:
    """校验上传的截图并按内容哈希存进截图目录。

    与封面共用校验、哈希命名与原子写入。

    Args:
        raw: 图片的原始字节

    Returns:
        保存后的图片路径

    Raises:
        CoverUploadError: 不是能识别的图片，或格式不在支持范围内
    """
    return save_uploaded_cover(raw, stills_dir())


def is_managed_upload(path: str | Path | None) -> bool:
    """判断路径是不是上传进封面目录或截图目录的图（按哈希命名、就在其中一个目录下）。

    Args:
        path: 图片路径

    Returns:
        是上传图时为 True
    """
    if not path:
        return False
    return any(is_uploaded_cover(str(path), directory) for directory in managed_dirs())


def count_image_references(session: Session, path: str) -> int:
    """统计一张图被引用的次数：媒体封面、标签头像或封面、目录封面、媒体截图四列合计。

    Args:
        session: 数据库会话
        path: 图片路径（与库里存的形式一致，POSIX）

    Returns:
        引用总数
    """
    total = 0
    for model, column in _REFERENCE_COLUMNS:
        total += session.execute(
            select(func.count()).select_from(model).where(column == path)
        ).scalar() or 0
    return total


def _remove_upload(target: Path) -> bool:
    """删掉一张上传图，失败只记日志。

    Args:
        target: 图片路径

    Returns:
        真的删除了文件时为 True
    """
    if not target.is_file():
        return False
    try:
        target.unlink()
    except OSError as exc:
        logger.warning("Failed to remove unused uploaded image %s: %s", target, exc)
        return False
    return True


def release_uploaded_image(session: Session, path: str | None) -> bool:
    """图片不再被任何地方引用时，删掉这张上传图（封面目录或截图目录里的都算）。

    只处理两个目录下按哈希命名的上传图；四列引用里只要还有一处在用就保留。
    应在提交事务之后调用；删除失败只记日志。

    Args:
        session: 数据库会话
        path: 刚被替换、清除或删除的图片路径

    Returns:
        真的删除了文件时为 True
    """
    if not path or not is_managed_upload(path):
        return False
    if count_image_references(session, path):
        return False
    return _remove_upload(Path(path))


def release_uploaded_cover(session: Session, path: str | None, target_dir: Path | None = None) -> bool:
    """旧封面不再被任何地方引用时，删掉这张上传图。

    不传 target_dir 时，封面目录与截图目录里的上传图都处理（截图可以设为封面）；
    传了时只认该目录。媒体信息、标签头像或封面、目录封面、媒体截图里
    只要还有一处在用就保留。应在提交事务之后调用；删除失败只记日志。

    Args:
        session: 数据库会话
        path: 刚被替换或清除的封面路径
        target_dir: 只认这个目录里的上传图；不传时认封面目录与截图目录

    Returns:
        真的删除了文件时为 True
    """
    if target_dir is None:
        return release_uploaded_image(session, path)
    if not path or not is_uploaded_cover(path, target_dir):
        return False
    if count_image_references(session, path):
        return False
    return _remove_upload(Path(path))


def release_uploaded_still(session: Session, path: str | None) -> bool:
    """截图删除后，图片不再被任何地方引用时删掉它。

    与 release_uploaded_image 相同：截图设为封面后，删掉截图也不会误删封面。
    应在提交事务之后调用。

    Args:
        session: 数据库会话
        path: 被删截图的图片路径

    Returns:
        真的删除了文件时为 True
    """
    return release_uploaded_image(session, path)


def _referenced_uploads(session: Session) -> set[str]:
    """收集库里引用着的、形似上传图的路径（规范化后）。

    Args:
        session: 数据库会话

    Returns:
        规范化路径集合
    """
    referenced: set[str] = set()
    for _, column in _REFERENCE_COLUMNS:
        for (value,) in session.execute(select(column).where(column.is_not(None)).distinct()):
            name = Path(str(value)).name
            if _UPLOADED_NAME.match(name):
                referenced.add(normalized_path(str(value)))
    return referenced


def sweep_unused_uploads(session: Session, min_age_seconds: float = SWEEP_MIN_AGE_SECONDS) -> int:
    """清扫封面目录与截图目录里无人引用的上传图。

    只看按哈希命名的文件；修改时间在宽限期内的新图保留（上传封面是先上传、
    再写引用，中间这段时间图片暂时无人引用）。只读数据库、删少量文件，
    可以被强杀；单个文件删不掉只记日志。

    Args:
        session: 数据库会话
        min_age_seconds: 宽限期（秒），比这更新的文件不动

    Returns:
        删除的文件数
    """
    candidates: list[Path] = []
    threshold = time.time() - min_age_seconds
    for directory in managed_dirs():
        if not directory.is_dir():
            continue
        for entry in directory.iterdir():
            if not _UPLOADED_NAME.match(entry.name):
                continue
            try:
                if not entry.is_file() or entry.stat().st_mtime > threshold:
                    continue
            except OSError:
                continue
            candidates.append(entry)
    if not candidates:
        return 0
    referenced = _referenced_uploads(session)
    removed = 0
    for entry in candidates:
        if normalized_path(entry) in referenced:
            continue
        # 读完引用集合后再看一次修改时间：期间被重新上传（刷新了修改时间）的图留给它的引用方
        try:
            if entry.stat().st_mtime > threshold:
                continue
        except OSError:
            continue
        if _remove_upload(entry):
            removed += 1
    return removed
