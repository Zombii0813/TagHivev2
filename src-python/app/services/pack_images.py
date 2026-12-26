"""标签包里的图片：封面与照片的收集、写出、读回

封面和照片墙的图存在本机，路径换一台机器就失效，所以随标签包带上图片本身。
图片可能有几千张、合计几个 GB，整包读进内存放不下，因此写出和读回都逐张进行：
主体 JSON 写在一行里，``images`` 是最后一个键，它的每一项各占一行::

    {"schema_version": 4, ..., "images":{
    "i_ab12": "<base64>",
    "i_cd34": "<base64>"
    }}

整体仍是一个合法的 JSON 对象，不认识 ``images`` 的旧版本照常读取其余内容。
预览只需要读第一行；提交时再从头逐行取需要的图。
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import logging
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Callable, Collection, Iterator

from PIL import Image, ImageOps

from ..utils.media_reader import open_media
from ..utils.paths import normalized_path
from . import cover_store

logger = logging.getLogger(__name__)

# 主体那一行的结尾；读取时据此判断后面跟着逐行的图片
_IMAGES_OPEN = ',"images":{'
# 用工作区里（或别处）的大图当封面时，包里带的是缩小后的版本：封面最多铺满一屏，
# 几十 MB 的原图没有必要
_ORIGINAL_MAX_BYTES = 1024 * 1024
_COVER_MAX_SIDE = 1600
_COVER_QUALITY = 88
# gzip 流损坏或被截断时的异常
STREAM_ERRORS = (OSError, EOFError, zlib.error)


@dataclass(frozen=True)
class PackFile:
    """磁盘上的一个标签包，提交导入时据此确认它还是预览时的那一份。

    Attributes:
        path: 标签包路径
        size: 预览时的大小（字节）
        mtime_ns: 预览时的修改时间（纳秒）
    """

    path: Path
    size: int
    mtime_ns: int

    @classmethod
    def of(cls, path: Path) -> PackFile:
        """记下标签包当前的大小与修改时间。

        Args:
            path: 标签包路径

        Returns:
            标签包信息

        Raises:
            OSError: 文件不存在或读不到
        """
        stat = path.stat()
        return cls(path=path, size=stat.st_size, mtime_ns=stat.st_mtime_ns)

    def unchanged(self) -> bool:
        """标签包是否还在原处、内容没有换过。

        Returns:
            大小与修改时间都没变时为 True
        """
        try:
            return PackFile.of(self.path) == self
        except OSError:
            return False


class ImageCollector:
    """导出时收集封面与照片，编码后写进暂存文件，等主体写完再接上去。

    同一张图只写一份：上传图按内容命名，文件名就是内容标识；其他图片按路径认。

    Attributes:
        failed: 没能带上、也没有工作区内相对路径可用的源图路径
    """

    def __init__(self, spool: BinaryIO, relative: Callable[[str], str | None]) -> None:
        """初始化。

        Args:
            spool: 暂存图片的可读写二进制文件
            relative: 把 POSIX 路径换成工作区内相对路径的函数，不在工作区里时返回 None
        """
        self._spool = spool
        self._relative = relative
        self._ids: dict[str, str | None] = {}
        self._written: set[str] = set()
        self.failed: set[str] = set()

    @property
    def count(self) -> int:
        """已写进暂存文件的图片数。"""
        return len(self._written)

    def cover(self, path: str | None) -> dict[str, Any] | None:
        """收集一张封面。

        Args:
            path: 封面图片或视频的本机路径，没有封面时为空

        Returns:
            包里的封面记录：``image`` 是图片标识，``file``、``size`` 是工作区内的相对路径
            与大小（目标机器上有同一个文件时直接引用它）；没有封面或哪样都给不出时为 None
        """
        if not path:
            return None
        source = Path(path)
        record: dict[str, Any] = {}
        image_id = self._collect(source)
        if image_id is not None:
            record["image"] = image_id
        rel = self._relative(source.as_posix())
        if rel:
            try:
                record["size"] = source.stat().st_size
                record["file"] = rel
            except OSError:
                pass
        if not record:
            self.failed.add(source.as_posix())
            return None
        return record

    def still(self, path: str) -> str | None:
        """收集一张照片。

        Args:
            path: 照片的本机路径

        Returns:
            图片标识；读不到时为 None
        """
        image_id = self._collect(Path(path))
        if image_id is None:
            self.failed.add(Path(path).as_posix())
        return image_id

    def _collect(self, source: Path) -> str | None:
        """把一张图编码进暂存文件，已收集过的直接返回标识。

        Args:
            source: 图片路径

        Returns:
            图片标识；不是图片或读不到时为 None
        """
        key = normalized_path(source)
        if key in self._ids:
            return self._ids[key]
        uploaded = cover_store.is_managed_upload(source)
        image_id: str | None = f"i_{source.stem}" if uploaded else f"p_{len(self._ids)}"
        if image_id not in self._written:
            try:
                raw = source.read_bytes() if uploaded else _portable_bytes(source)
            except Exception as exc:  # 坏图让 Pillow 抛出的异常类型不固定（EXIF 不规范时是 struct.error、TypeError）
                logger.info("[tag_transfer] image not embedded %s: %s", source, exc)
                image_id = None
            else:
                separator = b",\n" if self._written else b""
                self._spool.write(separator + json.dumps(image_id).encode("ascii") + b': "')
                self._spool.write(base64.b64encode(raw) + b'"')
                self._written.add(image_id)
        self._ids[key] = image_id
        return image_id


def _portable_bytes(source: Path) -> bytes:
    """取一张本地图片适合放进标签包的内容。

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


