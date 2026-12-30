"""工作区数据包的文件格式（.thepack）

标签数据与图片在同一个文件里。图片合计可能有几个 GB，改一个标签不能把它们全部重写，所以
保存时只在末尾追加，再改写开头的入口指过去::

    0      b"THEPACK" + 格式版本
    4096   入口甲    序号、目录的位置与长度、校验值
    8192   入口乙    同上；两个入口轮流写，序号大的有效
    12288  内容      图片、标签数据、目录，每段各自编码并带校验值

目录记着标签数据和每张图片的位置，总在一次保存的最后。写到一半断电、拔盘时入口还指着上一次
保存的内容，没写完的尾巴下次被盖掉。作废的旧内容攒多了，就整理成一个新文件替换掉原来的。

内容经过编码，其他软件打不开，也看不出里面是什么。编码用的密钥写在应用里：
数据包要能在任何一台装了 TagHive 的机器上直接打开，所以这不是保密手段，
挡不住专门去拆解应用的人。
"""

from __future__ import annotations

import ctypes
import hashlib
import hmac
import json
import logging
import os
import stat
import struct
import sys
import time
import uuid
import zlib
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable, Iterable, Iterator

from ..utils.ignore import PACK_SUFFIX

logger = logging.getLogger(__name__)

MAGIC = b"THEPACK"
FORMAT_VERSION = 1

_NONCE_SIZE = 16
_MAC_SIZE = 32
_PREFIX_SIZE = _NONCE_SIZE + _MAC_SIZE
_ENTRY = struct.Struct("<QQQ")
# 两个入口各占一个扇区：写其中一个时断电，不会连累另一个
_ENTRY_OFFSETS = (4096, 8192)
_CONTENT_START = 12288
# 加锁用的字节，在文件头的空白处，读取时不会碰到
_LOCK_OFFSET = 2048
# 作废内容超过这么多、且超过有效内容的一半才整理
_COMPACT_MIN_BYTES = 4 * 1024 * 1024
# 写到一半被强杀留下的临时文件，放这么久才删：另一台机器可能正在写
_LEFTOVER_SECONDS = 3600
# 换掉它，已有的数据包就都读不出来了
_KEY = bytes.fromhex("8f1d6a52c47be0933e5bd9a1f7240c68b2ea5513970fd4867a3cc81e09f56db4")


class PackError(ValueError):
    """数据包不能读取"""


class PackDamagedError(PackError):
    """不是数据包，或内容不完整、被改动过"""


class PackVersionError(PackError):
    """由更新版本的应用保存，当前版本不认识"""


def _apply_keystream(data: bytes, nonce: bytes) -> bytes:
    """编码或还原内容（同一个运算，做两次还原）。

    Args:
        data: 内容
        nonce: 编码参数

    Returns:
        等长的结果
    """
    stream = hashlib.shake_256(_KEY + nonce).digest(len(data))
    return (int.from_bytes(data, "little") ^ int.from_bytes(stream, "little")).to_bytes(len(data), "little")


def _mac(nonce: bytes, body: bytes) -> bytes:
    """计算校验值。

    Args:
        nonce: 编码参数
        body: 编码后的内容

    Returns:
        32 字节的校验值
    """
    return hashlib.blake2b(nonce + body, key=_KEY, digest_size=_MAC_SIZE).digest()


Stamp = tuple[int, int]
Span = tuple[int, int]


@dataclass(frozen=True)
class _Directory:
    """数据包的目录

    Attributes:
        sequence: 保存的序号
        end: 有效内容的结尾，下一次保存从这里写起
        data: 标签数据的位置与长度
        images: 每张图片的位置与长度，键是内容哈希
    """

    sequence: int
    end: int
    data: Span
    images: dict[str, Span]


def _encode(data: bytes) -> bytes:
    """编码一段内容。

    Args:
        data: 原始内容

    Returns:
        编码参数、校验值与编码后的内容
    """
    nonce = hashlib.blake2b(data, key=_KEY, digest_size=_NONCE_SIZE).digest()
    body = _apply_keystream(data, nonce)
    return nonce + _mac(nonce, body) + body


def _decode(raw: bytes) -> bytes:
    """还原一段内容。

    Args:
        raw: 编码后的一段

    Returns:
        原始内容

    Raises:
        PackDamagedError: 内容不完整或被改动过
    """
    nonce, mac, body = raw[:_NONCE_SIZE], raw[_NONCE_SIZE:_PREFIX_SIZE], raw[_PREFIX_SIZE:]
    if len(raw) < _PREFIX_SIZE or not hmac.compare_digest(mac, _mac(nonce, body)):
        raise PackDamagedError("内容不完整")
    return _apply_keystream(body, nonce)


def file_stamp(path: Path) -> Stamp | None:
    """文件的大小与修改时间，用来判断它有没有被别处改过。

    Args:
        path: 文件路径

    Returns:
        (大小, 修改时间)；文件不存在时为 None

    Raises:
        OSError: 读不了，例如没有权限
    """
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_size, info.st_mtime_ns


