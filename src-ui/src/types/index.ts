// 文件类型
export interface FileItem {
  id: number
  path: string
  name: string
  ext?: string
  size: number
  type: string
  hash?: string
  modified_at?: number
  created_at: string
  updated_at: string
  tag_ids: number[]
}

export interface FileDetail extends FileItem {
  tags: Tag[]
}

// 浏览维度的类型：person 的取值是人（墙上显示头像），category 的取值是分类（墙上显示封面拼图）
export type FacetKind = 'person' | 'category'

// 标签类型
export interface Tag {
  id: number
  name: string
  color?: string
  icon?: string
  description?: string
  parent_id?: number | null
  created_at: string
  file_count: number
  // 浏览维度类型：只有顶级标签可以设；普通标签为空
  facet_kind?: FacetKind | null
  // 维度的取值能否交叉；false 时一个文件在该维度下只有一个取值（新加的替换原有的）；
  // 普通标签和旧数据为 true 或缺省
  facet_multi?: boolean
  // 人物头像或分类封面的图片路径
  cover_path?: string | null
  // 所属工作区根（POSIX），全局标签（含维度与取值）为空；媒体库视角按它筛出文件所在工作区的标签
  workspace?: string | null
}

export interface CreateTagRequest {
  name: string
  color?: string
  icon?: string
  description?: string
  workspace?: string  // 工作目录路径，用于标签隔离
  parent_id?: number | null  // 父标签ID
  facet_kind?: FacetKind | null  // 只有顶级标签可以设
  facet_multi?: boolean  // 只有维度可以设（与 facet_kind 一起传），省略表示可交叉
  cover_path?: string | null
}

export interface UpdateTagRequest {
  name?: string
  color?: string
  icon?: string
  description?: string
  parent_id?: number | null  // null 不更新；0 清除父标签；正整数设置父标签
  facet_kind?: FacetKind | null  // 省略不更新；null 取消浏览维度
  facet_multi?: boolean  // 只有维度可以设，省略表示不改
  cover_path?: string | null  // 省略不更新；null 去掉头像或封面
}

// 搜索类型
export interface SearchQuery {
  text?: string
  root?: string
  roots?: string[]
  types?: string[]
  tags?: number[]
  match_all_tags?: boolean
  sort_by?: string
  sort_desc?: boolean
  use_fts?: boolean
  limit?: number
  offset?: number
  // 以下四项由媒体库使用
  tag_groups?: number[][]     // 组与组之间是「且」，一组内部是「或」
  missing_facets?: number[]   // 只返回至少缺一个维度的文件
  include_title?: boolean     // text 同时匹配片名
  with_media_meta?: boolean   // 结果带上片名、年份与封面
}

export interface SearchResult {
  files: FileSummary[]
  total: number
  has_more: boolean
}

export interface ResolveFilesResult {
  files: FileSummary[]
  missing_paths: string[]
}

export interface FileSummary {
  id: number
  name: string
  path: string
  type: string
  size: number
  modified_at?: number
  // 媒体元数据随列表下发；未探测过的文件为 null，由详情栏惰性补齐
  duration?: number | null
  width?: number | null
  height?: number | null
  bitrate?: number | null
  tag_ids: number[]
  // 媒体信息：只有媒体库的查询（with_media_meta）与修改媒体信息的接口才会填
  title?: string | null
  year?: number | null
  cover_path?: string | null   // 手动指定的封面，或同目录里按约定找到的封面图
  cover_custom?: boolean       // cover_path 是否为手动指定（可以「恢复默认封面」）
  cover_mode?: CoverMode | null  // 'thumbnail'：固定用视频自身截图作封面（此时 cover_path 为空）
}

// ===== 媒体库 =====

// 卡片样式（封面宽:高）：poster 2:3 海报、frame 16:9 画面、portrait 3:4、landscape 4:3、square 1:1
export type CardStyle = 'poster' | 'frame' | 'portrait' | 'landscape' | 'square'

