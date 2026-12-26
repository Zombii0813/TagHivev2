"""API 数据模型"""

from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


# ========== 文件相关 DTO ==========

class FileSummaryDTO(BaseModel):
    """文件摘要 DTO"""
    id: int
    name: str
    path: str
    type: str
    size: int
    modified_at: Optional[float] = None
    # 媒体元数据随列表一同下发：已探测过的文件详情栏可直接渲染，无需额外请求
    duration: Optional[float] = None
    width: Optional[int] = None
    height: Optional[int] = None
    bitrate: Optional[int] = None
    tag_ids: List[int] = Field(default_factory=list)
    # 媒体信息：只有查询带 with_media_meta 或接口本身就是改媒体信息时才填
    title: Optional[str] = None       # 片名
    year: Optional[int] = None        # 年份
    cover_path: Optional[str] = None  # 封面图片路径：手动指定的，或同目录里按约定找到的
    cover_custom: bool = False        # cover_path 是否为手动指定（可「恢复默认封面」）
    cover_mode: Optional[str] = None  # 封面来源：'thumbnail' 表示固定用文件自身缩略图（此时 cover_path 为空）

    class Config:
        from_attributes = True


class FileDTO(BaseModel):
    """文件详情 DTO"""
    id: int
    path: str
    name: str
    ext: Optional[str] = None
    size: int
    type: str
    hash: Optional[str] = None
    modified_at: Optional[float] = None
    created_at: datetime
    updated_at: datetime
    tags: List[TagDTO] = Field(default_factory=list)

    class Config:
        from_attributes = True


class MediaInfoDTO(BaseModel):
    """媒体元数据 DTO - 视频/音频的时长、分辨率与比特率

    各字段均可为空：非媒体文件、文件损坏或编码不受支持时探测不到对应值。
    """
    file_id: int
    duration: Optional[float] = None   # 时长（秒）
    width: Optional[int] = None        # 视频宽度（像素）
    height: Optional[int] = None       # 视频高度（像素）
    bitrate: Optional[int] = None      # 整体比特率（bps）


class SearchResultDTO(BaseModel):
    """搜索结果 DTO"""
    files: List[FileSummaryDTO]
    total: int
    has_more: bool


class FileResolveRequestDTO(BaseModel):
    """按路径解析文件 DTO"""
    paths: List[str]


class FileResolveResultDTO(BaseModel):
    """按路径解析文件结果 DTO"""
    files: List[FileSummaryDTO]
    missing_paths: List[str] = Field(default_factory=list)


class FileImportRequestDTO(BaseModel):
    """导入外部文件到指定目录 DTO"""
    paths: List[str]
    target_dir: str


class FileImportResultDTO(BaseModel):
    """导入外部文件结果 DTO"""
    files: List[FileSummaryDTO]
    target_dir: str


class SearchQueryDTO(BaseModel):
    """搜索查询 DTO

    tag_groups、missing_facets、include_title、with_media_meta 由媒体库使用：
    tag_groups 的组与组之间是「且」、一组内部是「或」；missing_facets 只返回
    至少缺一个维度的文件；include_title 让 text 同时匹配片名；
    with_media_meta 让结果带上片名、年份与封面。
    """
    text: Optional[str] = None
    root: Optional[str] = None
    roots: Optional[List[str]] = None
    types: Optional[List[str]] = None
    tags: Optional[List[int]] = None
    match_all_tags: bool = False
    sort_by: Optional[str] = None
    sort_desc: bool = False
    use_fts: bool = True
    limit: Optional[int] = None
    offset: int = 0
    tag_groups: Optional[List[List[int]]] = None
    missing_facets: Optional[List[int]] = None
    include_title: bool = False
    with_media_meta: bool = False


class FileTagsUpdateDTO(BaseModel):
    """文件标签更新 DTO"""
    tag_ids: List[int]
    mode: str = "replace"  # replace, add, remove


# ========== 文件夹相关 DTO ==========

class FolderNodeDTO(BaseModel):
    """文件夹节点 DTO - 用于树形结构

    Attributes:
        name: 目录名。
        path: 目录的 POSIX 路径。
        file_count: 含各级子目录的文件数（文件系统）。
        direct_file_count: 只算当前层级的文件数，不含子目录及其下文件（文件系统）。
        children: 子目录节点。
        is_expanded: 是否默认展开。
    """
    name: str
    path: str
    file_count: int = 0
    direct_file_count: int = 0
    children: List['FolderNodeDTO'] = Field(default_factory=list)
    is_expanded: bool = False

    class Config:
        from_attributes = True


