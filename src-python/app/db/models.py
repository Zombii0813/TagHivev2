from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, Text, UniqueConstraint, text
from sqlalchemy.orm import relationship

from .session import Base


class File(Base):
    """文件模型 - 存储文件元数据"""

    __tablename__ = "files"

    id = Column(Integer, primary_key=True)
    path = Column(Text, unique=True, nullable=False)
    parent_dir = Column(Text, nullable=True)  # 文件所在目录（POSIX 形式），用于 O(1) 直接子文件查询
    name = Column(Text, nullable=False)
    ext = Column(Text, nullable=True)
    size = Column(Integer, nullable=False, default=0)
    type = Column(Text, nullable=False)
    hash = Column(Text, nullable=True)
    modified_at = Column(Float, nullable=True)
    duration = Column(Float, nullable=True)  # 视频/音频时长（秒）
    # 视频专属元数据：扫描时不提取（逐文件解封装代价高），首次查看详情时惰性探测并回写缓存
    width = Column(Integer, nullable=True)  # 视频宽度（像素）
    height = Column(Integer, nullable=True)  # 视频高度（像素）
    bitrate = Column(Integer, nullable=True)  # 整体比特率（bps）
    # 媒体信息探测状态：0/NULL 未探测，1 已探测（含探测失败，避免每次打开都重试）
    media_probed = Column(Integer, nullable=True, default=0)
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow)

    tags = relationship("Tag", secondary="file_tags", back_populates="files")

    # 数据库索引优化 - 提升常用查询字段的检索性能
    __table_args__ = (
        Index("idx_files_type", "type"),  # 按文件类型筛选
        Index("idx_files_name", "name"),  # 按文件名搜索
        Index("idx_files_path", "path"),  # 按路径查找
        Index("idx_files_parent_dir", "parent_dir"),  # 按所在目录查直接子文件
        Index("idx_files_modified_at", "modified_at"),  # 按修改时间排序
        Index("idx_files_size", "size"),  # 按文件大小排序
        Index("idx_files_duration", "duration"),  # 按时长排序
        Index("idx_files_updated_at", "updated_at"),  # 按更新时间排序
    )


class Tag(Base):
    """标签模型 - 存储标签信息

    标签按工作目录隔离，同一父标签下名称唯一：唯一范围是
    (workspace, parent_id, name)，不同父标签下可以同名（例如「导演 › 周星驰」
    与「演员 › 周星驰」）。唯一性由应用层校验，不建唯一索引。
    workspace 字段存储创建该标签时的工作目录路径，null 表示全局标签；
    子标签与父标签同属一个作用域。
    parent_id 字段支持标签层级（父子嵌套），null 表示顶级标签。
    facet_kind 非空的顶级标签是媒体库的「浏览维度」，它的直接子标签是「取值」。
    媒体库不属于任何工作区，所以维度与取值都是全局标签；维度本身不能加给文件，
    维度下只有一层取值（取值下面不能再有子标签）。这两条由应用层校验。
    facet_multi 与 facet_kind 相互独立：facet_kind 管浏览外观（头像墙或封面拼图墙），
    facet_multi 管文件关联的规则（一个文件在该维度下能否同时带多个取值）。
    """

    __tablename__ = "tags"

    id = Column(Integer, primary_key=True)
    name = Column(Text, nullable=False)
    color = Column(Text, nullable=True)
    icon = Column(Text, nullable=True)   # emoji 图标
    description = Column(Text, nullable=True)
    workspace = Column(Text, nullable=True)  # 工作目录路径，null 表示全局标签
    parent_id = Column(Integer, ForeignKey("tags.id", ondelete="SET NULL"), nullable=True)  # 父标签ID
    # 浏览维度类型：person（人物，头像墙）/ category（分类，封面拼图墙）；空表示普通标签
    facet_kind = Column(Text, nullable=True)
    # 维度的取值能否交叉：True 时一个文件可同时带同一维度下的多个取值（如演员）；
    # False 时一个文件在该维度下只有一个取值，新加的取值替换原有的。只对维度有意义，普通标签保持 True
    facet_multi = Column(Boolean, nullable=False, default=True, server_default=text("1"))
    cover_path = Column(Text, nullable=True)  # 人物头像或分类封面的图片路径（POSIX 形式）
    created_at = Column(DateTime, default=datetime.utcnow)

    files = relationship("File", secondary="file_tags", back_populates="tags")
    children = relationship(
        "Tag",
        primaryjoin="Tag.id == foreign(Tag.parent_id)",
        back_populates="parent",
        lazy="select",
    )
    parent = relationship(
        "Tag",
        primaryjoin="Tag.parent_id == remote(Tag.id)",
        back_populates="children",
        lazy="select",
    )

    # 数据库索引优化 - 提升标签查询性能
    __table_args__ = (
        Index("idx_tags_name", "name"),  # 按标签名称搜索
        Index("idx_tags_workspace", "workspace"),  # 按工作目录筛选
        Index("idx_tags_name_workspace", "name", "workspace"),  # 联合查询
        Index("idx_tags_parent_id", "parent_id"),  # 按父标签查询子标签
        # 同级查重：按 (工作区, 父标签, 名称) 定位。普通索引，不是唯一索引
        Index("idx_tags_sibling_name", "workspace", "parent_id", "name"),
    )