// 媒体库不属于任何工作区：范围是一个或多个目录（工作区根或其下的目录，可以分属不同的工作区）
export interface MediaLibrary {
  id: number
  name: string
  roots: string[]         // 范围目录（POSIX 写法），按设置里的顺序
  card_style: CardStyle
  media_types: string[]   // 收录的文件类型：video / image / audio
  icon?: string | null
  position: number
  facet_ids: number[]     // 维度标签 id，按维度条上的顺序
}

export interface MediaLibraryCreate {
  name: string
  roots: string[]         // 至少一个
  card_style?: CardStyle
  media_types?: string[]
  icon?: string | null
  facet_ids?: number[]
}

// 只修改出现的字段；roots、facet_ids 整体替换，icon 传 null 表示清除
export interface MediaLibraryUpdate {
  name?: string
  roots?: string[]
  card_style?: CardStyle
  media_types?: string[]
  icon?: string | null
  position?: number
  facet_ids?: number[]
}

// 删除媒体库的结果。只有这个库在用的维度连同它们下面的全部标签会一并删除；
// 与其他库共用的维度保留，只移除这个库范围里（且不在其他在用库范围里）的文件关联，
// 因此被清空的共用取值也会删除
export interface LibraryDeleteResult {
  success: boolean
  deleted_facet_ids: number[]   // 一并删除的维度（只含独占维度），按它们在库里的维度顺序
  deleted_tag_ids: number[]     // 实际删掉的全部标签：维度在前，后面是它们的后代，再后面是被清空的共用取值
  unlinked_files?: number       // 失去至少一条维度相关关联的文件数（同一文件只计一次）
}

// 删除预览里将被删除的维度
export interface LibraryDeletePreviewFacet {
  id: number
  name: string
  values: number   // 它下面的标签数（全部后代）
}

// 删除媒体库前的预览，与实际删除按同一份计划算
export interface LibraryDeletePreview {
  deleted_facets: LibraryDeletePreviewFacet[]       // 只有这个库在用、会一并删除的维度
  kept_facets: { id: number; name: string }[]      // 与其他库共用、会保留的维度
  deleted_values: number                            // 将删除的非维度标签总数
  unlinked_files: number                            // 将失去关联的文件数
}

// 取值墙上的一个取值
export interface FacetValue {
  tag_id: number
  count: number              // 该取值下的条目数
  cover_file_ids: number[]   // 封面拼图用的文件 id，最多 4 个；人物维度为空
  // 同一批文件连同路径、大小与修改时间：按路径对应 thumbnail_ready，缩略图生成好之后自动换上
  cover_files?: ThumbnailSource[]
}

export interface FacetWall {
  library_id: number
  facet_id: number
  total: number              // 媒体库的条目总数
  values: FacetValue[]       // 只含有内容的取值，按条目数降序
}

export interface LibrarySummaryRequest {
  tag_groups?: number[][]
  text?: string
  types?: string[]
}

export interface LibrarySummary {
  total: number      // 满足当前条件的条目数
  unsorted: number   // 未整理的条目数，不受当前条件影响
  // { 维度 id: 缺这个维度的条目数 }，不受当前条件影响；测试桩与旧缓存里可能没有
  unsorted_facets?: Record<number, number>
  // { 维度 id: { 取值 id: 当前条件下的条目数 } }，只列出仍有内容的取值
  facets: Record<number, Record<number, number>>
}

/** 分面计数的一组条件：这些维度的取值按这组条件统计 */
export interface FacetCountScope {
  facet_ids: number[]       // 要统计的维度 id
  tag_groups: number[][]    // 语义同搜索的 tag_groups：组间「且」、组内「或」
}

/** 媒体库分面计数请求：不同维度按各自的条件统计（交叉筛选条的收窄用） */
export interface LibraryFacetCountsRequest {
  scopes: FacetCountScope[]
  text?: string       // 搜索词（界面目前不传）
  types?: string[]    // 进一步限定文件类型（界面目前不传）
}