class FolderTreeDTO(BaseModel):
    """文件夹树 DTO"""
    root_path: str
    folders: List[FolderNodeDTO]
    total_folders: int
    root_file_count: int = 0  # 根目录下的直接文件数


class ChildDirCoverDTO(BaseModel):
    """目录卡片拼图用的封面文件。

    前端按 id 取缩略图、按 path 对应 thumbnail_ready 事件（事件里只有文件路径），
    缩略图生成好之后自动换上，不必进出目录刷新；size 与 modified_at 是缩略图的内容版本。

    Attributes:
        id: 文件 id。
        path: 文件路径（POSIX 形式，与 thumbnail_ready 事件里的 file_path 一致）。
        size: 文件大小（字节）。
        modified_at: 文件修改时间（时间戳）。
    """
    id: int
    path: str
    size: int = 0
    modified_at: Optional[float] = None


class ChildDirDTO(BaseModel):
    """子目录 DTO - 用于 explorer 浏览模式的目录卡片

    cover_files 为该目录内（含深层）前若干个可生成缩略图的文件（图片、视频），
    供前端拼 2x2 封面；无媒体文件时为空列表。cover_file_ids 是同一批文件的 id，为兼容保留。
    cover_path 为用户自定义封面路径（优先于拼图）；未自定义时为 None。
    """
    name: str
    path: str
    file_count: int = 0  # 直接子文件数
    cover_file_ids: List[int] = Field(default_factory=list)
    cover_files: List[ChildDirCoverDTO] = Field(default_factory=list)
    cover_path: Optional[str] = None  # 自定义封面路径（POSIX），优先于拼图


class FolderInfoDTO(BaseModel):
    """目录详情 DTO - 资源管理器模式下详情栏显示目录时用。

    Attributes:
        path: 目录路径（POSIX 形式）。
        dir_count: 直接子目录数（按文件系统统计，含空目录）。
        file_count: 直接子文件数（已入库的）。
        deep_file_count: 含子目录的文件数（已入库的）。
        deep_size: 含子目录的文件总大小（字节，已入库的）。
        modified_at: 目录本身的修改时间（时间戳）；读不到时为 None。
    """
    path: str
    dir_count: int = 0
    file_count: int = 0
    deep_file_count: int = 0
    deep_size: int = 0
    modified_at: Optional[float] = None


class FolderContentsDTO(BaseModel):
    """文件夹内容 DTO"""
    path: str
    files: List[FileSummaryDTO]
    total: int
    has_more: bool
    dirs: List[ChildDirDTO] = Field(default_factory=list)  # explorer 模式的子目录（include_dirs=true 时返回）


class FolderCoverRequestDTO(BaseModel):
    """设置目录封面请求 DTO"""
    folder_path: str  # 目标目录路径（POSIX 形式）
    cover_path: str   # 作为封面的图片/视频路径（POSIX 形式）
    workspace: Optional[str] = None  # 所属工作区根，便于按工作区清理


class FolderCoverClearRequestDTO(BaseModel):
    """清除目录封面请求 DTO"""
    folder_path: str  # 目标目录路径（POSIX 形式）


class FolderCreateRequestDTO(BaseModel):
    """创建文件夹请求 DTO"""
    root_path: str
    parent_path: str
    name: str


class FolderCreateResultDTO(BaseModel):
    """创建文件夹结果 DTO"""
    name: str
    path: str


class UploadFoldersRequestDTO(BaseModel):
    """拖入复制前按原结构建目录的请求 DTO"""
    root_path: str
    target_dir: str
    # 相对 target_dir 的目录路径，用 / 分隔，例如 ["相册", "相册/2024"]
    folders: List[str] = Field(default_factory=list)


class UploadFoldersResultDTO(BaseModel):
    """拖入复制建目录的结果 DTO"""
    # 顶层目录名 → 实际建出的目录名（重名时带序号）
    roots: Dict[str, str] = Field(default_factory=dict)