class FileTag(Base):
    """文件-标签关联表 - 多对多关系"""

    __tablename__ = "file_tags"

    file_id = Column(Integer, ForeignKey("files.id", ondelete="CASCADE"), primary_key=True)
    tag_id = Column(Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)

    # 索引优化 - 加速标签关联查询
    __table_args__ = (
        Index("idx_file_tags_tag_id", "tag_id"),
        Index("idx_file_tags_file_id", "file_id"),
        # 复合索引 - 同时按文件和标签查询时性能最优
        Index("idx_file_tags_file_tag", "file_id", "tag_id"),
        # 覆盖索引 - 按标签取文件 ID 时不回表（媒体库分面计数、交叉筛选；schema v4）
        Index("idx_file_tags_tag_file", "tag_id", "file_id"),
    )


class FolderCover(Base):
    """目录封面模型 - 存储 explorer 浏览模式下用户自定义的目录封面

    目录本身不是实体（目录树由文件 path 派生），故封面以目录路径为主键单独存储。
    cover_path 指向作为封面的图片/视频路径（可为该目录内的文件，也可为任意本地图片）；
    缩略图按路径生成，复用现有缩略图服务。
    """

    __tablename__ = "folder_covers"

    folder_path = Column(Text, primary_key=True)  # 目录路径（POSIX 形式）
    cover_path = Column(Text, nullable=False)  # 封面图片/视频路径（POSIX 形式）
    workspace = Column(Text, nullable=True)  # 所属工作区根，便于按工作区批量清理
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        Index("idx_folder_covers_workspace", "workspace"),  # 按工作区筛选/清理
    )


class MediaLibrary(Base):
    """媒体库模型 - 标签的一种浏览视图

    一个媒体库 = 一组范围目录（可以分属不同的工作区）+ 一组有序的浏览维度
    + 卡片样式 + 收录的文件类型。媒体库不属于任何工作区，名称全局唯一。
    它不保存任何「文件属于哪个人物或分类」的数据，那些关联只在 file_tags 里。
    """

    __tablename__ = "media_libraries"

    id = Column(Integer, primary_key=True)
    name = Column(Text, nullable=False)
    card_style = Column(Text, nullable=False, default="poster")  # 封面比例：poster 2:3、frame 16:9、portrait 3:4、landscape 4:3、square 1:1
    media_types = Column(Text, nullable=False, default="video")  # 收录的文件类型，逗号分隔
    icon = Column(Text, nullable=True)
    position = Column(Integer, nullable=False, default=0)  # 侧栏中的排列顺序（全局）
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        Index("idx_media_libraries_position", "position"),  # 按侧栏顺序列出
    )


