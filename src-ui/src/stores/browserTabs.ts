// 浏览标签页的类型定义、工厂与持久化。
//
// 只放数据形状与序列化，不放 store —— 由 stores/files.ts 引入，
// 避免 files.ts 继续膨胀。

import type { ChildDir, FileSummary, LibraryView, SearchQuery } from '../types'

export type BrowseMode = 'folder' | 'all' | 'tree' | 'explorer' | 'library'

/**
 * 工作区的浏览模式。'library' 不是其中之一：媒体库与工作区无关，
 * 从侧栏的媒体库列表进入，主工具栏的浏览模式选择器里没有它。
 */
export type WorkspaceBrowseMode = Exclude<BrowseMode, 'library'>

export const WORKSPACE_BROWSE_MODES: WorkspaceBrowseMode[] = ['all', 'folder', 'tree', 'explorer']

/**
 * 把任意值收成工作区浏览模式。
 *
 * @param value 来源不可信的值（落盘内容等）
 * @param fallback value 不认识（包括 library）时用它；它也不认识时回退到全部文件
 * @returns 工作区浏览模式
 */
export function toWorkspaceBrowseMode(value: unknown, fallback?: unknown): WorkspaceBrowseMode {
  const known = (item: unknown): item is WorkspaceBrowseMode =>
    WORKSPACE_BROWSE_MODES.includes(item as WorkspaceBrowseMode)
  if (known(value)) return value
  return known(fallback) ? fallback : 'all'
}

/** 媒体库视图的初始位置：还没有选库，停在「全部」 */
export function defaultLibraryView(): LibraryView {
  return { libraryId: null, facetId: null, valueId: null, conds: [], unsorted: false }
}

/**
 * 把来源不可信的数据（落盘内容、调用方拼出来的补丁）整理成合法的媒体库视图。
 *
 * 逐字段校验类型，不合法的字段回退默认值；互相矛盾的组合也在这里消解。
 * 合法的位置只有四种：
 *   - 全部：没有维度与取值，可以带附加条件
 *   - 取值墙：有维度、没有取值，不带附加条件
 *   - 取值页：有维度也有取值，可以带附加条件
 *   - 未整理清单：没有取值、不带附加条件；可以带一个维度，只看缺这个维度的
 *
 * @param raw 任意值
 * @returns 合法的媒体库视图
 */
export function normalizeLibraryView(raw: unknown): LibraryView {
  const view = defaultLibraryView()
  if (!raw || typeof raw !== 'object') return view
  const source = raw as Record<string, unknown>
  const id = (value: unknown): number | null =>
    typeof value === 'number' && Number.isInteger(value) && value > 0 ? value : null

  view.libraryId = id(source.libraryId)
  view.unsorted = source.unsorted === true
  view.facetId = id(source.facetId)
  // 未整理清单只保留维度（只看缺这个维度的），取值与附加条件都不要
  if (view.unsorted) return view

  view.valueId = view.facetId === null ? null : id(source.valueId)
  if (view.facetId !== null && view.valueId === null) return view

  if (Array.isArray(source.conds)) {
    view.conds = [...new Set(source.conds.map(id).filter((value): value is number => value !== null))]
      .filter(value => value !== view.valueId)
  }
  return view
}

/**
 * 媒体库视图是否停在取值墙上。
 *
 * 取值墙只列取值、不列文件，这时不发文件查询。
 *
 * @param view 媒体库视图
 * @returns 选了维度、还没进入取值、不在未整理清单时为真
 */
export function isLibraryWall(view: LibraryView): boolean {
  return view.facetId !== null && view.valueId === null && !view.unsorted
}

/**
 * 标签在媒体库的当前位置里是否算「选中」，供标签面板与折叠侧栏高亮。
 *
 * @param view 媒体库视图
 * @param tagId 标签 id
 * @returns 是当前的取值、附加条件之一，或者正停在这个维度的墙上时为真
 */