export interface LibraryFacetCounts {
  // { 维度 id: { 取值 id: 条目数 } }，只列仍有内容的取值；没有某个维度的键表示这个维度没统计
  facets: Record<number, Record<number, number>>
}

export interface AssignValuesRequest {
  file_ids: number[]
  facet_id: number
  names: string[]
}

export interface AssignValuesResult {
  tags: Tag[]     // 本次用到的取值标签（复用的与新建的）
  files: number   // 实际处理的文件数
  removed_tag_ids?: number[]  // 不可交叉维度里被替换掉的标签
  replaced_files?: number     // 原有取值被替换掉的文件数
}

// 省略的字段不改，显式传 null 表示清空
export interface MediaMetaUpdate {
  title?: string | null
  year?: number | null
  // 给出 cover_path（含 null，即恢复默认）时服务端一并清掉 cover_mode
  cover_path?: string | null
  // 'thumbnail' 只允许视频，服务端会一并清掉手动封面；不能与非空 cover_path 同时给
  cover_mode?: CoverMode | null
}

/**
 * 封面来源模式：省略或 null 为默认（手动封面，否则同目录同名图片/目录封面图）；
 * 'thumbnail' 为固定使用视频自身的缩略图（视频截图）。
 */
export type CoverMode = 'thumbnail'

/** 媒体截图：一个文件可挂多张，图片存在应用数据目录 stills/ 里，按 position 排序 */
export interface MediaStill {
  id: number
  file_id: number
  path: string      // 图片在数据目录 stills/ 里的路径（POSIX 形式）
  position: number
  created_at?: string | null
}

/** 上传封面图的结果：图片存进应用数据目录 covers/ 后的路径 */
export interface CoverUploadResult {
  path: string
}

/**
 * 一个浏览标签页在媒体库里的位置。
 *
 * 合法的位置有四种（由 normalizeLibraryView 保证）：
 *   - 全部：facetId、valueId 都为空，可以带 conds
 *   - 取值墙：facetId 非空、valueId 为空，不带 conds；此时不查文件
 *   - 取值页：facetId、valueId 都非空，可以带 conds
 *   - 未整理清单：unsorted 为真，valueId 为空、不带 conds；facetId 非空时只列
 *     在这个维度下没有任何取值的条目，为空时列出至少缺一个维度的条目
 *
 * 注意：facetId 非空不一定是在取值墙或取值页，未整理清单也会带 facetId，
 * 判断前先排除 unsorted。
 */
export interface LibraryView {
  libraryId: number | null
  facetId: number | null
  valueId: number | null
  conds: number[]      // 附加条件的标签 id，彼此之间是「且」
  unsorted: boolean    // 是否在未整理清单（此时 facetId 表示只看缺这个维度的）
}

// 媒体元数据（视频/音频）：由后端惰性探测，字段可能为空
export interface MediaInfo {
  file_id: number
  duration?: number | null   // 时长（秒）
  width?: number | null      // 宽度（像素）
  height?: number | null     // 高度（像素）
  bitrate?: number | null    // 比特率（bps）
}

// 工作区类型
export interface Workspace {
  path: string
  name: string
}

export interface WorkspaceStats {
  total_files: number
  total_tags: number
  type_distribution: Record<string, number>
}

// 扫描进度
export interface ScanProgress {
  status: 'scanning' | 'completed' | 'error'
  count: number
  message?: string
}

// 文件标签更新
export interface FileTagsUpdate {
  tag_ids: number[]
  mode: 'replace' | 'add' | 'remove'
}

// WebSocket 事件
export interface FileChangedEvent {
  path: string
  file_id: number
  name: string
  type: string
  size: number
  tags: Array<{ id: number; name: string }>
  event: 'created' | 'modified'
}

export interface FileDeletedEvent {
  path: string
  file_id: number
}