class ImportPlanRequestDTO(BaseModel):
    """外部粘贴/拖入前列出待处理项目的请求 DTO"""
    # 磁盘上的绝对路径（文件或目录）
    sources: List[str] = Field(default_factory=list)
    # 前端已知的全部工作区根目录：与后端正在监听的目录合并，监听暂缺时仍能认出工作区
    workspaces: List[str] = Field(default_factory=list)


class ImportPlanItemDTO(BaseModel):
    """外部粘贴的一个顶层项目"""
    source: str                        # 绝对路径（POSIX）
    name: str
    kind: Literal["file", "folder"]
    file_id: Optional[int] = None      # 已入库文件才有
    workspace: Optional[str] = None    # 所在的已登记工作区根目录；不在任何工作区时为空


class ImportPlanFileDTO(BaseModel):
    """外部粘贴展开后的一个文件"""
    source: str        # 绝对路径（POSIX）
    dir: str           # 所在目录相对粘贴位置的路径，用 / 分隔；顶层文件为空串
    name: str
    size: int
    modified_ms: int   # 修改时间（毫秒时间戳）


class ImportPlanDTO(BaseModel):
    """外部粘贴的展开结果 DTO"""
    items: List[ImportPlanItemDTO] = Field(default_factory=list)
    # 相对粘贴位置的目录路径：顶层目录名及其下各级子目录（含空目录）
    folders: List[str] = Field(default_factory=list)
    files: List[ImportPlanFileDTO] = Field(default_factory=list)
    unreadable: int = 0                # 遍历时读不了而跳过的项目数（含 top_unreadable）
    top_unreadable: int = 0            # 其中顶层源本身读不了、是链接、是整个磁盘等而跳过的个数
    missing: List[str] = Field(default_factory=list)  # 不存在的 sources


class ImportSourceRequestDTO(BaseModel):
    """把磁盘上一个项目复制或移动进目标目录的请求 DTO"""
    root_path: str    # 目标所在工作区根目录
    target_dir: str   # 目标目录
    source: str       # 源文件（复制）或顶层文件/目录（移动）的绝对路径
    # 前端已知的全部工作区根目录（移动时用来拦截含工作区的目录），与监听中的目录合并
    workspaces: List[str] = Field(default_factory=list)


class ImportMoveResultDTO(BaseModel):
    """外部粘贴移动一个顶层项目的结果 DTO"""
    moved_files: int = 0
    target_path: str           # 移动后的路径（POSIX）；跳过时为原路径
    skipped: bool = False


class FolderDeleteRequestDTO(BaseModel):
    """删除文件夹请求 DTO"""
    root_path: str   # 工作区根目录（用于路径安全校验）
    folder_path: str # 要删除的目录路径


class FileDeleteResultDTO(BaseModel):
    """删除单个文件的结果 DTO

    Attributes:
        success: 文件本身已移入回收站并清掉索引
        removed_cover_ids: 被连带删除、且原已入库的同名封面图文件 ID
        removed_covers: 被连带删除的同名封面图路径（POSIX，含未入库的）
        cover_failures: 移入回收站失败、仍留在原处的同名封面图路径（POSIX）
    """
    success: bool = True
    removed_cover_ids: List[int] = []
    removed_covers: List[str] = []
    cover_failures: List[str] = []


class FileRenameRequestDTO(BaseModel):
    """重命名文件请求 DTO"""
    new_name: str  # 仅文件名，不含路径
    with_cover: bool = False  # 媒体库视角下同步改名同目录的同名图片


class FileMoveRequestDTO(BaseModel):
    """移动文件请求 DTO

    Attributes:
        file_ids: 待移动文件 ID 列表
        target_dir: 目标目录绝对路径（可跨工作区）
        target_workspace: 目标目录所在的工作区根路径；当跨工作区移动时用于清理不再适用的标签关联，
            为空表示不做工作区清理（仅做物理移动）
    """
    file_ids: List[int]
    target_dir: str
    target_workspace: Optional[str] = None


class FileCopyRequestDTO(BaseModel):
    """复制文件请求 DTO

    Attributes:
        file_ids: 待复制文件 ID 列表
        target_dir: 目标目录绝对路径（可跨工作区）
        target_workspace: 目标目录所在的工作区根路径；当前实现下副本默认不携带原标签，
            该字段保留用于将来按工作区匹配复制标签
    """
    file_ids: List[int]
    target_dir: str
    target_workspace: Optional[str] = None