export function isTagLitInLibrary(view: LibraryView, tagId: number): boolean {
  return view.valueId === tagId
    || view.conds.includes(tagId)
    || (view.valueId === null && !view.unsorted && view.facetId === tagId)
}

/**
 * 在媒体库里跳到取值页之前那一页的快照，供标签页上的「返回」恢复。
 *
 * 只在内存里，不落盘：重启后没有可返回的页面。
 */
export interface LibraryBackEntry {
  /** 跳转前的位置 */
  view: LibraryView
  searchText: string
  searchType: string
  scrollTop: number
  /** 跳转前已加载的条数：返回时至少取回这么多，滚动位置才落得回去 */
  loadedCount: number
  /** 跳转前选中的文件，按选中的先后 */
  selected: Map<number, FileSummary>
  /** 选中项里当时没列出来的（被筛选挡住，或在没加载的后几页）：返回后列表里没有它们也照样保留 */
  hiddenIds: Set<number>
  activeId: number | null
  /** 从固定的标签页跳过来时那个标签页的 id：返回时切回它；为空时在原地恢复 */
  fromTabId: string | null
}

/** 每个标签页最多记住多少次跳转 */
export const MAX_LIBRARY_BACK = 20

/**
 * 单个浏览标签页的完整状态。
 *
 * 字段分两类：
 *   - 「浏览位置」语义（目录、模式、列表、选中项、滚动位置）—— 按标签页隔离
 *   - 视图偏好（网格/列表、卡片大小、排序）不在此处，仍是 fileStore 的全局 ref
 */
export interface TabState {
  id: string
  /**
   * 该标签页所属工作区根路径；all 模式下用于确定搜索范围。
   * 停在媒体库里时它与媒体库无关，只是离开媒体库时要回到的工作区
   */
  workspace: string
  /** 是否处于跨工作区的全局视图（停在媒体库里时：离开后是否回到全局视图） */
  isGlobalView: boolean
  /** 浏览模式；'library' 表示停在媒体库视角 */
  browseMode: BrowseMode
  /** 进入媒体库之前的浏览模式，离开媒体库时恢复 */
  returnMode: WorkspaceBrowseMode
  currentFolderPath: string

  // ── 列表数据与分页 ──
  files: FileSummary[]
  childDirs: ChildDir[]
  totalCount: number
  hasMore: boolean
  isLoading: boolean
  /** 分页偏移，仅 store 内部使用，不对外导出 */
  folderContentsOffset: number

  // ── 选中态 ──
  selectedIds: Set<number>
  /** 同范围刷新或排序后移出加载页的选中项，不落盘。 */
  selectedRecords: Map<number, FileSummary>
  activeId: number | null
  /**
   * 资源管理器模式下选中的目录卡片路径：详情栏改显示这个目录（UI-09-07）。
   * 与文件选择互斥（选中目录时没有选中的文件，选中文件时清掉它），不计入批量操作，不落盘
   */
  activeDirPath: string | null
  multiSelectMode: boolean

  // ── 搜索/过滤 ──
  queryError: string
  queryKey: string
  appliedQuery: string
  searchQuery: SearchQuery
  /** 搜索框文本，由 SearchBar 受控读写 */
  searchText: string
  /** 搜索框的类型筛选值 */
  searchType: string
  /** 媒体库模式下的位置（哪个库、哪个维度、哪个取值、附加条件）；其余模式下保留但不生效 */
  library: LibraryView
  /** 媒体库里跳到取值页之前的各页，最后一项是上一页；不落盘 */
  libraryBack: LibraryBackEntry[]

  // ── 视图杂项 ──
  /** 全局视图下当前高亮的工作区 */
  activeMultiTreeWorkspace: string
  /** 虚拟滚动模式的滚动位置（像素） */
  scrollTop: number
  /** explorer 模式各层级的滚动位置（路径 → 像素） */
  explorerScrollByPath: Record<string, number>
  /**
   * 本标签页在各工作区最后浏览到的层级（工作区根 → 目录路径）。
   *
   * 必须按标签页存：切换浏览模式/工作区时要恢复的是「本标签页」上次的位置，
   * 用全局共享的记忆会取到别的标签页刚写进去的路径。
   */
  folderByWorkspace: Record<string, string>