export interface ScanProgressEvent {
  count: number
  total: number
  percentage: number
  path: string
  current_file?: string
}

export interface ScanCompletedEvent {
  task_id?: string
  remaining?: number
  cancelled?: boolean
  path: string
  total: number
}

// 缩略图就绪事件（异步生成完成时由后端推送）
export interface ThumbnailReadyEvent {
  file_path: string
  size: string
  success: boolean
}

// 缩略图
export interface ThumbnailRequest {
  file_id: number
  size?: number
}

export interface ThumbnailResponse {
  file_id: number
  url?: string
  exists: boolean
}

// 文件夹树类型
export interface FolderNode {
  name: string
  path: string
  file_count: number         // 含各级子目录的文件数
  direct_file_count?: number // 只算当前层级的文件数（旧版接口没有，显示时用 utils/folderCount 兜底）
  children: FolderNode[]
  is_expanded: boolean
}

export interface FolderTree {
  root_path: string
  folders: FolderNode[]
  total_folders: number
  root_file_count: number
}

// 缩略图来源：按 id 取图，按 path 对应 thumbnail_ready 事件（事件里只有文件路径），
// size 与 modified_at 是缩略图的内容版本。文件摘要本身就满足它
export type ThumbnailSource = Pick<FileSummary, 'id' | 'path' | 'size' | 'modified_at'>

// explorer 浏览模式的子目录：cover_files 用于拼 2x2 封面（缩略图生成后自动换上），
// cover_file_ids 是同一批文件的 id，为兼容保留
export interface ChildDir {
  name: string
  path: string
  file_count: number
  cover_file_ids: number[]
  cover_files: ThumbnailSource[]
  cover_path?: string | null  // 自定义封面路径，优先于拼图
}

// 资源管理器模式下详情栏显示目录时的统计（GET /api/folders/info）
export interface FolderInfo {
  path: string
  dir_count: number        // 直接子目录数（文件系统，含空目录）
  file_count: number       // 直接子文件数（已入库的）
  deep_file_count: number  // 含子目录的文件数（已入库的）
  deep_size: number        // 含子目录的文件总大小（字节）
  modified_at?: number | null
}

export interface FolderContents {
  path: string
  files: FileSummary[]
  total: number
  has_more: boolean
  dirs: ChildDir[]
}

export interface CreateFolderResult {
  name: string
  path: string
}

export interface FileBatchResult {
  files: FileSummary[]
  target_dir: string
}

// ── 从磁盘导入（剪贴板粘贴）：POST /api/files/import/* ──

// 粘贴的一个顶层项目（文件或目录）
export interface ImportPlanItem {
  source: string            // 绝对路径（/ 分隔）
  name: string
  kind: 'file' | 'folder'
  file_id: number | null    // 已入库的文件才有
  workspace: string | null  // 所在的已登记工作区根目录；不在任何工作区时为空
}

// 展开后的一个文件
export interface ImportPlanFile {
  source: string            // 绝对路径（/ 分隔）
  dir: string               // 所在目录相对粘贴位置的路径；顶层文件为空串
  name: string
  size: number
  modified_ms: number
}

// 粘贴内容的展开结果（只读，不改任何东西）
export interface ImportPlan {
  items: ImportPlanItem[]
  folders: string[]         // 顶层目录及其下全部各级子目录（含空目录）的相对路径
  files: ImportPlanFile[]
  unreadable: number        // 遍历时读不了而跳过的项目数（含 top_unreadable）
  top_unreadable: number    // 其中顶层来源本身读不了、是链接或被拒绝而跳过的个数（剪切时这些项目不会被移动）
  missing: string[]         // 不存在的来源路径
}

// 剪切粘贴移动一个顶层项目的结果
export interface ImportMoveResult {
  moved_files: number
  target_path: string       // 移动后的路径；跳过时为原路径
  skipped: boolean          // 已在目标目录，没有移动
}