class FileBatchResultDTO(BaseModel):
    """批量文件操作结果 DTO"""
    files: List[FileSummaryDTO]
    target_dir: str


class FolderMoveRequestDTO(BaseModel):
    """移动文件夹请求 DTO

    Attributes:
        source_path: 待移动的源文件夹绝对路径
        target_dir: 目标父目录绝对路径（可跨工作区）；文件夹将作为其子目录移入
        target_workspace: 目标所在的工作区根路径；跨工作区移动时用于清理不再适用的标签关联，
            为空表示不做工作区标签清理
    """
    source_path: str
    target_dir: str
    target_workspace: Optional[str] = None


class FolderCopyRequestDTO(BaseModel):
    """复制文件夹请求 DTO

    Attributes:
        source_path: 待复制的源文件夹绝对路径
        target_dir: 目标父目录绝对路径（可跨工作区）；副本将作为其子目录写入
    """
    source_path: str
    target_dir: str


# ========== 标签相关 DTO ==========

class TagDTO(BaseModel):
    """标签 DTO"""
    id: int
    name: str
    color: Optional[str] = None
    icon: Optional[str] = None
    description: Optional[str] = None
    parent_id: Optional[int] = None
    created_at: datetime
    file_count: int = 0
    facet_kind: Optional[str] = None  # 浏览维度类型：person / category；普通标签为空
    facet_multi: bool = True  # 维度的取值能否交叉；普通标签恒为 True
    cover_path: Optional[str] = None  # 人物头像或分类封面的图片路径
    workspace: Optional[str] = None  # 所属工作区根（POSIX），全局标签为空；媒体库视角按它筛出文件所在工作区的标签

    class Config:
        from_attributes = True


class TagCreateDTO(BaseModel):
    """创建标签 DTO"""
    name: str
    color: Optional[str] = None
    icon: Optional[str] = None
    description: Optional[str] = None
    workspace: Optional[str] = None  # 工作目录路径，用于标签隔离
    parent_id: Optional[int] = None  # 父标签ID，null 表示顶级标签
    facet_kind: Optional[str] = None  # person / category；只有顶级标签可以设
    facet_multi: Optional[bool] = None  # 只能和 facet_kind 一起传；省略时为可交叉
    cover_path: Optional[str] = None  # 头像或封面图片路径，必须是存在的本地文件


class TagUpdateDTO(BaseModel):
    """更新标签 DTO"""
    name: Optional[str] = None
    color: Optional[str] = None
    icon: Optional[str] = None
    description: Optional[str] = None
    parent_id: Optional[int] = None  # 省略不更新，null 或 0 清除父标签
    facet_kind: Optional[str] = None  # 省略不更新，null 或空串取消浏览维度
    facet_multi: Optional[bool] = None  # 省略或传 null 都不改；只有维度可以设
    cover_path: Optional[str] = None  # 省略不更新，null 或空串移除头像或封面


class TagMergeRequestDTO(BaseModel):
    """合并标签请求 DTO：把路径里的标签并入 target_id，前者被删除"""
    target_id: int


class FacetIssueSampleDTO(BaseModel):
    """历史违规数据的一条示例"""
    name: str   # 维度名，或「维度 › 取值 › 子标签」
    count: int  # 它直接挂着的文件关联数


class FacetIssuesDTO(BaseModel):
    """不合浏览维度规则的历史数据检查结果 DTO"""
    facet_links: int   # 直接挂在维度上的文件关联数
    deep_tags: int     # 取值下面的子标签数（含更深的）
    deep_links: int    # 这些子标签上的文件关联数
    facet_link_samples: List[FacetIssueSampleDTO] = Field(default_factory=list)  # 挂着文件的维度，按关联数降序
    deep_tag_samples: List[FacetIssueSampleDTO] = Field(default_factory=list)    # 取值下面的子标签，按标签 ID 升序


class FacetTidyResultDTO(BaseModel):
    """整理历史违规数据的结果 DTO"""
    facet_links_removed: int  # 移除的、直接挂在维度上的文件关联数
    deep_tags_merged: int     # 并入所属取值的子标签数
    deep_links_moved: int     # 这些子标签上原有的文件关联数
    merged: List[List[int]] = Field(default_factory=list)  # [[被并入的标签 id, 取值 id], ...]，与删除接口的 merged 同形