def _read_span(file: BinaryIO, span: Span) -> bytes:
    """读出文件里的一段。

    Args:
        file: 数据包
        span: 位置与长度

    Returns:
        这一段的字节，文件不够长时较短
    """
    file.seek(span[0])
    return file.read(span[1])


def _read_directory(file: BinaryIO) -> _Directory:
    """读出最近一次完整保存的目录。

    Args:
        file: 数据包

    Returns:
        目录

    Raises:
        PackDamagedError: 不是数据包，或内容不完整
        PackVersionError: 由更新版本的应用保存
    """
    size = file.seek(0, os.SEEK_END)
    header = _read_span(file, (0, len(MAGIC) + 1))
    if not header.startswith(MAGIC) or len(header) <= len(MAGIC):
        raise PackDamagedError("不是 TagHive 的数据文件")
    if header[len(MAGIC)] > FORMAT_VERSION:
        raise PackVersionError("由更新版本的 TagHive 保存")
    entries = []
    for offset in _ENTRY_OFFSETS:
        try:
            entries.append(_ENTRY.unpack(_decode(_read_span(file, (offset, _PREFIX_SIZE + _ENTRY.size)))))
        except PackDamagedError:
            continue  # 第一次保存时另一个入口还空着
    for sequence, start, length in sorted(entries, reverse=True):
        end = start + length
        if end > size:
            continue
        try:
            body = json.loads(zlib.decompress(_decode(_read_span(file, (start, length)))))
            images = {name: _checked(span, end) for name, span in body["images"].items()}
            return _Directory(sequence, end, _checked(body["data"], end), images)
        except (PackDamagedError, KeyError, TypeError, ValueError, AttributeError, zlib.error):
            continue
    raise PackDamagedError("内容不完整")


def _checked(span: object, end: int) -> Span:
    """核对目录里的一处位置：数据包可能来自别人。

    Args:
        span: 目录里写的位置与长度
        end: 有效内容的结尾

    Returns:
        位置与长度

    Raises:
        ValueError: 不是位置，或落在内容以外
    """
    start, length = span  # type: ignore[misc]
    if type(start) is not int or type(length) is not int or start < _CONTENT_START or length < 0 or start + length > end:
        raise ValueError("位置不正确")
    return start, length


def read_data(path: Path) -> bytes:
    """读出标签数据。

    Args:
        path: 数据包路径

    Returns:
        标签数据

    Raises:
        OSError: 读不到文件
        PackDamagedError: 不是数据包，或内容不完整、被改动过
        PackVersionError: 由更新版本的应用保存
    """
    with open(path, "rb", buffering=0) as file:
        return _decode(_read_span(file, _read_directory(file).data))


def read_images(path: Path, names: Iterable[str], max_bytes: int) -> Iterator[bytes | None]:
    """逐张读出图片。

    Args:
        path: 数据包路径
        names: 图片的内容哈希
        max_bytes: 单张图片的大小上限，更大的不读

    Yields:
        与 names 逐个对应的图片内容；数据包里没有、太大或已损坏时为 None

    Raises:
        OSError: 读不到文件
        PackError: 数据包读不了
    """
    with open(path, "rb", buffering=0) as file:
        images = _read_directory(file).images
        for name in names:
            span = images.get(name)
            if span is None or span[1] > max_bytes + _PREFIX_SIZE:
                yield None
                continue
            try:
                yield _decode(_read_span(file, span))
            except PackDamagedError:
                yield None


class _Writer:
    """从某个位置起往数据包里一段接一段地写。"""

    def __init__(self, file: BinaryIO, position: int) -> None:
        """记下从哪里写起。

        Args:
            file: 可写的数据包
            position: 起始位置
        """
        self._file = file
        self._position = position

    def put(self, raw: bytes) -> Span:
        """写入一段。

        Args:
            raw: 编码后的一段

        Returns:
            位置与长度
        """
        span = self._position, len(raw)
        _write_at(self._file, self._position, raw)
        self._position += len(raw)
        return span

    def finish(self, sequence: int, data: Span, images: dict[str, Span]) -> None:
        """写入目录，全部落盘后再改写入口：到这一步，前面写的才生效。

        Args:
            sequence: 这次保存的序号
            data: 标签数据的位置
            images: 每张图片的位置
        """
        body = json.dumps({"data": data, "images": images}, separators=(",", ":")).encode()
        span = self.put(_encode(zlib.compress(body, 6)))
        os.fsync(self._file.fileno())
        _write_at(self._file, _ENTRY_OFFSETS[sequence % 2], _encode(_ENTRY.pack(sequence, *span)))
        os.fsync(self._file.fileno())


def _write_at(file: BinaryIO, position: int, raw: bytes) -> None:
    """从指定位置写入全部字节。

    Args:
        file: 可写的数据包（不带缓冲）
        position: 起始位置
        raw: 内容
    """
    file.seek(position)
    view = memoryview(raw)
    while view:
        view = view[file.write(view):]


