from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable


@dataclass(frozen=True)
class SearchQuery:
    """搜索查询对象 - 支持多种搜索条件组合

    Attributes:
        text: 文件名的字面子串，百分号和下划线不解释为通配符
        root: 限制搜索路径前缀
        roots: 多个路径前缀取并集；None 不限，空元组没有结果。全局视图与媒体库
            （范围是可以跨工作区的多个目录）用它；与 root 同时给出时两者都要满足
        types: 文件类型元组，如 ('image', 'video')
        tags: 标签 ID 元组，如 (1, 2, 3)
        match_all_tags: 是否要求匹配所有标签（默认 OR）
        sort_by: 排序字段 ('name', 'size', 'type', 'created_at', 'updated_at', 'modified_at')；
            媒体库另有 'title'（片名，没有片名时用文件名）与 'year'（年份，空的排最后）
        sort_desc: 是否降序
        use_fts: 是否使用 trigram 索引加速长词子串搜索（语义保持一致）
        tag_groups: 标签分组，组与组之间是「且」，一组内部是「或」。媒体库的交叉筛选
            把每个条件展开成「标签及其全部后代」作为一组（取值下面只有历史数据才有
            子标签）。出现空组时查询没有结果
        missing_facets: 维度标签 ID 元组。非空时只返回「至少缺一个维度」的文件：
            文件没有带该维度下的任何后代标签即算缺（只带维度根标签本身也算缺）
        include_title: text 非空时，除文件名外同时匹配媒体信息里的片名

    本类是不可变的（frozen）并且会被当作缓存键，新增字段一律使用元组。
    """
    text: str | None = None
    root: str | None = None
    roots: tuple[str, ...] | None = None
    types: tuple[str, ...] = ()
    tags: tuple[int, ...] = ()
    match_all_tags: bool = False
    sort_by: str | None = None
    sort_desc: bool = False
    use_fts: bool = True  # 默认启用 FTS5
    tag_groups: tuple[tuple[int, ...], ...] = ()
    missing_facets: tuple[int, ...] = ()
    include_title: bool = False


@dataclass(frozen=True)
class SearchResult:
    """搜索结果对象"""
    file_id: int
    path: str
    name: str
    type: str


def empty_results() -> Iterable[SearchResult]:
    """返回空结果迭代器"""
    return []