  // ── 加载调度 ──
  /** 上次触底加载的时间戳，用于按标签页独立冷却 */
  lastLoadMoreAt: number
  /** 是否已实际加载过数据（跨会话恢复的标签页初始为 false） */
  loaded: boolean
  /** 数据是否已过期，待切换到该标签页时惰性重载 */
  dirty: boolean
  /** 是否固定：固定后选中别的工作区或媒体库不改写它，也不能关闭 */
  pinned: boolean
  /** 用户给标签页起的名字，换位置也不变；空串表示没起过，标题按所在位置算 */
  customTitle: string
}

/** 落盘的字段子集：不含列表数据与选中项，避免体积膨胀与失效 id */
export interface PersistedTab {
  id: string
  workspace: string
  isGlobalView: boolean
  browseMode: BrowseMode
  /** 进入媒体库之前的浏览模式；旧版本落盘的数据没有这个字段 */
  returnMode?: WorkspaceBrowseMode
  currentFolderPath: string
  searchText: string
  searchType: string
  tagIds?: number[]
  /** 媒体库位置；旧版本落盘的数据没有这个字段 */
  library?: LibraryView
  /** 是否固定；旧版本落盘的数据没有这个字段 */
  pinned?: boolean
  /** 用户起的名字；旧版本落盘的数据没有这个字段 */
  customTitle?: string
}

/** 标签页要去的地方：一个媒体库，或一个工作区/全局视图 */
export type TabPlace = { libraryId: number } | { workspace: string; isGlobalView: boolean }

/**
 * 标签页是否已经停在这个地方。
 *
 * 媒体库页只认同一个库；工作区页分全局视图与具体工作区，停在媒体库里的标签页
 * 不算在任何工作区（它的 workspace 只是离开后要回的地方）。
 *
 * @param tab 标签页状态
 * @param place 要去的地方
 * @returns 已经在那里时为真
 */
export function isTabAt(tab: TabState, place: TabPlace): boolean {
  if ('libraryId' in place) return tab.browseMode === 'library' && tab.library.libraryId === place.libraryId
  if (tab.browseMode === 'library') return false
  return place.isGlobalView ? tab.isGlobalView : !tab.isGlobalView && tab.workspace === place.workspace
}

export const TABS_KEY = 'taghive:browser-tabs'

/** 标签页数量上限：每页快照最多 500 个文件，过多会占用可观内存 */
export const MAX_TABS = 12

let _seq = 0

/** 生成标签页 id（会话内唯一即可，落盘后重启会重新计数但不影响正确性） */
function nextTabId(): string {
  _seq += 1
  return `tab-${Date.now().toString(36)}-${_seq}`
}

/**
 * 创建一个标签页状态。
 *
 * @param init 初始字段，workspace 必填；其余取默认值
 * @returns 新的标签页状态对象
 */
