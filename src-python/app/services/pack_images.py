"""工作区数据包里的图片：封面与照片

封面和照片墙的图存在本机的应用数据目录，工作区的数据要能带着走，就得把图片也放进
工作区。每张图片在数据包里按内容哈希存一份，只在第一次用到时写。

数据包里用一条「封面记录」指明一张图，与机器无关：

- ``{"image": "covers/<哈希>.jpg"}``：图片在数据包里。``covers``、``stills`` 是它在
  应用数据目录里的位置；照片同时设为封面时两处是同一个文件，界面才认得出「当前封面」。
- ``{"file": "电影/封面.jpg"}``：就是工作区里的文件，只记相对路径。
- ``{"mode": "thumbnail"}``：固定用视频自己的截图。
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
from pathlib import Path
from typing import Any, Iterable

from PIL import Image, ImageOps
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ..db.models import File, FolderCover, MediaMeta, Tag, WorkspacePackImage
from ..utils.media_reader import open_media
from ..utils.paths import is_within, path_prefix
from . import cover_store, pack_format

logger = logging.getLogger(__name__)

# 数据包里引用图片的写法；内容来自外部，不符合的一律不认，不会被带到别的目录去
_REFERENCE = re.compile(r"^(covers|stills)/([0-9a-f]{32})\.(jpg|png|webp|gif|bmp)$")
# 工作区以外的大图当封面时，存进数据包的是缩小后的版本：封面最多铺满一屏，不需要原图
_ORIGINAL_MAX_BYTES = 1024 * 1024
_COVER_MAX_SIDE = 1600
_COVER_QUALITY = 88


def is_reference(value: Any) -> bool:
    """判断是不是合法的图片引用。

    Args:
        value: 数据包里的值

    Returns:
        形如 ``covers/<哈希>.jpg`` 时为 True
    """
    return isinstance(value, str) and _REFERENCE.match(value) is not None


def local_path(reference: str) -> Path:
    """图片引用在本机的位置（图片不一定已经在那里）。

    Args:
        reference: 合法的图片引用

    Returns:
        应用数据目录里的路径
    """
    folder, name = reference.split("/", 1)
    return (cover_store.stills_dir() if folder == "stills" else cover_store.covers_dir()) / name


def _portable_bytes(source: Path) -> bytes:
    """取一张本地图片适合放进数据包的内容。

    Args:
        source: 图片路径

    Returns:
        格式受支持且不大的返回原文件内容，其余缩小后转成 WebP

    Raises:
        Exception: 读不到文件、不是能识别的图片或内容不正常，类型由 Pillow 决定
    """
    with open_media(source) as reader, Image.open(reader) as image:
        if image.format in cover_store.ALLOWED_FORMATS and source.stat().st_size <= _ORIGINAL_MAX_BYTES:
            reader.seek(0)
            return reader.read()
        has_alpha = "A" in image.getbands() or "transparency" in image.info
        frame = ImageOps.exif_transpose(image).convert("RGBA" if has_alpha else "RGB")
        frame.thumbnail((_COVER_MAX_SIDE, _COVER_MAX_SIDE), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        frame.save(buffer, "WEBP", quality=_COVER_QUALITY)
        return buffer.getvalue()


class ImageReferences:
    """把本机的封面路径换成与机器无关的封面记录。

    工作区以外的图片要读内容、缩小后才知道哈希，结果按「路径、大小、修改时间」记进数据库，
    同一张图只算一次。
    """

    def __init__(self) -> None:
        """初始化空的缓存。"""
        self._outside: dict[tuple[str, int, int], str | None] = {}
        self._sources: dict[str, Path] = {}

    def prepare(self, session: Session, workspace: str) -> None:
        """先算好一个工作区要用到的外部图片。每张大图要一秒多，不能等占了数据库写锁再算。

        Args:
            session: 数据库会话，算出新结果时提交
            workspace: 工作区根（POSIX 形式）
        """
        paths = set(session.execute(
            select(Tag.cover_path).where(or_(Tag.workspace.is_(None), Tag.workspace == workspace))
            .union(
                select(MediaMeta.cover_path).join(File, File.id == MediaMeta.file_id)
                .where(path_prefix(File.path, workspace)),
                select(FolderCover.cover_path).where(path_prefix(FolderCover.folder_path, workspace, include_self=True)),
            )
        ).scalars())
        outside = [
            path for path in paths
            if path and not cover_store.is_managed_upload(path) and not is_within(path, workspace)
        ]
        for path in outside:
            source = Path(path)
            key = self._key(source)
            if key is None or key in self._outside:
                continue
            stamp = f"{key[1]}:{key[2]}"
            row = session.get(WorkspacePackImage, key[0])
            if row is None or row.stamp != stamp:
                try:
                    reference = self._compute(source)
                except OSError:
                    continue  # 只是这次读不到，下次再算
                row = session.merge(WorkspacePackImage(path=key[0], stamp=stamp, reference=reference))
                session.commit()
            self._outside[key] = row.reference
            if row.reference:
                self._sources[row.reference] = source

    def cover(self, path: str | None, workspace: str) -> dict[str, str] | None:
        """封面路径对应的封面记录。

        Args:
            path: 本机的封面路径
            workspace: 工作区根（POSIX 形式）

        Returns:
            封面记录；没有封面，或是工作区以外的视频、读不到的图片时为 None
        """
        if not path:
            return None
        if cover_store.is_managed_upload(path):
            return {"image": self.still(path)}
        if is_within(path, workspace):
            return {"file": Path(path).as_posix()[len(workspace.rstrip("/")) + 1:]}
        reference = self._outside_reference(Path(path))
        return {"image": reference} if reference else None

    @staticmethod
    def still(path: str) -> str:
        """应用数据目录里的图片对应的引用。

        Args:
            path: covers/ 或 stills/ 里的图片路径

        Returns:
            图片引用
        """
        folder = "stills" if cover_store.is_uploaded_cover(path, cover_store.stills_dir()) else "covers"
        return f"{folder}/{Path(path).name}"

    @staticmethod
    def _key(source: Path) -> tuple[str, int, int] | None:
        """图片的标识：路径、大小、修改时间。

        Args:
            source: 图片路径

        Returns:
            标识；读不到时为 None
        """
        try:
            stat = source.stat()
        except OSError:
            return None
        return source.as_posix(), stat.st_size, stat.st_mtime_ns

    @staticmethod
    def _compute(source: Path) -> str | None:
        """读出图片，算它的引用。

        Args:
            source: 图片路径

        Returns:
            图片引用；不是能识别的图片时为 None

        Raises:
            OSError: 暂时读不到，例如被别的程序独占、网盘上的文件还没下载
        """
        try:
            with open_media(source) as reader:
                reader.read(1)
        except OSError as exc:
            logger.info("[pack] cover outside the workspace not readable %s: %s", source, exc)
            raise
        try:
            raw = _portable_bytes(source)
            with Image.open(io.BytesIO(raw)) as image:
                extension = cover_store.ALLOWED_FORMATS[image.format or ""]
            return f"covers/{hashlib.sha256(raw).hexdigest()[:32]}.{extension}"
        except Exception as exc:  # 坏图让 Pillow 抛出的异常类型不固定
            logger.info("[pack] cover outside the workspace not included %s: %s", source, exc)
            return None

    def _outside_reference(self, source: Path) -> str | None:
        """工作区以外的一张图片的引用。

        Args:
            source: 图片路径

        Returns:
            图片引用；读不到或不是图片时为 None
        """
        key = self._key(source)
        if key is None:
            return None
        if key not in self._outside:
            try:
                reference = self._outside[key] = self._compute(source)
            except OSError:
                return None
            if reference:
                self._sources[reference] = source
        return self._outside[key]

    def content(self, reference: str) -> bytes | None:
        """读出一张图片放进数据包的内容。

        Args:
            reference: 图片引用

        Returns:
            图片内容；本机没有时为 None
        """
        path = local_path(reference)
        try:
            if path.is_file():
                return path.read_bytes()
            source = self._sources.get(reference)
            return _portable_bytes(source) if source is not None else None
        except Exception as exc:  # 同上
            logger.warning("[pack] cannot read image %s: %s", reference, exc)
            return None


def collect_references(state: dict[str, Any]) -> set[str]:
    """列出一份工作区数据用到的全部图片引用。

    Args:
        state: 工作区数据，结构见 pack_state

    Returns:
        图片引用集合
    """
    covers = [item.get("cover") for item in state["tags"].values()]
    covers += [item.get("cover") for item in state["files"].values()]
    covers += state["folders"].values()
    references = {cover["image"] for cover in covers if cover and "image" in cover}
    for item in state["files"].values():
        references.update(item.get("stills", ()))
    return references


def _digest(reference: str) -> str:
    """取出引用里的内容哈希。

    Args:
        reference: 图片引用

    Returns:
        32 位十六进制哈希
    """
    return reference.split("/", 1)[1].split(".", 1)[0]


def by_digest(references: Iterable[str]) -> dict[str, str]:
    """按内容哈希归并图片引用：同一张图既是照片又是封面时，数据包里只存一份。

    Args:
        references: 图片引用

    Returns:
        内容哈希到其中一个引用
    """
    return {_digest(reference): reference for reference in references}


def restore_images(pack: Path, references: Iterable[str]) -> int:
    """把本机缺少的图片从数据包取到应用数据目录。

    Args:
        pack: 数据包路径
        references: 需要的图片引用

    Returns:
        没能取到的图片数：数据包里没有，或内容损坏

    Raises:
        OSError: 写入应用数据目录失败
    """
    wanted = [reference for reference in references if not local_path(reference).is_file()]
    contents = pack_format.read_images(pack, map(_digest, wanted), cover_store.MAX_COVER_BYTES)
    missing = 0
    for index, reference in enumerate(wanted):
        try:
            raw = next(contents)
        except (OSError, pack_format.PackError) as exc:
            logger.warning("[pack] images not available %s: %s", pack, exc)
            return missing + len(wanted) - index
        # 哈希与内容对得上，保存后的文件名才会就是引用里写的那个
        if raw is None or hashlib.sha256(raw).hexdigest()[:32] != _digest(reference):
            logger.warning("[pack] image not available %s", reference)
            missing += 1
            continue
        target = local_path(reference)
        try:
            missing += cover_store.save_uploaded_cover(raw, target.parent).name != target.name
        except cover_store.CoverUploadError as exc:
            logger.warning("[pack] skip image %s: %s", reference, exc)
            missing += 1
    return missing