# ========== 媒体库相关 DTO ==========

class MediaLibraryDTO(BaseModel):
    """媒体库 DTO：媒体库不属于任何工作区，范围可以是多个目录"""
    id: int
    name: str
    roots: List[str]                # 范围目录（POSIX 形式），可以分属不同的工作区；范围目录在应用里被删光时为空
    card_style: str                 # 封面比例：poster 2:3、frame 16:9、portrait 3:4、landscape 4:3、square 1:1
    media_types: List[str]          # 收录的文件类型：video / image / audio
    icon: Optional[str] = None
    position: int = 0
    facet_ids: List[int] = Field(default_factory=list)  # 维度标签 ID，按维度条上的顺序


class MediaLibraryCreateDTO(BaseModel):
    """新建媒体库 DTO

    不认识的字段直接报错：旧版本的调用方还会传 workspace、root_path，
    静默忽略会建出范围不对的库。
    """
    model_config = ConfigDict(extra="forbid")

    name: str
    roots: List[str]                # 至少一个；工作区根或工作区里的子目录
    card_style: str = "poster"
    media_types: List[str] = Field(default_factory=lambda: ["video"])
    icon: Optional[str] = None
    facet_ids: List[int] = Field(default_factory=list)


class MediaLibraryUpdateDTO(BaseModel):
    """修改媒体库 DTO：全部字段可选，只修改请求里出现的字段"""
    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = None
    roots: Optional[List[str]] = None  # 整体替换范围目录
    card_style: Optional[str] = None
    media_types: Optional[List[str]] = None
    icon: Optional[str] = None
    position: Optional[int] = None
    facet_ids: Optional[List[int]] = None


class LibraryDeleteResultDTO(BaseModel):
    """删除媒体库的结果 DTO：只有这个库在用的维度连同下面的标签随库一并删除，
    共用维度上只属于这个库的文件关联解除"""
    success: bool = True
    deleted_facet_ids: List[int] = Field(default_factory=list)  # 一并删除的维度 ID（只含独占维度），按它们在库里的维度顺序
    # 实际删除的全部标签 ID：独占维度在前，然后是它们的全部后代，最后是共用维度下被清空的取值子树
    deleted_tag_ids: List[int] = Field(default_factory=list)
    unlinked_files: int = 0                                     # 失去至少一条维度相关关联的文件数（同一文件只计一次）


class LibraryDeleteFacetDTO(BaseModel):
    """删除预览里随库删除的一个独占维度"""
    id: int
    name: str
    values: int     # 随之删除的后代标签数（取值及历史数据里取值下面的子标签）


class LibraryKeptFacetDTO(BaseModel):
    """删除预览里与别的媒体库共用、保留下来的一个维度"""
    id: int
    name: str


class LibraryDeletePreviewDTO(BaseModel):
    """删除媒体库前的预览 DTO：与实际删除用同一份计划，数字一致"""
    deleted_facets: List[LibraryDeleteFacetDTO] = Field(default_factory=list)  # 独占维度，按库里的维度顺序
    kept_facets: List[LibraryKeptFacetDTO] = Field(default_factory=list)       # 共用维度，按库里的维度顺序
    deleted_values: int = 0     # 将删除的非维度标签总数：独占维度的后代加上共用维度下被清空的取值子树
    unlinked_files: int = 0     # 将失去至少一条维度相关关联的文件数（同一文件只计一次）


class FacetValueDTO(BaseModel):
    """取值墙上的一个取值"""
    tag_id: int
    count: int                                              # 该取值下的条目数
    cover_file_ids: List[int] = Field(default_factory=list)  # 封面拼图用的文件 ID，最多 4 个
    # 同一批文件连同路径、大小与修改时间：前端按路径对应 thumbnail_ready，缩略图生成好之后自动换上
    cover_files: List[ChildDirCoverDTO] = Field(default_factory=list)


class FacetWallDTO(BaseModel):
    """取值墙 DTO：一个维度下有内容的全部取值"""
    library_id: int
    facet_id: int
    total: int                      # 媒体库的条目总数
    values: List[FacetValueDTO]