export function createTab(
  init: Partial<TabState> & { workspace: string }
): TabState {
  return {
    id: init.id ?? nextTabId(),
    workspace: init.workspace,
    isGlobalView: init.isGlobalView ?? false,
    browseMode: init.browseMode ?? 'all',
    returnMode: init.returnMode ?? toWorkspaceBrowseMode(init.browseMode),
    currentFolderPath: init.currentFolderPath ?? '',
    files: init.files ?? [],
    childDirs: init.childDirs ?? [],
    totalCount: init.totalCount ?? 0,
    hasMore: init.hasMore ?? false,
    isLoading: init.isLoading ?? false,
    folderContentsOffset: init.folderContentsOffset ?? 0,
    selectedIds: init.selectedIds ?? new Set<number>(),
    selectedRecords: init.selectedRecords ?? new Map<number, FileSummary>(),
    activeId: init.activeId ?? null,
    activeDirPath: init.activeDirPath ?? null,
    multiSelectMode: init.multiSelectMode ?? false,
    queryError: '',
    queryKey: '',
    appliedQuery: '',
    searchQuery: init.searchQuery ?? {},
    searchText: init.searchText ?? '',
    searchType: init.searchType ?? '',
    library: init.library ?? defaultLibraryView(),
    libraryBack: init.libraryBack ?? [],
    activeMultiTreeWorkspace: init.activeMultiTreeWorkspace ?? '',
    scrollTop: init.scrollTop ?? 0,
    explorerScrollByPath: init.explorerScrollByPath ?? {},
    folderByWorkspace: init.folderByWorkspace ?? {},
    lastLoadMoreAt: init.lastLoadMoreAt ?? 0,
    loaded: init.loaded ?? false,
    dirty: init.dirty ?? false,
    pinned: init.pinned ?? false,
    customTitle: init.customTitle ?? '',
  }
}

/**
 * 标签页的显示标题：用户起过名字就用那个，否则按所在位置算。
 *
 * @param tab 标签页状态
 * @param resolveLibraryTitle 媒体库模式下取标题的回调
 * @returns 标签页显示文案
 */
export function tabTitle(
  tab: TabState,
  resolveLibraryTitle?: (tab: TabState) => string
): string {
  return tab.customTitle || placeTitle(tab, resolveLibraryTitle)
}

/**
 * 按所在位置计算标签页的标题。
 *
 * 统一为「工作区名：当前目录名」，各浏览模式一致。位于工作区根目录时
 * 两段同名，只显示一次，避免出现「视频：视频」这样的重复。
 *
 * 媒体库视角下标题是「库名：取值名」这类位置文案，需要查媒体库与标签的名字，
 * 这里不依赖 store，由调用方通过 resolveLibraryTitle 提供；回调返回空串
 * （库还没加载出来、或标签页没选库）时显示「媒体库」——媒体库与工作区无关，
 * 不退回目录式标题。
 *
 * @param tab 标签页状态
 * @param resolveLibraryTitle 媒体库模式下取标题的回调
 * @returns 位置文案
 */
export function placeTitle(
  tab: TabState,
  resolveLibraryTitle?: (tab: TabState) => string
): string {
  if (tab.browseMode === 'library') {
    return resolveLibraryTitle?.(tab) || '媒体库'
  }
  if (tab.isGlobalView) return '全部工作区'

  const wsName = tab.workspace ? baseName(tab.workspace) : ''
  if (!wsName) return '新标签页'

  // all 模式没有目录层级概念，但格式要求一致，取工作区名作为层级名
  const path = tab.currentFolderPath || tab.workspace
  const dirName = baseName(path)

  if (!dirName || dirName === wsName) return wsName
  return `${wsName}：${dirName}`
}

/** 取路径末段（同时兼容 Windows 反斜杠与 POSIX 斜杠） */
export function baseName(path: string): string {
  const trimmed = path.replace(/[\\/]+$/, '')
  const idx = Math.max(trimmed.lastIndexOf('\\'), trimmed.lastIndexOf('/'))
  const name = idx === -1 ? trimmed : trimmed.slice(idx + 1)
  // 盘符根（如 D:）取不到末段，退回原串
  return name || trimmed
}

/** 提取标签页的可落盘子集 */
export function toPersisted(tab: TabState): PersistedTab {
  return {
    id: tab.id,
    workspace: tab.workspace,
    isGlobalView: tab.isGlobalView,
    browseMode: tab.browseMode,
    returnMode: tab.returnMode,
    currentFolderPath: tab.currentFolderPath,
    searchText: tab.searchText,
    searchType: tab.searchType,
    tagIds: tab.searchQuery.tags,
    library: { ...tab.library, conds: [...tab.library.conds] },
    pinned: tab.pinned,
    customTitle: tab.customTitle,
  }
}