def write_body(stream: BinaryIO, body: dict[str, Any], spool: BinaryIO) -> None:
    """写出标签包主体，把暂存的图片接在最后。

    Args:
        stream: 目标流（已套上 gzip）
        body: 不含图片的主体
        spool: ImageCollector 写好的暂存文件
    """
    text = json.dumps(body, ensure_ascii=False)
    if not spool.tell():
        stream.write(text.encode("utf-8"))
        return
    stream.write(text[:-1].encode("utf-8") + _IMAGES_OPEN.encode("ascii") + b"\n")
    spool.seek(0)
    while chunk := spool.read(1024 * 1024):
        stream.write(chunk)
    stream.write(b"\n}}")


def read_body(stream: BinaryIO) -> Any:
    """读出标签包主体，不读图片。

    Args:
        stream: 解压后的流，位于开头

    Returns:
        JSON 顶层值；后面带着图片时，``images`` 为空对象

    Raises:
        UnicodeDecodeError: 不是 UTF-8
        json.JSONDecodeError: 不是合法的 JSON
    """
    first = stream.readline().rstrip(b"\r\n")
    if first.endswith(_IMAGES_OPEN.encode("ascii")):
        return json.loads(first.decode("utf-8") + "}}")
    return json.loads((first + b"\n" + stream.read()).decode("utf-8"))


def _iter_images(stream: BinaryIO, wanted: Collection[str]) -> Iterator[tuple[str, bytes]]:
    """逐行取出需要的图片。

    Args:
        stream: 解压后的流，位于开头
        wanted: 需要的图片标识

    Yields:
        (图片标识, 图片内容)；内容损坏的跳过
    """
    if not stream.readline().rstrip(b"\r\n").endswith(_IMAGES_OPEN.encode("ascii")):
        return
    for line in stream:
        entry = line.strip().rstrip(b",")
        if entry == b"}}":
            return
        try:
            ((image_id, encoded),) = json.loads(b"{" + entry + b"}").items()
            if image_id in wanted:
                yield image_id, base64.b64decode(encoded, validate=True)
        except (ValueError, TypeError, binascii.Error) as exc:
            logger.warning("[tag_transfer] skip broken image entry: %s", exc)


def save_images(stream: BinaryIO, covers: Collection[str], stills: Collection[str]) -> dict[str, str]:
    """把需要的图片存进应用数据目录。

    被当作照片用的存进 stills/，其余存进 covers/：照片同时设为封面时两处是同一个文件，
    界面才认得出「这张是当前封面」。最后没用上的图由启动时的清扫回收。

    Args:
        stream: 解压后的流，位于开头
        covers: 用作封面的图片标识
        stills: 用作照片的图片标识

    Returns:
        {图片标识: 保存后的 POSIX 路径}；包里没有、或不能识别的图片不在结果里

    Raises:
        OSError: 写入失败（磁盘已满等）
    """
    wanted = set(covers) | set(stills)
    saved: dict[str, str] = {}
    for image_id, raw in _iter_images(stream, wanted):
        if len(raw) > cover_store.MAX_COVER_BYTES:
            continue
        try:
            save = cover_store.save_uploaded_still if image_id in stills else cover_store.save_uploaded_cover
            saved[image_id] = save(raw).as_posix()
        except cover_store.CoverUploadError as exc:
            logger.warning("[tag_transfer] skip image %s: %s", image_id, exc)
        if len(saved) == len(wanted):
            break
    return saved