class MediaLibraryRoot(Base):
    """媒体库的范围目录 - 一个库可以有多个，可以分属不同的工作区

    范围是这些目录（含子目录）的并集；媒体库被删除时随外键级联删除。
    """

    __tablename__ = "media_library_roots"

    library_id = Column(Integer, ForeignKey("media_libraries.id", ondelete="CASCADE"), primary_key=True)
    path = Column(Text, primary_key=True)  # 目录路径（POSIX 形式）：工作区根或其下的目录
    position = Column(Integer, nullable=False, default=0)  # 在设置弹窗里的先后


class MediaLibraryFacet(Base):
    """媒体库使用的浏览维度 - 媒体库与维度标签的有序关联

    维度标签或媒体库被删除时，对应的行随外键级联删除。
    """

    __tablename__ = "media_library_facets"

    library_id = Column(Integer, ForeignKey("media_libraries.id", ondelete="CASCADE"), primary_key=True)
    tag_id = Column(Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)
    position = Column(Integer, nullable=False, default=0)  # 维度在维度条上的顺序

    __table_args__ = (
        Index("idx_media_library_facets_tag", "tag_id"),  # 按维度标签反查使用它的媒体库
    )


class MediaMeta(Base):
    """媒体信息模型 - 可选的片名、年份、封面与封面来源，一个文件最多一行

    四项都为空时不保留该行；文件被删除时随外键级联删除。
    cover_path 与 cover_mode 互斥，由 Repo.set_media_meta 保证。
    """

    __tablename__ = "media_meta"

    file_id = Column(Integer, ForeignKey("files.id", ondelete="CASCADE"), primary_key=True)
    title = Column(Text, nullable=True)
    year = Column(Integer, nullable=True)
    cover_path = Column(Text, nullable=True)  # 手动指定的封面图片路径（POSIX 形式）
    # 封面来源：None 为默认（手动 cover_path，否则同目录同名图片或目录封面图）；
    # 'thumbnail' 为固定使用文件自身缩略图（视频截图），此时不再自动查找图片，只允许视频
    cover_mode = Column(Text, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (
        Index("idx_media_meta_title", "title"),  # 按片名搜索与排序
        Index("idx_media_meta_year", "year"),  # 按年份排序
    )


class MediaStill(Base):
    """媒体截图模型 - 一个文件可挂多张截图，按 position 排序

    图片存于应用数据目录 stills/，按内容哈希命名；不同文件可以共用同一张图。
    文件被删除时随外键级联删除，图片本身由引用计数回收与启动清扫处理。
    """

    __tablename__ = "media_stills"

    id = Column(Integer, primary_key=True)
    file_id = Column(Integer, ForeignKey("files.id", ondelete="CASCADE"), nullable=False)
    path = Column(Text, nullable=False)  # 图片在数据目录 stills/ 里的路径（POSIX 形式）
    position = Column(Integer, nullable=False, default=0)  # 在截图行里的先后
    created_at = Column(DateTime, default=datetime.utcnow)

    __table_args__ = (
        UniqueConstraint("file_id", "path", name="uq_media_stills_file_path"),  # 同一文件同一张图只登记一次
        Index("idx_media_stills_file_position", "file_id", "position"),  # 按文件取截图并排序
        Index("idx_media_stills_path", "path"),  # 回收时按路径数引用
    )


class FileSearch(Base):
    """FTS5 全文搜索虚拟表 - 用于高性能文件名搜索
    
    使用 SQLite FTS5 扩展提供全文搜索能力，支持：
    - 前缀搜索: name:'report*'
    - 短语搜索: name:'"annual report"'
    - 布尔搜索: name:'report AND 2024'
    
    注意：FTS 表的同步由数据库触发器自动维护，不需要 ORM 干预。
    """

    __tablename__ = "files_fts"

    # FTS5 虚拟表通过 raw SQL 创建，这里仅用于 ORM 映射
    rowid = Column(Integer, primary_key=True)
    name = Column(Text, nullable=False)