/**
 * 从落盘数据还原标签页。
 *
 * 还原出的标签页 loaded=false，数据在首次激活时才加载，
 * 避免启动时 N 个标签页同时发起请求。
 */
export function fromPersisted(p: PersistedTab): TabState {
  return createTab({
    id: p.id,
    workspace: p.workspace,
    isGlobalView: p.isGlobalView,
    browseMode: p.browseMode,
    returnMode: toWorkspaceBrowseMode(p.returnMode, p.browseMode),
    currentFolderPath: p.currentFolderPath,
    searchText: p.searchText,
    searchType: p.searchType,
    searchQuery: { tags: p.tagIds },
    library: normalizeLibraryView(p.library),
    pinned: p.pinned === true,
    customTitle: p.customTitle,
    // 把落盘的层级回填进层级记忆：树窗/资源管理器模式恢复数据时走的是
    // getTabFolder(工作区)，记忆为空会退回工作区根，currentFolderPath
    // 虽然恢复了也会立刻被覆盖掉。folderByWorkspace 本身不落盘
    // （多工作区历史层级价值有限），只种下当前这一条。
    folderByWorkspace: p.workspace && p.currentFolderPath
      ? { [p.workspace]: p.currentFolderPath }
      : {},
    loaded: false,
  })
}

const VALID_MODES: BrowseMode[] = ['folder', 'all', 'tree', 'explorer', 'library']

/** 读取落盘的标签页列表；数据损坏或不存在时返回空列表 */
export function loadPersistedTabs(): {
  tabs: PersistedTab[]
  activeId: string | null
} {
  try {
    const raw = localStorage.getItem(TABS_KEY)
    if (!raw) return { tabs: [], activeId: null }
    const parsed = JSON.parse(raw) as {
      tabs?: unknown
      activeId?: unknown
    }
    if (!Array.isArray(parsed.tabs)) return { tabs: [], activeId: null }

    const tabs: PersistedTab[] = []
    for (const item of parsed.tabs) {
      if (!item || typeof item !== 'object') continue
      const t = item as Record<string, unknown>
      if (typeof t.id !== 'string' || typeof t.workspace !== 'string') continue
      const mode = VALID_MODES.includes(t.browseMode as BrowseMode)
        ? (t.browseMode as BrowseMode)
        : 'all'
      tabs.push({
        id: t.id,
        workspace: t.workspace,
        isGlobalView: t.isGlobalView === true,
        browseMode: mode,
        returnMode: toWorkspaceBrowseMode(t.returnMode, mode),
        currentFolderPath:
          typeof t.currentFolderPath === 'string' ? t.currentFolderPath : '',
        searchText: typeof t.searchText === 'string' ? t.searchText : '',
        searchType: typeof t.searchType === 'string' ? t.searchType : '',
        tagIds: Array.isArray(t.tagIds) ? t.tagIds.filter((id): id is number => typeof id === 'number' && Number.isInteger(id)) : [],
        library: normalizeLibraryView(t.library),
        pinned: t.pinned === true,
        customTitle: typeof t.customTitle === 'string' ? t.customTitle : '',
      })
      if (tabs.length >= MAX_TABS) break
    }

    const activeId =
      typeof parsed.activeId === 'string' &&
      tabs.some((t) => t.id === parsed.activeId)
        ? parsed.activeId
        : null

    return { tabs, activeId }
  } catch {
    return { tabs: [], activeId: null }
  }
}

/** 落盘标签页列表与当前激活项 */
export function persistTabs(tabs: TabState[], activeId: string): void {
  try {
    localStorage.setItem(
      TABS_KEY,
      JSON.stringify({
        tabs: tabs.map(toPersisted),
        activeId,
      })
    )
  } catch {
    // localStorage 满 / 隐私模式，忽略
  }
}