def save(
    path: Path, data: bytes, images: Iterable[str], content: Callable[[str], bytes | None], expected: Stamp | None
) -> bool:
    """保存标签数据，并补上文件里还没有的图片。

    Args:
        path: 数据包路径；不存在时新建，默认设为隐藏
        data: 标签数据
        images: 用到的全部图片（内容哈希），其余的不再保留
        content: 按内容哈希取图片内容；取不到时返回 None，跳过这张
        expected: 上次读写后的文件标识，文件不存在为 None

    Returns:
        准备写时文件已被别处改过为 False，此时文件没有变化

    Raises:
        OSError: 写入失败
        PackError: 现有的数据包读不了
    """

    def append(file: BinaryIO, current: _Directory) -> None:
        """在现有内容后面写入新图片与标签数据。"""
        writer = _Writer(file, current.end)
        spans: dict[str, Span] = {}
        for name in images:
            span = current.images.get(name)
            if span is None:
                raw = content(name)
                if raw is None:
                    continue
                span = writer.put(_encode(raw))
            spans[name] = span
        writer.finish(current.sequence + 1, writer.put(_encode(data)), spans)

    if expected is None:
        return _write_new(path, None, lambda file: append(file, _Directory(0, _CONTENT_START, (0, 0), {})))
    if file_stamp(path) != expected:
        return False
    with open(path, "r+b", buffering=0) as file, _locked(file):
        # 等锁的时候，另一台机器可能刚写完
        if file_stamp(path) != expected:
            return False
        append(file, _read_directory(file))
    _compact(path)
    return True


def _compact(path: Path) -> None:
    """作废的旧内容太多时，把有效的部分整理成一个新文件。做不成不影响已保存的内容，下次再试。

    Args:
        path: 数据包路径
    """
    try:
        expected = file_stamp(path)
        with open(path, "rb", buffering=0) as source:
            current = _read_directory(source)
            used = current.data[1] + sum(length for _, length in current.images.values())
            if current.end - _CONTENT_START - used <= max(_COMPACT_MIN_BYTES, used // 2):
                return

        def copy(file: BinaryIO) -> None:
            """把有效的部分原样抄过去。"""
            writer = _Writer(file, _CONTENT_START)
            with open(path, "rb", buffering=0) as source:
                spans = {name: writer.put(_read_span(source, span)) for name, span in current.images.items()}
                writer.finish(current.sequence + 1, writer.put(_read_span(source, current.data)), spans)

        _write_new(path, expected, copy)
    except (OSError, PackError) as exc:
        logger.info("[pack] not compacted %s: %s", path, exc)


def _write_new(path: Path, expected: Stamp | None, fill: Callable[[BinaryIO], None]) -> bool:
    """写一个完整的新文件再替换过去，中途断开不会留下半个文件。

    Args:
        path: 数据包路径
        expected: 现有文件的标识，不存在为 None
        fill: 写入内容

    Returns:
        替换前发现文件已被别处改过时为 False

    Raises:
        OSError: 写入失败
    """
    for leftover in path.parent.glob(f".taghive.*.tmp{PACK_SUFFIX}"):
        try:
            if leftover.stat().st_mtime < time.time() - _LEFTOVER_SECONDS:
                leftover.unlink()
        except OSError as exc:
            logger.info("[pack] cannot remove %s: %s", leftover, exc)
    temporary = path.with_name(f".taghive.{uuid.uuid4().hex}.tmp{PACK_SUFFIX}")
    try:
        with open(temporary, "xb", buffering=0) as file:
            _write_at(file, 0, MAGIC + bytes([FORMAT_VERSION]))
            fill(file)
        # 用户自己取消了隐藏的，整理后照旧可见
        if expected is None or _is_hidden(path):
            _hide(temporary)
        if file_stamp(path) != expected:
            return False
        os.replace(temporary, path)
        return True
    finally:
        temporary.unlink(missing_ok=True)


def _is_hidden(path: Path) -> bool:
    """文件在 Windows 里有没有「隐藏」属性。其他系统靠文件名开头的点隐藏。

    Args:
        path: 文件路径

    Returns:
        有「隐藏」属性时为 True
    """
    return bool(getattr(path.stat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN)


def _hide(path: Path) -> None:
    """给文件加上 Windows 的「隐藏」属性。加不上（有的网络盘不支持）不影响使用。

    Args:
        path: 文件路径
    """
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetFileAttributesW(str(path), stat.FILE_ATTRIBUTE_HIDDEN)


@contextmanager
def _locked(file: BinaryIO) -> Iterator[None]:
    """写入期间不让另一台机器同时写：两边都往末尾追加会互相盖掉。

    Args:
        file: 可写的数据包

    Raises:
        OSError: 等了十秒别处仍占着
    """
    if sys.platform == "win32":
        import msvcrt

        file.seek(_LOCK_OFFSET)
        msvcrt.locking(file.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            file.seek(_LOCK_OFFSET)
            msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(file.fileno(), fcntl.LOCK_EX)
        yield  # 关闭文件时释放