class LibrarySummaryRequestDTO(BaseModel):
    """媒体库计数请求 DTO"""
    tag_groups: Optional[List[List[int]]] = None  # 当前的交叉条件，语义同搜索的 tag_groups
    text: Optional[str] = None                     # 搜索词，同时匹配文件名与片名
    types: Optional[List[str]] = None              # 进一步限定文件类型；省略时用媒体库收录的全部类型


class LibrarySummaryDTO(BaseModel):
    """媒体库计数 DTO"""
    total: int                           # 满足当前条件的条目数
    unsorted: int                        # 未整理的条目数（不受当前条件影响）
    unsorted_facets: Dict[int, int]      # {维度 ID: 缺这个维度的条目数}，不受当前条件影响
    facets: Dict[int, Dict[int, int]]    # {维度 ID: {取值 ID: 当前条件下的条目数}}


class FacetCountScopeDTO(BaseModel):
    """分面计数的一组条件：这些维度的取值按这组条件统计"""
    facet_ids: List[int]                                        # 要统计的维度 ID
    tag_groups: List[List[int]] = Field(default_factory=list)   # 语义同搜索的 tag_groups：组间「且」、组内「或」


class LibraryFacetCountsRequestDTO(BaseModel):
    """媒体库分面计数请求 DTO：不同维度按各自的条件统计"""
    scopes: List[FacetCountScopeDTO] = Field(default_factory=list)
    text: Optional[str] = None           # 搜索词，同时匹配文件名与片名（界面目前不传）
    types: Optional[List[str]] = None    # 进一步限定文件类型（界面目前不传）


class LibraryFacetCountsDTO(BaseModel):
    """媒体库分面计数 DTO"""
    facets: Dict[int, Dict[int, int]]    # {维度 ID: {取值 ID: 条目数}}，只含条目数大于 0 的取值


class AssignValuesRequestDTO(BaseModel):
    """按名称添加取值请求 DTO"""
    file_ids: List[int]
    facet_id: int
    names: List[str]


class AssignValuesResultDTO(BaseModel):
    """按名称添加取值结果 DTO"""
    tags: List[TagDTO]  # 本次用到的取值标签（复用的与新建的）
    files: int          # 实际处理的文件数
    removed_tag_ids: List[int] = Field(default_factory=list)  # 不可交叉维度里被替换掉的标签
    replaced_files: int = 0  # 原有取值被替换掉的文件数


class FacetMultiValueFilesDTO(BaseModel):
    """维度下带着多个取值的文件统计 DTO"""
    files: int  # 在该维度下有两个及以上取值的文件数


class MediaMetaUpdateDTO(BaseModel):
    """修改媒体信息 DTO：省略的字段不改，显式传 null 表示清空

    cover_mode 只能是 'thumbnail'（固定用视频自身截图作封面）或 null；
    与非空的 cover_path 互斥。
    """
    title: Optional[str] = None
    year: Optional[int] = None
    cover_path: Optional[str] = None
    cover_mode: Optional[Literal["thumbnail"]] = None


class CoverUploadDTO(BaseModel):
    """封面上传结果：图片在应用数据目录 covers/ 里的路径（POSIX 形式）"""
    path: str


class MediaStillDTO(BaseModel):
    """媒体截图 DTO：图片在应用数据目录 stills/ 里的路径（POSIX 形式）"""
    id: int
    file_id: int
    path: str
    position: int
    created_at: Optional[datetime] = None


class MediaStillOrderDTO(BaseModel):
    """重排截图 DTO：该文件全部截图 ID 的新顺序"""
    ids: List[int]


class MediaStillSaveAsDTO(BaseModel):
    """截图另存为 DTO：目标文件的绝对路径（由保存对话框选定）"""
    target: str


class MediaStillSavedDTO(BaseModel):
    """截图另存为结果：实际写入的路径（POSIX 形式）"""
    path: str


# ========== 工作区相关 DTO ==========

class WorkspaceDTO(BaseModel):
    """工作区 DTO"""
    path: str


class ScanProgressDTO(BaseModel):
    """扫描进度 DTO"""
    status: str
    count: int
    message: Optional[str] = None


# 解决前向引用
FolderNodeDTO.model_rebuild()


# ========== 标签导入导出相关 DTO ==========


