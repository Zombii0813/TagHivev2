"""文件系统与 SQL 共用的路径边界规则。"""

import os
from pathlib import Path


def normalized_path(value: str | Path) -> str:
    """规范化路径，用于边界比较。

    Args:
        value: 文件或目录路径。
    """
    return os.path.normcase(os.path.abspath(value)).replace("\\", "/").rstrip("/")


def is_within(path: str | Path, root: str | Path) -> bool:
    """判断路径等于根目录或位于其子树内。"""
    path_value, root_value = normalized_path(path), normalized_path(root)
    return path_value == root_value or path_value.startswith(root_value + "/")


def path_prefix(column, root: str | Path, include_self: bool = False):
    """构造转义 SQL 通配符后的目录子树条件。"""
    prefix = Path(root).as_posix().rstrip("/")
    escaped = prefix.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    clause = column.like(escaped + "/%", escape="!")
    return (clause | (column == prefix)) if include_self else clause


def path_range_prefix(column, root: str | Path, include_self: bool = False):
    """构造能走路径索引的目录子树条件（按字节区分大小写）。

    path_prefix 用的 LIKE 默认不区分大小写，SQLite 用不上 BINARY 的 idx_files_path，
    只能整表扫描。这里改写成 ``column >= 'root/' AND column < 'root0'``（``'0'`` 是
    ``'/'`` 的下一个字符），子树里的路径恰好落在这个区间里，查询按索引范围取行，
    开销只与子树大小有关。区间比较区分大小写，只适合路径与入库路径同源、大小写一致的场合
    （例如后端 _build_child_dirs 派生的目录卡片路径）；用户输入的路径仍用 path_prefix。

    Args:
        column: 存 POSIX 路径的列，例如 ``File.path``。
        root: 目录路径。
        include_self: 为真时连同路径恰好等于目录本身的行。

    Returns:
        可直接放进 ``where`` 的 SQLAlchemy 条件。
    """
    prefix = Path(root).as_posix().rstrip("/")
    clause = (column >= prefix + "/") & (column < prefix + "0")
    return (clause | (column == prefix)) if include_self else clause


# 一个媒体库最多的范围目录数：范围是多个路径前缀的「或」，太多会拖慢每一次查询
MAX_LIBRARY_ROOTS = 64


def outermost_roots(roots: list[str]) -> list[str]:
    """去掉被别的目录包住的目录，只留外层的，保持第一次出现的先后。

    范围目录取并集，某个目录已经在另一个目录之内时它是多余的；按 is_within
    判断（大小写不敏感的平台上 ``E:/A`` 与 ``e:/a`` 算同一个目录，留先出现的写法）。

    Args:
        roots: POSIX 形式的目录列表，可以有重复。

    Returns:
        互不包含的目录，顺序按它们在 roots 里第一次出现的位置。
    """
    kept: list[str] = []
    for root in roots:
        if any(is_within(root, other) for other in kept):
            continue
        # 后来的目录包住了先前的：先前的成了多余的
        kept = [other for other in kept if not is_within(other, root)]
        kept.append(root)
    order: dict[str, int] = {}
    for index, root in enumerate(roots):
        order.setdefault(root, index)
    return sorted(kept, key=lambda root: order[root])
