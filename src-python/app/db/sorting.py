"""文件搜索和目录查询共用稳定排序。"""

from sqlalchemy import func

from .models import File, MediaMeta
from .session import NATURAL_COLLATION

SORT_COLUMNS = {"name": File.name, "size": File.size, "modified_at": File.modified_at,
                "duration": File.duration, "type": File.type, "updated_at": File.updated_at}

# 依赖媒体信息（media_meta）的排序键，只有媒体库的搜索会用到
MEDIA_SORTS = frozenset({"title", "year"})


def file_order(sort_by: str | None, descending: bool = False, *, with_media: bool = False) -> list:
    """生成白名单排序，未知时长置末并以 ID 稳定同值次序。

    Args:
        sort_by: 排序字段。
        descending: 是否降序。
        with_media: 查询是否已外连接 media_meta。为真时 title 按「片名，没有片名
            用文件名」自然排序，year 把没有年份的排在最后、同年按片名排；
            为假时（目录内容等不连接 media_meta 的查询）这两个键按名称排序。

    Returns:
        SQLAlchemy 排序表达式列表。
    """
    if with_media and sort_by in MEDIA_SORTS:
        title = func.coalesce(MediaMeta.title, File.name).collate(NATURAL_COLLATION)
        if sort_by == "title":
            return [title.desc() if descending else title.asc(), File.id.asc()]
        year = MediaMeta.year
        return [year.is_(None).asc(), year.desc() if descending else year.asc(), title.asc(), File.id.asc()]
    column = SORT_COLUMNS.get(sort_by, File.name)
    order = column.collate(NATURAL_COLLATION) if column is File.name or column is File.type else column
    result = [column.is_(None).asc()] if column is File.duration else []
    return [*result, order.desc() if descending else order.asc(), File.id.asc()]