class TagExportRequestDTO(BaseModel):
    """标签导出请求 DTO"""
    workspace: str
    target: str                          # 标签包的保存路径，已存在时覆盖
    tag_ids: Optional[List[int]] = None  # 为空表示导出 workspace 下所有标签
    include_thumbnails: bool = False     # 是否将本地 small 缩略图（仅图片/视频）以 base64 内联
    tag_order: List[int] = Field(default_factory=list)  # 标签面板里手工排好的顺序，只存在前端


class TagExportResultDTO(BaseModel):
    """标签导出结果 DTO"""
    path: str               # 标签包的保存路径
    images: int             # 随包带上的封面与照片数
    images_failed: int      # 源图已不在或读不出来、没能带上的图片数


class ImportPreviewRequestDTO(BaseModel):
    """导入预览请求 DTO"""
    workspace: str
    path: str  # 标签包的本机路径


class ExportedTagDTO(BaseModel):
    """导入预览中的标签条目 DTO"""
    export_id: str
    name: str
    color: Optional[str] = None
    icon: Optional[str] = None
    description: Optional[str] = None
    parent_export_id: Optional[str] = None
    facet_kind: Optional[str] = None     # 浏览维度类型（person / category），普通标签为空；v3 包起才有
    facet_multi: bool = True             # 维度的取值能否交叉；v4 包起才有，缺省为可交叉
    conflict: bool = False               # 当前 workspace 下是否同级同名冲突
    existing_tag_id: Optional[int] = None
    merged_into_value: bool = False      # 维度下第二层及更深的标签：导入时并入所属取值，不单独建


class FileMatchEntryDTO(BaseModel):
    """文件匹配预览条目 DTO"""
    rel_path: str
    name: str
    size: int
    mtime: Optional[float] = None
    tag_export_ids: List[str] = Field(default_factory=list)
    candidate_file_ids: List[int] = Field(default_factory=list)
    thumbnail: Optional[str] = None  # base64 编码的 small 缩略图，导出包未携带时为 None


class ImportPreviewDTO(BaseModel):
    """导入预览结果 DTO"""
    token: str
    schema_version: int
    exported_at: str
    source_workspace: str
    target_workspace: str
    tags: List[ExportedTagDTO]
    unique: List[FileMatchEntryDTO]
    multiple: List[FileMatchEntryDTO]
    unmatched: List[FileMatchEntryDTO]


class ImportRelocateRequestDTO(BaseModel):
    """重定位请求 DTO

    mode='manual' 时 rel_path 与 file_id 必填，将该未匹配条目锁定到指定本地文件。
    mode='skip_all' 时清空未匹配列表。
    """
    token: str
    mode: str  # 'manual' | 'skip_all'
    rel_path: Optional[str] = None
    file_id: Optional[int] = None


class ImportTagDecisionDTO(BaseModel):
    """单个标签的最终冲突裁决"""
    export_id: str
    strategy: str        # 'skip' | 'merge' | 'rename'
    new_name: Optional[str] = None  # strategy='rename' 时使用


class ImportFileDecisionDTO(BaseModel):
    """单个文件条目的最终裁决：勾选要关联的本地 file_id 列表（空 = 跳过）"""
    rel_path: str
    file_ids: List[int] = Field(default_factory=list)


class ImportCommitRequestDTO(BaseModel):
    """导入提交请求 DTO"""
    token: str
    tag_decisions: List[ImportTagDecisionDTO] = Field(default_factory=list)
    file_decisions: List[ImportFileDecisionDTO] = Field(default_factory=list)


class ImportSummaryDTO(BaseModel):
    """导入提交结果 DTO"""
    tags_created: int
    tags_reused: int
    files_linked: int
    files_skipped: int
    libraries_created: int = 0    # 新建的媒体库数（目标工作区已有同名库的不重复创建）
    meta_written: int = 0         # 补写了片名、年份或封面来源的文件数（只填本地为空的字段）
    facet_links_dropped: int = 0  # 因指向维度本身而没有写入的文件关联数（本地文件 × 维度，同一对只计一次）
    single_value_skipped: int = 0  # 不可交叉维度里没有写入的关联数（本地已有别的取值，或同一条记录里第二个取值）
    covers_written: int = 0       # 写入的封面数，标签、媒体与目录的合计（本地已有封面的不覆盖）
    stills_written: int = 0       # 写入的照片数
    images_failed: int = 0        # 需要写入但包里没有、或内容不能识别的图片数
