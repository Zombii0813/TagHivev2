import { ref, computed, watch, nextTick } from 'vue'
import { defineStore } from 'pinia'
import type { FileSummary, SearchQuery, ChildDir, MediaInfo, LibraryView, MediaLibrary } from '../types'
import { fileApi } from '../api/files'
import { folderApi } from '../api/folders'
import { useTagStore } from './tags'
import { useAppStore } from './app'
import { useLibraryStore } from './library'
import type { BrowseMode, LibraryBackEntry, TabPlace, TabState, WorkspaceBrowseMode } from './browserTabs'
import {
  createTab,
  WORKSPACE_BROWSE_MODES,
  defaultLibraryView,
  fromPersisted,
  isLibraryWall,
  isTabAt,
  loadPersistedTabs,
  normalizeLibraryView,
  persistTabs,
  toPersisted,
  toWorkspaceBrowseMode,
  MAX_LIBRARY_BACK,
  MAX_TABS,
} from './browserTabs'
import { isItemDragInProgress } from '../utils/dragItems'
import { isPathWithin, toPosixPath, workspaceOfPath } from '../utils/libraryDisplay'

// 视图偏好持久化（全局，不按工作区隔离）
const VIEW_PREF_KEY = 'taghive:view-prefs'
type ViewMode = 'grid' | 'list'

/** 定位到选中项（UI-07 的「定位」）时的选项 */
export interface LocateOptions {
  /** 定位后把键盘焦点移到目标卡片上（鼠标点按钮时）；键盘触发时不移，焦点留在按钮上可以连按 */
  focus?: boolean
}

// 是否为「按目录层级浏览」的模式（folder/tree/explorer）——这些模式共享
// currentFolderPath 层级记忆与 loadFolderContents 加载逻辑，区别于 all（全部文件）。
function isFolderScoped(mode: BrowseMode): boolean {
  return mode === 'folder' || mode === 'tree' || mode === 'explorer'
}

// 媒体库视角用的标签树：全部工作区的标签（tagStore.loadTags 不带工作区根），
// loadedRoot 记为空串。媒体库可以跨工作区，维度与取值是全局标签
const LIBRARY_TAG_ROOT: string | undefined = undefined
const LIBRARY_TAG_SCOPE = ''

// 两次触底加载之间的最小间隔（毫秒），见 tryLoadMore 注释
const LOAD_MORE_COOLDOWN = 400

// 卡片大小（网格卡片宽度，px）的范围、步长与默认值，滑块、预设档位、偏好恢复共用。
// 必须放在 VIEW_PREF_DEFAULTS 之前，避免 const 暂时性死区
export const GRID_SIZE_MIN = 80
export const GRID_SIZE_MAX = 320
export const GRID_SIZE_STEP = 8
export const GRID_SIZE_DEFAULT = 184
/** 卡片大小面板的预设档位；「中」即默认大小，取值都落在滑块步长上 */
export const GRID_SIZE_PRESETS = [
  { label: '小', value: 120 },
  { label: '中', value: GRID_SIZE_DEFAULT },
  { label: '大', value: 248 },
  { label: '特大', value: GRID_SIZE_MAX },
] as const
/** 把卡片大小夹到 [GRID_SIZE_MIN, GRID_SIZE_MAX] 内 */
const clampGridSize = (size: number) => Math.max(GRID_SIZE_MIN, Math.min(GRID_SIZE_MAX, size))

interface ViewPrefs {
  viewMode: ViewMode
  browseMode: WorkspaceBrowseMode
  gridItemSize: number
  sortBy: string
  sortDesc: boolean
}
const VIEW_PREF_DEFAULTS: ViewPrefs = {
  viewMode: 'grid',
  browseMode: 'all',
  gridItemSize: GRID_SIZE_DEFAULT,
  sortBy: 'name',
  sortDesc: false,
}
// 媒体库不是浏览模式：从侧栏的媒体库列表进出，不当作新标签页的默认模式
function loadViewPrefs(): ViewPrefs {
  try {
    const raw = localStorage.getItem(VIEW_PREF_KEY)
    if (!raw) return { ...VIEW_PREF_DEFAULTS }
    const parsed = JSON.parse(raw) as Partial<ViewPrefs>
    return {
      viewMode: parsed.viewMode === 'list' ? 'list' : 'grid',
      browseMode: WORKSPACE_BROWSE_MODES.includes(parsed.browseMode as WorkspaceBrowseMode)
        ? (parsed.browseMode as WorkspaceBrowseMode)
        : 'all',
      gridItemSize: typeof parsed.gridItemSize === 'number'
        ? clampGridSize(parsed.gridItemSize)
        : VIEW_PREF_DEFAULTS.gridItemSize,
      sortBy: typeof parsed.sortBy === 'string' ? parsed.sortBy : VIEW_PREF_DEFAULTS.sortBy,
      sortDesc: typeof parsed.sortDesc === 'boolean' ? parsed.sortDesc : VIEW_PREF_DEFAULTS.sortDesc,
    }
  } catch {
    return { ...VIEW_PREF_DEFAULTS }
  }
}

export const useFileStore = defineStore('files', () => {
  // 从 localStorage 恢复视图偏好
  const prefs = loadViewPrefs()

  // ══════════════════════════════════════════════════════════════
  // 标签页状态
  //
  // 「浏览位置」相关状态（目录、模式、列表、选中项、滚动位置）全部收进
  // TabState，由下方可写 computed 代理暴露为原来的扁平字段名，
  // 使既有的 155 处 fileStore.xxx 引用无需改动。
  //
  // 不变量（下方所有代理都依赖它，破坏即静默丢数据）：
  //   tabOrder.length >= 1，且其中每个 id 都能在 tabs 中取到，
  //   故 activeTab 永远返回真实对象，绝不返回临时兜底对象。
  // ══════════════════════════════════════════════════════════════
  const tabs = ref<Map<string, TabState>>(new Map())
  const tabOrder = ref<string[]>([])
  const activeTabId = ref<string>('')

  // 全局层级记忆的初始内容，由下方标签页恢复块填充。
  // 单独一个 Map 而非直接写 folderMemory：后者声明在文件更下方（紧邻其读写
  // 函数便于阅读），此处尚不可用。
  const _folderMemoryInit = new Map<string, string>()

  // 恢复上次会话的标签页；没有落盘数据时建一个空白标签页。
  //
  // 恢复出的标签页 loaded=false，数据不在此刻加载：store 初始化时 appStore
  // 尚未恢复工作区，且 N 个标签页同时请求会拖慢启动。活动标签页的数据由
  // BrowserView 的 currentWorkspace watcher 在工作区恢复后加载，其余标签页
  // 等切过去时由 ensureTabLoaded 惰性加载。
  //
  // 落盘的工作区是否还存在此刻也无从判断（appStore 尚未 initialize），
  // 由 App.vue 在 initialize 完成后调 pruneInvalidTabs 剔除。
  //
  // 无落盘数据时新建的标签页 workspace 留空，由 BrowserView 挂载时补齐，
  // 与改造前 currentFolderPath 初始为 '' 一致。
  {
    const persisted = loadPersistedTabs()
    for (const p of persisted.tabs) {
      const tab = fromPersisted(p)
      tabs.value.set(tab.id, tab)
      tabOrder.value.push(tab.id)
      // 顺带把层级种进全局记忆，供移动/复制对话框与侧栏工作区落点推断默认
      // 目标目录——否则重启后第一次拖到侧栏只会落到工作区根。按顺序写入，
      // 同工作区多标签页时靠右的覆盖靠左的。
      if (p.workspace && p.currentFolderPath) {
        _folderMemoryInit.set(p.workspace, p.currentFolderPath)
      }
    }
    if (tabOrder.value.length === 0) {
      const first = createTab({ workspace: '', browseMode: prefs.browseMode })
      tabs.value.set(first.id, first)
      tabOrder.value.push(first.id)
    }
    activeTabId.value = persisted.activeId ?? tabOrder.value[0]
  }

  /**
   * 当前激活的标签页。
   *
   * 取不到时回退到第一个标签页而非新建对象：代理 computed 若在兜底分支
   * 返回 new Set()/[]，每次求值都是新引用，框选的 .add() 会写进临时对象后
   * 立刻被丢弃，且没有任何报错。
   */
  const activeTab = computed<TabState>(() => {
    const t = tabs.value.get(activeTabId.value)
    if (t) return t
    return tabs.value.get(tabOrder.value[0])!
  })

  /**
   * 按 id 取标签页，缺省取当前激活的。
   *
   * 所有 async action 都在入口处调用一次并持有返回值：若在 await 之后
   * 才通过 activeTab 取，标签页 A 发起的请求在切到 B 后 resolve，
   * 就会把 A 的数据写进 B。
   *
   * @param tabId 目标标签页 id；不传或已关闭时取当前激活标签页
   * @returns 标签页状态对象
   */
  function getTab(tabId?: string): TabState {
    if (tabId) {
      const t = tabs.value.get(tabId)
      if (t) return t
    }
    return activeTab.value
  }

  const requestVersions = new Map<string, number>()
  function invalidateRequests(tabId: string) {
    requestVersions.set(tabId, (requestVersions.get(tabId) ?? 0) + 1)
    return requestVersions.get(tabId)!
  }
  function isCurrent(tab: TabState, version: number) {
    return tabs.value.has(tab.id) && requestVersions.get(tab.id) === version
  }
  /**
   * 媒体库视角下标签页当前所在的库。
   *
   * 媒体库不属于任何工作区，与标签页记着的工作区（离开媒体库时回到哪里）无关。
   *
   * @param tab 标签页状态
   * @returns 媒体库；不在媒体库视角、没选库或库清单还没到时为 undefined
   */
  function libraryOf(tab: TabState): MediaLibrary | undefined {
    if (tab.browseMode !== 'library' || tab.library.libraryId === null) return undefined
    return useLibraryStore().libraryById(tab.library.libraryId)
  }

  /**
   * 标签页要用哪一棵标签树：工作区视角用自己工作区的；全局视图与媒体库视角
   * 用全部工作区的（媒体库可以跨工作区，维度与取值是全局标签）。
   *
   * @param tab 标签页状态；不传为当前标签页
   * @returns 传给 tagStore.loadTags / ensureLoaded 的工作区根；全部工作区为 undefined
   */
  function tagRootOf(tab: TabState = activeTab.value): string | undefined {
    if (tab.browseMode === 'library' || tab.isGlobalView) return undefined
    return tab.workspace || undefined
  }

  /** 非媒体库查询实际下发的排序字段：年份只有媒体库里有，其他模式下退回按名称 */
  function plainSortBy(): string {
    return sortBy.value === 'year' ? 'name' : sortBy.value
  }

  /**
   * 组媒体库的文件查询：范围与类型由库决定，条件来自标签页在库里的位置。
   *
   * @param tab 标签页状态
   * @param library 标签页当前所在的库
   * @returns 搜索条件；不带 root、tags、match_all_tags
   */
  function composeLibraryQuery(tab: TabState, library: MediaLibrary): SearchQuery {
    const libraryStore = useLibraryStore()
    const view = tab.library
    const groups = libraryStore.tagGroupsOf(view)

    // 搜索栏选的类型与库收录的类型取交集。没有交集时不可能有结果，
    // 用一个空组表达（后端把空组当恒假），而不是放开库的类型限制
    let types = [...library.media_types]
    if (tab.searchType) {
      if (!types.includes(tab.searchType)) groups.push([])
      types = [tab.searchType]
    }

    let missing: number[] | undefined
    if (view.unsorted) {
      // 标签树到位后以仍然存在的维度为准：缓存里的库可能还带着刚被删掉的维度，
      // 拿一个不存在的维度去查「缺这个维度的文件」会把全部文件都算进来
      const all = useTagStore().loadedRoot === LIBRARY_TAG_SCOPE
        ? libraryStore.facetsOf(library).map(tag => tag.id)
        : [...library.facet_ids]
      // 按维度看时只查缺这个维度的；维度已不在库里时退回全部维度，
      // 否则拿一个已被删掉的维度去查「缺这个维度」会把整库都查出来
      missing = view.facetId !== null && all.includes(view.facetId) ? [view.facetId] : all
      // 没有维度就没有「缺维度」可言
      if (!missing.length) groups.push([])
    }

    return {
      // 范围是库的全部范围目录（取并集），可以跨工作区；与后端算取值墙、计数时的写法一致
      roots: [...library.roots],
      types,
      text: tab.searchText || undefined,
      tag_groups: groups,
      missing_facets: missing,
      include_title: true,
      with_media_meta: true,
      offset: 0,
      // 媒体库里「按名称」就是按片名，没有片名的按文件名
      sort_by: sortBy.value === 'name' ? 'title' : sortBy.value,
      sort_desc: sortDesc.value,
    }
  }

  function composeQuery(tab: TabState): SearchQuery {
    const library = libraryOf(tab)
    if (library) return composeLibraryQuery(tab, library)

    const app = useAppStore()
    // 媒体库模式写进 searchQuery 的字段不带到其他模式
    const carried: SearchQuery = { ...tab.searchQuery }
    delete carried.tag_groups
    delete carried.missing_facets
    delete carried.include_title
    delete carried.with_media_meta
    // 工作区视角不按媒体库的标签过滤（见 workspaceTagFilter）
    if (carried.tags?.length) carried.tags = workspaceTagFilter(tab)
    return {
      ...carried,
      root: isFolderScoped(tab.browseMode) && tab.currentFolderPath
        ? tab.currentFolderPath : (tab.isGlobalView ? undefined : tab.workspace || app.activeWorkspace || undefined),
      roots: tab.isGlobalView ? [...app.workspaces] : undefined,
      text: tab.searchText || undefined,
      types: tab.searchType ? [tab.searchType] : undefined,
      offset: 0,
      sort_by: plainSortBy(),
      sort_desc: sortDesc.value,
    }
  }
  /**
   * 媒体库视角下后台任务（时长覆盖率、补探测）作用的范围。
   *
   * 不能读 tab.searchQuery：只有真正在库里列过文件时它才是库的查询，冷启动、
   * 停在取值墙上、刚进媒体库时它可能是空的或上一个位置的条件。
   *
   * @param tab 标签页状态；不传为当前标签页
   * @returns 库的查询（取值墙上是库的全部范围）；不在媒体库、库不存在或还没就绪时为 null
   */
  function libraryScopeOf(tab: TabState = activeTab.value): SearchQuery | null {
    const library = libraryOf(tab)
    if (!library || !libraryReady(tab)) return null
    if (isLibraryWall(tab.library)) return { roots: [...library.roots], types: [...library.media_types] }
    return composeLibraryQuery(tab, library)
  }

  /**
   * 按标签页当前的位置与条件更新查询键，并决定文件选择要不要清掉。
   *
   * 换了地方（工作区、目录、媒体库、取值页，或没动筛选而切换浏览模式）清除选择；
   * 只是筛选条件变了（搜索词、类型、标签、附加条件、未整理）选择留着，不在结果里的
   * 算作未显示的选中项。刷新与排序不改查询键，也留着。
   *
   * @param tab 标签页状态
   * @param folder 是否按目录列出（只列当前层级）
   * @returns 查询键是否变了
   */
  function prepareQuery(tab: TabState, folder = false): boolean {
    const q = composeQuery(tab)
    const library = libraryOf(tab)
    const scope = JSON.stringify(library
      ? [library.id, tab.library.valueId, library.roots, library.media_types]
      : [q.root, q.roots])
    const filters = JSON.stringify([
      q.text, q.types, [...(q.tags ?? [])].sort(), !!q.match_all_tags,
      // 媒体库的条件只取每组的第一个（标签自己），不含展开出来的后代：
      // 标签树多了个子标签不算换了条件
      q.tag_groups?.map(group => group[0] ?? null),
      q.missing_facets,
    ])
    const key = JSON.stringify([folder, scope, filters])
    const changed = key !== tab.queryKey
    if (changed) {
      const [, lastScope, lastFilters] = JSON.parse(tab.queryKey || '[]')
      if (scope !== lastScope || filters === lastFilters) {
        tab.selectedIds.clear()
        tab.selectedRecords.clear()
        tab.activeId = null
      }
      // 换了目录或条件：上一层选中的目录卡片不在这里了
      tab.activeDirPath = null
      tab.scrollTop = 0
      tab.queryKey = key
      unsortedKept.delete(tab.id)
    }
    tab.queryError = ''
    return changed
  }

  // 标签页 id → 留在未整理清单里的文件 id。它们已经补全，服务端不再把它们算进清单，
  // 但还被选着（多半正在详情栏里接着加第二位演员），取消选中之前不让卡片从眼前消失
  const unsortedKept = new Map<string, Set<number>>()

  /**
   * 未整理清单按原条件刷新时，把「刚补全、还选着」的文件留在清单里。
   *
   * 只留刷新前就在清单里、现在已经不再缺清单所查维度的选中项（按维度看时是补上了
   * 这个维度，否则是不缺任何维度），尽量放回原来的位置；仍然缺却不在新结果里的
   * （被删了、被挤到了没加载的后几页）不算。
   *
   * @param tab 标签页状态；tab.files 还是刷新前的列表
   * @param fresh 服务端返回的新一页
   * @returns 刷新后的列表
   */
  function keepCompletedUnsorted(tab: TabState, fresh: FileSummary[]): FileSummary[] {
    unsortedKept.delete(tab.id)
    const library = libraryOf(tab)
    if (!library || !tab.library.unsorted || !tab.selectedIds.size) return fresh
    const libraryStore = useLibraryStore()
    const present = new Set(fresh.map(file => file.id))
    const merged = [...fresh]
    const kept = new Set<number>()
    tab.files.forEach((file, index) => {
      if (!tab.selectedIds.has(file.id) || present.has(file.id)) return
      // 仍然缺清单所查的维度：不是因为补全才离开清单的，不留
      if (libraryStore.isStillUnsorted(library, tab.library, file.tag_ids)) return
      merged.splice(Math.min(index, merged.length), 0, file)
      kept.add(file.id)
    })
    if (!kept.size) return fresh
    unsortedKept.set(tab.id, kept)
    return merged
  }

  /**
   * 留在未整理清单里的已补全文件不再被选中时，把它们从清单里拿掉。
   *
   * @param tab 标签页状态
   */
  function releaseUnsortedKept(tab: TabState) {
    const kept = unsortedKept.get(tab.id)
    if (!kept) return
    const gone = new Set([...kept].filter(id => !tab.selectedIds.has(id)))
    if (!gone.size) return
    gone.forEach(id => kept.delete(id))
    if (!kept.size) unsortedKept.delete(tab.id)
    const before = tab.files.length
    tab.files = tab.files.filter(file => !gone.has(file.id))
    tab.totalCount = Math.max(0, tab.totalCount - (before - tab.files.length))
  }

  // 选择一变就检查一次。选择不只由这里的动作改（框选在视图里直接增删 selectedIds），
  // 所以监听选择本身，而不是在每个动作里各挂一次
  watch(
    () => [activeTabId.value, activeTab.value.selectedIds, activeTab.value.selectedIds.size] as const,
    () => releaseUnsortedKept(activeTab.value),
  )

  // 目录与文件的选择互斥。框选（Ctrl 追加）在视图里直接往 selectedIds 里加，不经过这里的动作，
  // 所以同样监听选择本身：一有文件被选中就清掉目录选择
  watch(
    () => activeTab.value.selectedIds.size,
    count => { if (count) activeTab.value.activeDirPath = null },
  )
  // 离开资源管理器模式就清掉目录选择：从树窗等模式切回来时查询范围可能没变（prepareQuery 不清），
  // 不清掉的话旧目录会被重新选中，详情栏莫名弹出
  watch(
    () => activeTab.value.browseMode,
    mode => { if (mode !== 'explorer') activeTab.value.activeDirPath = null },
  )

  /**
   * 标签页实际生效的标签过滤条件。
   *
   * 媒体库与工作区分开浏览：工作区视角（含全局视图）看不到属于媒体库的标签（维度与取值）。
   * 以前在工作区里点过的维度取值可能还留在标签页持久化的条件里，查询与筛选摘要都忽略它们，
   * 免得成了看不见也去不掉的过滤；加载、重载与标签树到位时由 dropLibraryTagFilter 真正清掉。
   * 标签树还没到位时 libraryTagIds 为空，原样返回。
   * 媒体库视角的标签页原样返回：它不用这份条件（进媒体库时已清空），位置条件在 tab.library 上。
   *
   * @param tab 标签页状态
   * @returns 去掉媒体库标签后的标签 id；条件为空时原样返回
   */
  function workspaceTagFilter(tab: TabState): number[] | undefined {
    const tags = tab.searchQuery.tags
    if (!tags?.length || tab.browseMode === 'library') return tags
    return useTagStore().withoutLibraryTags(tags)
  }

  /**
   * 把工作区标签页条件里属于媒体库的标签真正清掉，而不只是在读取时忽略。
   *
   * 只在读取时忽略的话，按目录层级浏览时（loadFolderContents 不回写条件）它们会一直留在
   * 持久化的条件里，重取标签树时又被恢复成标签面板里看不见的选中，后续再拿它们去过滤。
   * 当前标签页的标签面板选择一并清掉：工作区视角里本就选不到媒体库的标签。
   * 媒体库视角的标签页原样不动；标签树还没到位时 libraryTagIds 为空，什么都不清。
   *
   * @param tab 标签页状态
   * @returns 标签页的过滤条件是否有变化（有变化时已加载的文件列表是按旧条件查的）
   */
  function dropLibraryTagFilter(tab: TabState): boolean {
    if (tab.browseMode === 'library') return false
    const tagStore = useTagStore()
    if (tab.id === activeTabId.value && tagStore.selectedTagIds.size) {
      const selected = tagStore.withoutLibraryTags([...tagStore.selectedTagIds])
      if (selected.length !== tagStore.selectedTagIds.size) tagStore.selectedTagIds = new Set(selected)
    }
    const tags = tab.searchQuery.tags
    if (!tags?.length) return false
    const kept = tagStore.withoutLibraryTags(tags)
    if (kept.length === tags.length) return false
    tab.searchQuery = { ...tab.searchQuery, tags: kept }
    return true
  }

  function hasFilters(tab: TabState) {
    return !!(tab.searchText || tab.searchType || workspaceTagFilter(tab)?.length)
  }

  /** 列表是否比所在范围窄：带着搜索、类型、标签，或媒体库的附加条件、未整理 */
  function isNarrowed(tab: TabState): boolean {
    if (tab.browseMode !== 'library') return hasFilters(tab)
    return !!(tab.searchText || tab.searchType || tab.library.conds.length || tab.library.unsorted)
  }

  /** 仅保留当前选择，刷新后仍能列出同范围内移出加载页的目标。 */
  function rememberSelection(tab: TabState) {
    const visible = new Map(tab.files.map(file => [file.id, file]))
    tab.selectedRecords = new Map([...tab.selectedIds].flatMap(id => {
      const file = visible.get(id) ?? tab.selectedRecords.get(id)
      return file ? [[id, file] as const] : []
    }))
  }

  // 标签页 id → 待核对的选中项：同一条件下刷新前列着、刷新后已加载的部分里没有。
  // 可能只是被挤到了还没加载的后几页，全部加载完仍没出现才算不见了
  const missingSelected = new Map<string, Set<number>>()

  /**
   * 列表全部加载完后，去掉已经不存在的选中项（文件被删、被移走，或不再符合原来的条件）。
   *
   * 只是被筛选挡住的选中项要留着，所以只认两种「不见了」：同一条件下刷新前还列着、现在没有了；
   * 或者列出的就是整个范围，里面却没有它。还有后几页没加载时先记下，加载完再核对。
   *
   * @param tab 标签页状态；tab.files 已是新列表
   * @param listed 同一条件下刷新前的列表，加载下一页时为空数组；条件变了时为 null
   * @param wholeScope 列表是否就是所在范围的全部文件（没有任何筛选，也不只是当前目录这一层）
   */
  function pruneSelection(tab: TabState, listed: FileSummary[] | null, wholeScope: boolean) {
    const missing = new Set(listed ? missingSelected.get(tab.id) : [])
    missingSelected.delete(tab.id)
    if (!tab.selectedIds.size) return
    listed?.forEach(file => { if (tab.selectedIds.has(file.id)) missing.add(file.id) })
    const loaded = new Set(tab.files.map(file => file.id))
    if (tab.hasMore) {
      const waiting = [...missing].filter(id => !loaded.has(id))
      if (waiting.length) missingSelected.set(tab.id, new Set(waiting))
      return
    }
    const gone = [...tab.selectedIds].filter(id => !loaded.has(id) && (wholeScope || missing.has(id)))
    if (!gone.length) return
    gone.forEach(id => {
      tab.selectedIds.delete(id)
      tab.selectedRecords.delete(id)
    })
    if (tab.activeId !== null && !tab.selectedIds.has(tab.activeId)) tab.activeId = _firstSelectedId(tab)
  }

  /** 标签页手里的全部文件记录：已加载的、选中的、各个可返回页面里选中的。改标签与媒体信息时一起改 */
  function recordsOf(tab: TabState): Set<FileSummary> {
    return new Set([
      ...tab.files,
      ...tab.selectedRecords.values(),
      ...tab.libraryBack.flatMap(entry => [...entry.selected.values()]),
    ])
  }

  function findSelectedRecord(tab: TabState, id: number) {
    return tab.files.find(file => file.id === id) ?? tab.selectedRecords.get(id)
  }

  /** 有序的标签页列表，供标签栏渲染 */
  const tabList = computed<TabState[]>(() =>
    tabOrder.value.map(id => tabs.value.get(id)!).filter(Boolean)
  )

  /**
   * 是否正在切换标签页。
   *
   * 组件里若干 watcher 监听 browseMode / currentFolderPath 等代理字段并据此
   * 重新加载数据——那是为「用户主动改变浏览模式」设计的。切换标签页同样会
   * 让这些代理值变化，但此时数据由 switchTab 自行按目标标签页恢复，
   * watcher 再插一脚就会用「上次记忆的层级」覆盖掉目标标签页自己的位置。
   * 这些 watcher 需在入口检查本标志并直接返回。
   */
  const isSwitchingTab = ref(false)

  /*
   * 标签树到位或变化后，把当前工作区标签页条件里属于媒体库的标签清掉。
   *
   * 冷启动时第一次查询可能早于标签树：那时 libraryTagIds 还是空集，持久化条件里的维度取值
   * 没被剔除，文件区按一个看不见的标签过滤了；标签树到位后筛选摘要不再列它，却没人重查，
   * 界面显示「无筛选」，列表仍是过滤过的。重取标签树会把它恢复成标签面板里看不见的选中，
   * 标签刚设为浏览维度时也一样。这里清掉条件与选择，条件真有变化且已经查过时按新条件重载。
   * 切换标签页时由 switchTab 自己处理；还没查过的标签页等第一次加载时自然用干净的条件。
   */
  watch(
    () => useTagStore().libraryTagIds,
    () => {
      const tab = activeTab.value
      if (isSwitchingTab.value || !dropLibraryTagFilter(tab)) return
      if (!tab.loaded && !tab.isLoading) return
      tab.dirty = true
      void ensureTabLoaded(tab.id)
    },
  )

  // ── 按标签页隔离的字段：可写 computed 代理 ──
  const files = computed<FileSummary[]>({
    get: () => activeTab.value.files,
    set: (v) => { activeTab.value.files = v },
  })
  const childDirs = computed<ChildDir[]>({
    get: () => activeTab.value.childDirs,
    set: (v) => { activeTab.value.childDirs = v },
  })
  const totalCount = computed<number>({
    get: () => activeTab.value.totalCount,
    set: (v) => { activeTab.value.totalCount = v },
  })
  const hasMore = computed<boolean>({
    get: () => activeTab.value.hasMore,
    set: (v) => { activeTab.value.hasMore = v },
  })
  const isLoading = computed<boolean>({
    get: () => activeTab.value.isLoading,
    set: (v) => { activeTab.value.isLoading = v },
  })
  const selectedIds = computed<Set<number>>({
    get: () => activeTab.value.selectedIds,
    set: (v) => { activeTab.value.selectedIds = v },
  })
  // 仅提交重命名期间暂停该文件的预览，不改变选择和标签页状态。
  const renamingFileId = ref<number | null>(null)
  const activeId = computed<number | null>({
    get: () => activeTab.value.activeId,
    set: (v) => { activeTab.value.activeId = v },
  })
  const searchQuery = computed<SearchQuery>({
    get: () => activeTab.value.searchQuery,
    set: (v) => { activeTab.value.searchQuery = v },
  })
  const currentFolderPath = computed<string>({
    get: () => activeTab.value.currentFolderPath,
    set: (v) => { activeTab.value.currentFolderPath = v },
  })
  const browseMode = computed<BrowseMode>({
    get: () => activeTab.value.browseMode,
    set: (v) => { activeTab.value.browseMode = v },
  })

  // ── 全局视图偏好（所有标签页共享）──
  const viewMode = ref<ViewMode>(prefs.viewMode)
  const gridItemSize = ref(prefs.gridItemSize)
  const sortBy = ref<string>(prefs.sortBy)
  const sortDesc = ref(prefs.sortDesc)

  // 任意视图偏好变化时持久化。browseMode 现在是代理 computed，
  // 切换标签页也会触发一次写入——落盘值即「最近使用的浏览模式」，
  // 正好作为新建标签页的默认模式。停在媒体库里时记的是进入媒体库之前的模式
  watch(
    [viewMode, browseMode, gridItemSize, sortBy, sortDesc],
    ([v, b, g, sb, sd]) => {
      try {
        const mode = b === 'library' ? activeTab.value.returnMode : b
        localStorage.setItem(
          VIEW_PREF_KEY,
          JSON.stringify({ viewMode: v, browseMode: mode, gridItemSize: g, sortBy: sb, sortDesc: sd })
        )
      } catch {
        // localStorage 满 / 隐私模式，忽略
      }
    }
  )

  /*
   * 标签页落盘。
   *
   * 只跟随「浏览位置」类字段变化写入（见 toPersisted 的字段子集）：列表数据与
   * 选中项不落盘，故不必监听 files/selectedIds —— 那些每次加载都变，
   * 监听它们等于每次滚动分页都写一次 localStorage。
   *
   * flush: 'post' 避免在同一次切换标签页的多字段变更中写多遍。
   */
  watch(
    // 侦听源取 toPersisted 的序列化结果：落盘字段单点定义在那里，
    // 此处无需再维护一份字段清单，日后增减字段不会两边走偏
    () => JSON.stringify({
      tabs: tabList.value.map(toPersisted),
      activeId: activeTabId.value,
    }),
    () => {
      persistTabs(tabList.value, activeTabId.value)
    },
    { flush: 'post' }
  )

  // 每个工作区最后浏览到的文件夹路径。
  // 用于切换工作区时恢复到上次浏览的层级，而非每次都回到根目录。
  // 初值取自恢复出的标签页层级，故跨会话也有效（见上方标签页恢复块）。
  const folderMemory = ref<Map<string, string>>(_folderMemoryInit)

  /**
   * 记住某工作区当前浏览的文件夹路径。
   *
   * 同时写两处：标签页自己的 folderByWorkspace（用于本标签页恢复层级）
   * 与全局 folderMemory（仅供移动/复制对话框推断默认目标目录）。
   *
   * @param workspace 工作区根路径
   * @param folderPath 当前浏览的目录路径
   * @param tabId 目标标签页；不传则为当前激活标签页
   */
  function rememberFolder(workspace: string, folderPath: string, tabId?: string) {
    if (!workspace || !folderPath) return
    folderMemory.value.set(workspace, folderPath)
    getTab(tabId).folderByWorkspace[workspace] = folderPath
  }

  /**
   * 取本标签页在某工作区上次浏览到的层级。
   *
   * 与 getRememberedFolder 的区别：后者是全局共享的，会取到其它标签页
   * 刚写入的路径——切换浏览模式时用它会让本标签页跳到别的标签页的位置。
   *
   * @param workspace 工作区根路径
   * @param tabId 目标标签页；不传则为当前激活标签页
   * @returns 记忆的目录路径，没有则 undefined
   */
  function getTabFolder(workspace: string, tabId?: string): string | undefined {
    return getTab(tabId).folderByWorkspace[workspace]
  }

  // 读取某工作区记忆的浏览路径
  function getRememberedFolder(workspace: string): string | undefined {
    return folderMemory.value.get(workspace)
  }

  // 清除某工作区的浏览记忆（工作区被移除时调用）
  function forgetWorkspaceFolder(workspace: string) {
    folderMemory.value.delete(workspace)
  }

  /**
   * 加载文件夹内容。
   *
   * @param folderPath 目标文件夹绝对路径
   * @param append 是否追加（分页加载更多）
   * @param tabId 目标标签页；不传则为当前激活标签页
   */
  async function loadFolderContents(folderPath: string, append: boolean = false, tabId?: string) {
    if (tabId && !tabs.value.has(tabId)) return
    const tab = getTab(tabId)

    // 媒体库不按目录层级浏览：刷新一律按库里的位置来，目录层级记忆原样留着
    if (tab.browseMode === 'library') return reloadLibraryView(tab.id)

    tab.currentFolderPath = folderPath
    // 按目录层级加载不回写条件：先把残留的媒体库标签清掉，免得它们一直留在持久化条件里
    if (!append) dropLibraryTagFilter(tab)
    if (hasFilters(tab)) return search(undefined, tab.id)

    const changed = !append && prepareQuery(tab, true)
    const keepCount = changed ? 500 : Math.max(500, tab.files.length)
    const keepScroll = tab.id === activeTabId.value ? scrollHooks?.capture() ?? tab.scrollTop : tab.scrollTop
    if (!append) {
      tab.folderContentsOffset = 0
      // 换了目录，旧的滚动位置对新列表无意义；不清零会在切走再切回时
      // 把上一个目录的偏移恢复到这个目录上
      if (changed) tab.scrollTop = 0
    }

    tab.currentFolderPath = folderPath
    const version = invalidateRequests(tab.id)
    tab.isLoading = true

    // 仅 explorer 模式请求子目录，且只在首页请求（分页加载更多文件时无需重复）
    const wantDirs = tab.browseMode === 'explorer' && !append

    try {
      const result = await folderApi.getContents(
        folderPath,
        tab.folderContentsOffset,
        append ? 500 : keepCount,
        plainSortBy(),
        sortDesc.value,
        wantDirs
      )

      if (!isCurrent(tab, version)) return
      let listed: FileSummary[] | null = append ? [] : null
      if (append) {
        tab.files.push(...result.files)
      } else {
        rememberSelection(tab)
        // 上一次查询的条件与这次相同才算刷新（只看 changed 不够：换条件后加载失败再重试时它为假）
        if (tab.appliedQuery === tab.queryKey) listed = tab.files
        tab.files = result.files
      }

      if (wantDirs) {
        tab.childDirs = result.dirs ?? []
        // 选中的目录被移走、删除或改名，已经不在新列表里：详情栏不再显示它
        if (tab.activeDirPath !== null && !tab.childDirs.some(dir => dir.path === tab.activeDirPath)) {
          tab.activeDirPath = null
        }
      }

      tab.totalCount = result.total
      tab.hasMore = result.has_more
      tab.loaded = true
      tab.dirty = false
      // 目录列表只有当前这一层，搜索时选中的可能在子目录里，不在列表里不代表不见了
      pruneSelection(tab, listed, false)
      tab.appliedQuery = tab.queryKey
      if (!changed && !append) {
        tab.scrollTop = keepScroll
        if (tab.id === activeTabId.value) { await nextTick(); scrollHooks?.restore(keepScroll) }
      }
    } catch (error) {
      if (!isCurrent(tab, version)) return
      tab.queryError = '目录加载失败，当前显示上次成功的结果'
      console.error('Failed to load folder contents:', error)
    } finally {
      if (isCurrent(tab, version)) tab.isLoading = false
    }
  }

  // 加载更多文件夹内容
  async function loadMoreFolderContents(tabId?: string) {
    const tab = getTab(tabId)
    if (!tab.hasMore || tab.isLoading || !tab.currentFolderPath) return

    tab.folderContentsOffset = tab.files.length
    await loadFolderContents(tab.currentFolderPath, true, tab.id)
  }

  /**
   * 触底加载下一页，按标签页独立冷却。
   *
   * 冷却窗口必须存在：RecycleScroller 的 scroll-end 在最后一个 item 进入渲染
   * 范围时就 emit，框选自动滚动贴底时几乎每帧触发，不节流会连续串行翻页几十次，
   * 把后端 COUNT + 全表重排与缩略图请求打满。
   *
   * 时间戳存在标签页上而非模块级变量：模块级变量被所有标签页共用，
   * 在 A 标签页刚翻过页后切到 B 立刻触底，B 会被 A 的冷却挡掉一次加载。
   *
   * @param tabId 目标标签页；不传则为当前激活标签页
   */
  async function tryLoadMore(tabId?: string) {
    const tab = getTab(tabId)
    if (!tab.hasMore || tab.isLoading) return

    const now = performance.now()
    if (now - tab.lastLoadMoreAt < LOAD_MORE_COOLDOWN) return
    tab.lastLoadMoreAt = now

    const inFolderContext =
      isFolderScoped(tab.browseMode) && !hasFilters(tab) && !!tab.currentFolderPath

    if (inFolderContext) {
      await loadMoreFolderContents(tab.id)
    } else {
      await loadMore(tab.id)
    }
  }

  /**
   * 把除指定标签页外的所有标签页标记为脏，待切换过去时惰性重载。
   *
   * 扫描完成、批量删除等会影响全局数据的事件后调用：非活动标签页此刻重载
   * 纯属浪费（用户看不到，且 N 个标签页并发请求会把后端打满），只在真正
   * 切过去时由 ensureTabLoaded 重载一次。
   *
   * @param exceptTabId 不标记的标签页 id；通常传当前激活标签页（它会立即重载）
   */
  function markTabsDirty(exceptTabId?: string) {
    for (const tab of tabs.value.values()) {
      if (tab.id === exceptTabId) continue
      tab.dirty = true
    }
  }

  /** 只刷新路径范围有交集的标签页；未激活标签页惰性刷新。 */
  async function refreshChangedPaths(paths?: string[]) {
    const normalize = (path: string) => path.replace(/\\/g, '/').replace(/\/$/, '').toLowerCase()
    const within = (path: string, root: string) => path === root || path.startsWith(root + '/')
    for (const tab of tabs.value.values()) {
      const library = tab.browseMode === 'library' ? useLibraryStore().libraryById(tab.library.libraryId) : undefined
      const roots = library
        ? library.roots
        : tab.isGlobalView || tab.browseMode === 'library' ? useAppStore().workspaces : [tab.workspace]
      if (paths?.length && !paths.some(path => roots.some(root => {
        const p = normalize(path), r = normalize(root)
        return !r || within(p, r) || within(r, p)
      }))) continue
      tab.dirty = true
    }
    if (activeTab.value.dirty) await ensureTabLoaded(activeTabId.value)
  }

  // 扫描状态
  const isScanning = ref(false)
  const scanProgress = ref(0)
  const scanCount = ref(0)
  const scanTotal = ref(0)
  const scanCurrentFile = ref('')

  // Getters
  const selectedFiles = computed(() => {
    const visible = new Map(files.value.map(file => [file.id, file]))
    return [...selectedIds.value].flatMap(id => {
      const file = visible.get(id) ?? activeTab.value.selectedRecords.get(id)
      return file ? [file] : []
    })
  })

  // 当前活动文件（最后点击的文件）；不存在时回退到首个选中项
  const activeFile = computed(() => {
    if (activeId.value !== null) {
      const f = findSelectedRecord(activeTab.value, activeId.value)
      if (f) return f
    }
    return selectedFiles.value[0]
  })

  const selectedCount = computed(() => selectedIds.value.size)
  const hiddenSelectedCount = computed(() => {
    const loaded = new Set(files.value.map(file => file.id))
    return [...selectedIds.value].filter(id => !loaded.has(id)).length
  })

  /** 选中且在已加载列表里的个数：只有这些在文件区里有位置，UI-07 的「定位」按钮据此启用 */
  const locatableSelectedCount = computed(() => selectedCount.value - hiddenSelectedCount.value)

  const hasSelection = computed(() => selectedIds.value.size > 0)

  /**
   * 资源管理器模式下选中的目录卡片（详情栏 UI-09-07 显示它）。
   *
   * 由 activeDirPath 与当前层级的目录卡片派生：只在资源管理器模式、且这个目录还在
   * 当前层级的目录卡片里时有效；切换浏览模式、搜索或过滤（目录卡片被清空）时自然失效。
   */
  const activeFolder = computed<ChildDir | null>(() => {
    const tab = activeTab.value
    if (tab.browseMode !== 'explorer' || !tab.activeDirPath) return null
    return tab.childDirs.find(dir => dir.path === tab.activeDirPath) ?? null
  })

  /** 详情栏有没有内容可显示：选中了文件，或选中了目录（目录不算 hasSelection，UI-07 批量操作只管文件）；抽屉形态下决定详情栏是否出现 */
  const hasDetailTarget = computed(() => hasSelection.value || activeFolder.value !== null)

  const isAllSelected = computed(() => {
    return files.value.length > 0 && files.value.every(f => selectedIds.value.has(f.id))
  })

  /** 取某标签页中首个仍被选中的文件 id（删除文件后回退活动项用） */
  function _firstSelectedId(tab: TabState): number | null {
    for (const f of tab.files) {
      if (tab.selectedIds.has(f.id)) return f.id
    }
    return null
  }

  // Actions
  /**
   * 按标签页当前的条件跨层级检索文件。
   *
   * @param query 并入标签页条件的字段
   * @param tabId 目标标签页；不传则为当前激活标签页
   * @param minCount 首批至少取回多少条（返回上一页时按原来的加载深度取）
   */
  async function search(query?: SearchQuery, tabId?: string, minCount = 0) {
    if (tabId && !tabs.value.has(tabId)) return
    const tab = getTab(tabId)

    if (query) {
      tab.searchQuery = { ...tab.searchQuery, ...query }
    }

    if (tab.browseMode === 'library') {
      // 媒体库里算数的是位置上的条件，标签面板的多选过滤不带进来
      if (tab.searchQuery.tags?.length) tab.searchQuery = { ...tab.searchQuery, tags: [] }
      // 库列表或标签树还没到位：先去取，取到后会回到这里
      if (!libraryReady(tab)) return reloadLibraryView(tab.id, minCount)
      reconcileLibraryView(tab)
      // 没有文件可列：还没有库，或者停在取值墙上
      if (!libraryOf(tab) || isLibraryWall(tab.library)) return clearLibraryFiles(tab)
    } else {
      // 工作区视角不按媒体库的标签过滤；composeQuery 也会剔除，这里连标签面板的选择一起清
      dropLibraryTagFilter(tab)
    }

    // search 语义为跨层级文件检索（含标签过滤），不属于目录层级浏览，
    // 故清空 explorer 的子目录卡片——与树窗/蜂巢过滤态只显示文件保持一致。
    // 取消过滤后经 reloadCurrentView → loadFolderContents 重新加载目录卡片。
    tab.childDirs = []
    const changed = prepareQuery(tab)
    const keepScroll = tab.id === activeTabId.value ? scrollHooks?.capture() ?? tab.scrollTop : tab.scrollTop
    const keepCount = Math.max(500, minCount, changed ? 0 : tab.files.length)

    const version = invalidateRequests(tab.id)
    tab.isLoading = true
    try {
      tab.searchQuery = composeQuery(tab)
      const result = await fileApi.search({ ...tab.searchQuery, limit: keepCount })
      if (!isCurrent(tab, version)) return

      rememberSelection(tab)
      // 上一次查询的条件与这次相同才算刷新（只看 changed 不够：换条件后加载失败再重试时它为假）
      const refreshed = tab.appliedQuery === tab.queryKey
      const listed = refreshed ? tab.files : null
      // 条件没变的刷新才谈得上「留在清单里」；换了条件时列着的是另一份清单
      tab.files = refreshed ? keepCompletedUnsorted(tab, result.files) : result.files
      tab.totalCount = result.total + (unsortedKept.get(tab.id)?.size ?? 0)
      tab.hasMore = result.has_more
      tab.loaded = true
      tab.dirty = false
      pruneSelection(tab, listed, !isNarrowed(tab))
      tab.appliedQuery = tab.queryKey
      if (!changed) {
        tab.scrollTop = keepScroll
        if (tab.id === activeTabId.value) { await nextTick(); scrollHooks?.restore(keepScroll) }
      }
    } catch (error) {
      if (!isCurrent(tab, version)) return
      tab.queryError = '搜索失败，当前显示上次成功的结果'
      console.error('Search failed:', error)
    } finally {
      if (isCurrent(tab, version)) tab.isLoading = false
    }
  }

  async function loadMore(tabId?: string) {
    if (tabId && !tabs.value.has(tabId)) return
    const tab = getTab(tabId)
    if (!tab.hasMore || tab.isLoading) return

    const version = invalidateRequests(tab.id)
    tab.isLoading = true
    try {
      // 留在未整理清单里的已补全文件不在服务端的结果里，不占偏移
      const kept = unsortedKept.get(tab.id)
      const offset = kept ? tab.files.filter(file => !kept.has(file.id)).length : tab.files.length
      // 排序字段以 composeQuery 给出的为准：媒体库里「按名称」下发的是片名，
      // 这里再用全局排序覆盖一遍，第二页就会换一种顺序
      const result = await fileApi.search({ ...composeQuery(tab), offset })

      if (!isCurrent(tab, version)) return
      tab.files.push(...result.files)
      tab.hasMore = result.has_more
      if (tab.appliedQuery === tab.queryKey) pruneSelection(tab, [], !isNarrowed(tab))
    } catch (error) {
      if (!isCurrent(tab, version)) return
      tab.queryError = '加载更多失败，请重试'
      console.error('Load more failed:', error)
    } finally {
      if (isCurrent(tab, version)) tab.isLoading = false
    }
  }

  function selectFile(id: number, multi: boolean = false, tabId?: string) {
    const tab = getTab(tabId)
    if (tab.queryError || tab.queryKey !== tab.appliedQuery) return
    // 目录与文件的选择互斥
    tab.activeDirPath = null
    if (multi) {
      if (tab.selectedIds.has(id)) {
        tab.selectedIds.delete(id)
        tab.selectedRecords.delete(id)
        // 取消选中活动文件时，活动文件回退到其余选中项的首个
        if (tab.activeId === id) {
          tab.activeId = _firstSelectedId(tab)
        }
      } else {
        tab.selectedIds.add(id)
        tab.activeId = id
      }
    } else {
      tab.selectedIds.clear()
      tab.selectedRecords.clear()
      tab.selectedIds.add(id)
      tab.activeId = id
    }
  }

  function selectRange(startId: number, endId: number, tabId?: string) {
    const tab = getTab(tabId)
    if (tab.queryError || tab.queryKey !== tab.appliedQuery) return
    tab.activeDirPath = null
    const startIndex = tab.files.findIndex(f => f.id === startId)
    const endIndex = tab.files.findIndex(f => f.id === endId)

    if (startIndex === -1 || endIndex === -1) return

    const [min, max] = startIndex < endIndex
      ? [startIndex, endIndex]
      : [endIndex, startIndex]

    for (let i = min; i <= max; i++) {
      tab.selectedIds.add(tab.files[i].id)
    }
    // 活动文件更新为范围终点
    tab.activeId = endId
  }

  function selectAll(tabId?: string) {
    const tab = getTab(tabId)
    if (tab.queryError || tab.queryKey !== tab.appliedQuery) return
    tab.activeDirPath = null
    tab.files.forEach(f => tab.selectedIds.add(f.id))
  }

  /** 清空选择：文件与目录一起清（Esc、点空白处） */
  function clearSelection(tabId?: string) {
    const tab = getTab(tabId)
    tab.selectedIds.clear()
    tab.selectedRecords.clear()
    tab.activeId = null
    tab.activeDirPath = null
  }

  /**
   * 选中资源管理器里的一张目录卡片，详情栏改显示这个目录（UI-09-07）。
   *
   * 与文件选择互斥：清掉选中的文件。查询还没生效或失败时不动，与选文件同一规则。
   *
   * @param path 目录路径（目录卡片的 path）
   * @param tabId 目标标签页；不传则为当前激活标签页
   */
  function selectFolder(path: string, tabId?: string) {
    const tab = getTab(tabId)
    if (tab.queryError || tab.queryKey !== tab.appliedQuery) return
    tab.selectedIds.clear()
    tab.selectedRecords.clear()
    tab.activeId = null
    tab.activeDirPath = path
  }

  /**
   * 目录封面改了之后，就地改写各标签页里同一目录卡片的 cover_path，不整页重载。
   *
   * @param folderPath 目录路径（POSIX，与目录卡片的 path 一致）
   * @param coverPath 新的封面路径；恢复默认时为 null
   */
  function patchChildDirCover(folderPath: string, coverPath: string | null) {
    for (const tab of tabs.value.values()) {
      const dir = tab.childDirs.find(item => item.path === folderPath)
      if (dir) dir.cover_path = coverPath
    }
  }

  /**
   * 只选中一个不在已加载列表里的文件，并让详情栏显示它。
   *
   * 「随便挑一部」挑中列表靠后、还没加载到的那一项时用：记录放进 selectedRecords，
   * 与「选中项滚出了已加载范围」走同一条路。
   *
   * @param file 文件摘要
   * @param tabId 目标标签页；不传则为当前激活标签页
   */
  function selectExternalFile(file: FileSummary, tabId?: string) {
    const tab = getTab(tabId)
    tab.activeDirPath = null
    tab.selectedIds = new Set([file.id])
    tab.selectedRecords = new Map([[file.id, file]])
    tab.activeId = file.id
  }

  function toggleViewMode() {
    viewMode.value = viewMode.value === 'grid' ? 'list' : 'grid'
  }

  function setViewMode(mode: ViewMode) {
    viewMode.value = mode
  }

  function setGridItemSize(size: number) {
    gridItemSize.value = clampGridSize(size)
  }

  function toggleBrowseMode(tabId?: string) {
    // 四态循环：全部文件 → 蜂巢导航 → 文件夹树窗 → 资源管理器 → 全部文件
    const tab = getTab(tabId)
    const order: BrowseMode[] = ['all', 'folder', 'tree', 'explorer']
    const i = order.indexOf(tab.browseMode)
    tab.browseMode = order[(i + 1) % order.length]
  }

  function setBrowseMode(mode: BrowseMode, tabId?: string) {
    getTab(tabId).browseMode = mode
  }

  // 按当前浏览上下文重新加载文件列表（排序变更后调用）。
  //
  // 排序必须在「当前视图」内生效，不能一律走全部文件搜索，否则蜂巢/树窗
  // 模式下处于子目录层级时改排序会跳回全部文件。三种上下文各自的重载方式：
  //   1. 标签过滤态：保留过滤条件重跑 search（loadFolderContents 不带 tag 过滤）
  //   2. 蜂巢/树窗且已进入某层级：在当前文件夹层级内按新排序重载
  //   3. 其余（全部文件模式）：按工作区根搜索全部文件
  // 计算标签过滤应使用的路径范围（后端按此前缀递归匹配）：
  //   - 全部文件模式：工作区根，显示该标签在整个工作区下的文件
  //   - 蜂巢/树窗模式：当前浏览层级（未进入子目录时退回工作区根），
  //     仅显示当前目录层级下（含子目录）该标签的文件
  // 使得标签过滤范围始终与当前浏览模式/层级保持同步。
  function resolveTagFilterRoot(tab: TabState): string | undefined {
    const appStore = useAppStore()
    if (isFolderScoped(tab.browseMode) && tab.currentFolderPath) {
      return tab.currentFolderPath
    }
    return tab.isGlobalView ? undefined : tab.workspace || appStore.currentWorkspace || undefined
  }

  // 按当前浏览上下文对选中标签执行过滤搜索。
  // folderContext 显式指定层级上下文（切换浏览模式时传入）：
  //   传入非空路径 → 同步 currentFolderPath 为该层级（供取消标签后恢复）；
  //   传入空串     → 全部文件模式，清空层级上下文；
  //   不传（undefined）→ 沿用当前 currentFolderPath。
  //
  // 工作区视角不按媒体库的标签（维度与取值）过滤：剔掉它们后什么都不剩，就等于取消标签过滤，
  // 按当前视图重载（蜂巢/树窗/资源管理器回到目录层级的内容），而不是拿空条件在当前层级下
  // 做一次递归搜索——那样会清掉目录卡片，触底分页也会按目录内容往搜索结果后面接。
  async function filterByTags(tagIds: number[], folderContext?: string, tabId?: string) {
    const tab = getTab(tabId)
    if (folderContext !== undefined) {
      tab.currentFolderPath = folderContext
    }
    const tags = tab.browseMode === 'library' ? tagIds : useTagStore().withoutLibraryTags(tagIds)
    if (tab.browseMode !== 'library' && !tags.length) {
      tab.searchQuery = { ...tab.searchQuery, tags: [], match_all_tags: false }
      await reloadCurrentView(tab.id)
      return
    }
    await search({
      ...tab.searchQuery,
      root: resolveTagFilterRoot(tab),
      tags,
      match_all_tags: false,
    }, tab.id)
  }

  async function reloadCurrentView(tabId?: string) {
    if (tabId && !tabs.value.has(tabId)) return
    const tab = getTab(tabId)
    // 工作区视角：先清掉条件里残留的媒体库标签，再按清理后的条件决定走目录还是搜索
    dropLibraryTagFilter(tab)
    if (tab.browseMode === 'library') {
      await reloadLibraryView(tab.id)
    } else if (!hasFilters(tab) && isFolderScoped(tab.browseMode) && tab.currentFolderPath) {
      await loadFolderContents(tab.currentFolderPath, false, tab.id)
    } else {
      await search(undefined, tab.id)
    }
  }

  // ══════════════════════════════════════════════════════════════
  // 媒体库模式
  //
  // 标签页在媒体库里的位置（哪个库、哪个维度、哪个取值、附加条件）存在
  // tab.library 上。文件区照旧走 search，只是条件改由 composeLibraryQuery
  // 按位置来组；停在取值墙上时不列文件，也就不发文件查询。
  // ══════════════════════════════════════════════════════════════

  /** 当前标签页所在的媒体库；不在媒体库模式或库列表还没到时为 undefined */
  const currentLibrary = computed<MediaLibrary | undefined>(() => libraryOf(activeTab.value))

  /**
   * 组媒体库查询要用的两样东西是否到位：媒体库清单与全部工作区的标签树。
   *
   * 附加条件要展开成「标签 + 它的全部后代」再去查文件，标签树没到位时组出来的条件是残缺的；
   * 库清单没到位时则连范围目录都不知道。
   *
   * @param _tab 标签页状态（媒体库与工作区无关，所有标签页的前提相同）
   * @returns 到位为真
   */
  function libraryReady(_tab: TabState): boolean {
    return useLibraryStore().isLoaded() && useTagStore().loadedRoot === LIBRARY_TAG_SCOPE
  }

  /**
   * 把标签页的媒体库位置收回到确实存在的地方。
   *
   * 库可能被删了、维度可能被取消了、取值可能被删除或合并了。
   * 调用前须保证库清单与标签树已到位（libraryReady）。
   *
   * @param tab 标签页状态
   */
  function reconcileLibraryView(tab: TabState) {
    const libraryStore = useLibraryStore()
    const libraries = libraryStore.allLibraries
    const current = tab.library

    const library = libraries.find(item => item.id === current.libraryId)
    if (!library) {
      // 这个库不在了：落到第一个库的「全部」，没有库就空着
      const next = { ...defaultLibraryView(), libraryId: libraries[0]?.id ?? null }
      if (!isSameLibraryView(next, current)) tab.library = next
      if (current.libraryId !== null) releaseTabPlace(tab)
      return
    }

    dropForeignSearchType(tab, library)
    const tagMap = useTagStore().tagMap
    const facetIds = libraryStore.facetsOf(library).map(tag => tag.id)
    const next: LibraryView = { ...current, conds: [...current.conds] }
    if (next.unsorted && !facetIds.length) next.unsorted = false
    if (next.facetId !== null && !facetIds.includes(next.facetId)) {
      next.facetId = null
      next.valueId = null
    }
    // 只剩一个维度的库不显示未整理维度芯片条（按这个维度看与全部缺失等价）：
    // 不留在看不见、也切换不了的「按维度看」状态里，回到全部缺失
    if (next.unsorted && facetIds.length <= 1) next.facetId = null
    // 取值必须是所在维度的直接子标签；不是了就退回这个维度的墙
    if (next.valueId !== null && tagMap.get(next.valueId)?.parent_id !== next.facetId) {
      next.valueId = null
      next.conds = []
    }
    next.conds = next.conds.filter(id => tagMap.has(id))
    const normalized = normalizeLibraryView(next)
    if (!isSameLibraryView(normalized, current)) tab.library = normalized
  }

  /**
   * 搜索栏选的类型不在库的收录类型里时清掉它。
   *
   * 媒体库只列收录的类型：从工作区带进来的类型筛选（如「文档」），或库设置里刚取消勾选的类型，
   * 在库里只会得到恒空的结果，类型下拉里也没有这一项可以取消，所以直接回到「全部」。
   * 库只收一种类型时类型下拉不显示，选中的类型与「全部」等价，也一并清掉，
   * 免得上下文栏、空状态文案与计数把这个看不见的筛选当成生效的条件。
   *
   * @param tab 标签页状态
   * @param library 标签页所在（或将要进入）的库
   */
  function dropForeignSearchType(tab: TabState, library: MediaLibrary) {
    if (!tab.searchType) return
    if (library.media_types.length <= 1 || !library.media_types.includes(tab.searchType)) tab.searchType = ''
  }

  function isSameLibraryView(a: LibraryView, b: LibraryView): boolean {
    return a.libraryId === b.libraryId && a.facetId === b.facetId && a.valueId === b.valueId
      && a.unsorted === b.unsorted && a.conds.length === b.conds.length
      && a.conds.every((id, index) => id === b.conds[index])
  }

  /**
   * 媒体库视角下没有文件可列时清空文件区（还没有库、停在取值墙上）。
   *
   * @param tab 标签页状态
   */
  function clearLibraryFiles(tab: TabState) {
    invalidateRequests(tab.id)
    tab.files = []
    tab.childDirs = []
    tab.totalCount = 0
    tab.hasMore = false
    tab.isLoading = false
    tab.selectedIds.clear()
    tab.selectedRecords.clear()
    tab.activeId = null
    tab.scrollTop = 0
    unsortedKept.delete(tab.id)
    // 与文件查询的键不同形，之后进到任何一个列文件的位置都算换了范围
    const key = JSON.stringify(['library-idle', tab.library.libraryId, tab.library.facetId])
    tab.queryKey = key
    tab.appliedQuery = key
    tab.queryError = ''
    tab.loaded = true
    tab.dirty = false
  }

  // 标签页 id → 最近一次媒体库重载的序号。等库列表与标签树期间又来了新的重载，
  // 旧的那次就不必再往下走了
  const libraryReloads = new Map<string, number>()

  /**
   * 按标签页在媒体库里的位置重新加载。
   *
   * 库清单与标签树没到位时先去取。标签树同一时刻只有一棵，跟着当前标签页走，
   * 所以后台标签页只标记过期，等切过去时再加载。
   *
   * @param tabId 目标标签页；不传则为当前激活标签页
   * @param minCount 首批至少取回多少条，见 search
   */
  async function reloadLibraryView(tabId?: string, minCount = 0) {
    if (tabId && !tabs.value.has(tabId)) return
    const tab = getTab(tabId)
    if (tab.id !== activeTabId.value) {
      tab.dirty = true
      return
    }

    const seq = (libraryReloads.get(tab.id) ?? 0) + 1
    libraryReloads.set(tab.id, seq)

    if (!libraryReady(tab)) {
      const version = invalidateRequests(tab.id)
      tab.isLoading = true
      tab.queryError = ''
      let failed = false
      try {
        await Promise.all([
          useLibraryStore().loadLibraries(),
          useTagStore().ensureLoaded(LIBRARY_TAG_ROOT),
        ])
      } catch (error) {
        failed = true
        console.error('Failed to load media libraries:', error)
      }

      // 等待期间标签页被关了，或者又来了一次新的重载：交给新的那次
      if (!tabs.value.has(tab.id)) return
      const superseded = libraryReloads.get(tab.id) !== seq || tab.browseMode !== 'library'
      if (superseded) {
        if (isCurrent(tab, version)) tab.isLoading = false
        return
      }
      if (tab.id !== activeTabId.value) {
        if (isCurrent(tab, version)) tab.isLoading = false
        tab.dirty = true
        return
      }
      // 没取到就原样留着：把「加载失败」当成「没有库」会把落盘的位置重置掉
      if (failed || !libraryReady(tab)) {
        if (isCurrent(tab, version)) {
          tab.isLoading = false
          tab.queryError = '媒体库加载失败，请稍后重试'
        }
        return
      }
    }

    await search(undefined, tab.id, minCount)
  }

  /**
   * 改变标签页在媒体库里的位置并重新加载。
   *
   * 补丁里没出现的字段保持原样，但有三条联动：换库时其余字段回到初始状态；
   * 换维度而没给取值时停在新维度的墙上；给了维度或取值而没提未整理时离开未整理清单。
   * 要停在未整理清单里的某个维度（只看缺这个维度的），补丁必须显式带上 unsorted: true，
   * 否则按「给了维度就离开未整理」处理、进到这个维度的墙。
   * 不传补丁相当于按当前位置刷新。
   *
   * @param patch 要修改的字段
   * @param tabId 目标标签页；不传则为当前激活标签页
   */
  async function setLibraryView(patch: Partial<LibraryView> = {}, tabId?: string) {
    if (tabId && !tabs.value.has(tabId)) return
    const tab = getTab(tabId)
    const current = tab.library
    const base = patch.libraryId !== undefined && patch.libraryId !== current.libraryId
      ? defaultLibraryView()
      : current
    const next: LibraryView = { ...base, ...patch, conds: [...(patch.conds ?? base.conds)] }
    if (patch.facetId !== undefined && patch.facetId !== base.facetId && patch.valueId === undefined) {
      next.valueId = null
    }
    if (patch.unsorted === undefined && (patch.facetId != null || patch.valueId != null)) {
      next.unsorted = false
    }
    const normalized = normalizeLibraryView(next)
    if (!isSameLibraryView(normalized, current)) tab.library = normalized

    // 不在媒体库模式时只记下位置，等切到媒体库模式再加载
    if (tab.browseMode !== 'library') return
    await reloadLibraryView(tab.id)
  }

  /**
   * 在标签页里打开一个媒体库（切到媒体库视角），停在它的「全部」。
   *
   * 媒体库不是浏览模式：从侧栏的媒体库列表进来，记下原来的浏览模式，
   * 离开媒体库（点侧栏的工作区）时恢复。
   * 标签页已固定时不改写它，见 divertPinnedTab。
   *
   * @param libraryId 媒体库 id
   * @param tabId 目标标签页；不传则为当前激活标签页
   */
  async function openLibrary(libraryId: number, tabId?: string) {
    if (tabId && !tabs.value.has(tabId)) return
    const tab = getTab(tabId)
    const diverted = divertPinnedTab({ libraryId }, tab.id)
    if (diverted) return diverted
    // 换了库（或刚从工作区进来）：之前那个库里的页面不再是「上一页」
    if (tab.browseMode !== 'library' || tab.library.libraryId !== libraryId) tab.libraryBack = []
    tab.library = { ...defaultLibraryView(), libraryId }
    const library = useLibraryStore().libraryById(libraryId)
    if (library) dropForeignSearchType(tab, library)
    if (tab.browseMode !== 'library') {
      tab.returnMode = tab.browseMode
      // 与 setBrowseMode 一样只改状态：当前标签页由视图里监听浏览模式的
      // watcher 接手加载（它还要清掉标签面板的多选过滤），后台标签页等切过去再加载
      tab.browseMode = 'library'
      if (tab.id !== activeTabId.value) {
        tab.dirty = true
      } else if (isSwitchingTab.value) {
        // 切换标签页途中 watcher 被压住了：标脏交给 switchTab 的 ensureTabLoaded 接手，
        // 多选过滤也在这里清掉（平时由 watcher 清）
        tab.dirty = true
        useTagStore().clearSelection()
      }
      return
    }
    await reloadLibraryView(tab.id)
  }

  /**
   * 让停在媒体库里的标签页回到工作区视角（点侧栏的工作区或全局视图时）。
   *
   * 浏览模式恢复成进入媒体库之前的那一种，工作区换成点中的那个。与切换标签页
   * 一样先压住组件里的 watcher，由这里按新位置统一同步 appStore、换标签树、重载，
   * 免得几个 watcher 各加载一遍。
   * 标签页已固定时不改写它，见 divertPinnedTab。
   *
   * @param workspace 要回到的工作区根路径；全局视图传空串
   * @param isGlobalView 是否回到跨工作区的全局视图
   * @param tabId 目标标签页；不传则为当前激活标签页
   */
  async function leaveLibrary(workspace: string, isGlobalView: boolean, tabId?: string) {
    if (tabId && !tabs.value.has(tabId)) return
    const tab = getTab(tabId)
    if (tab.browseMode !== 'library') return
    const diverted = divertPinnedTab({ workspace, isGlobalView }, tab.id)
    if (diverted) return diverted
    const appStore = useAppStore()
    const tagStore = useTagStore()

    isSwitchingTab.value = true
    try {
      invalidateRequests(tab.id)
      tab.libraryBack = []
      tab.workspace = workspace
      tab.isGlobalView = isGlobalView
      // 不能凭「工作区变没变」判断：在媒体库里添加工作区时，监听工作区的 watcher 已先改了
      // tab.workspace，目录却还是原工作区的。按目录是否落在目标工作区里来定
      if (isGlobalView) {
        tab.currentFolderPath = ''
      } else if (!tab.currentFolderPath || !isPathWithin(tab.currentFolderPath, workspace)) {
        tab.currentFolderPath = tab.folderByWorkspace[workspace] ?? workspace
      }
      // 媒体库写进 searchQuery 的范围与条件不带回工作区
      tab.searchQuery = {}
      tab.browseMode = tab.returnMode
      tab.files = []
      tab.childDirs = []
      tab.totalCount = 0
      tab.hasMore = false
      tab.selectedIds.clear()
      tab.selectedRecords.clear()
      tab.activeId = null
      tab.scrollTop = 0
      unsortedKept.delete(tab.id)

      if (isGlobalView) appStore.setGlobalView(true)
      else appStore.switchWorkspace(workspace)
      tagStore.clearSelection()
      await tagStore.ensureLoaded(tagRootOf(tab))
      // 组件里的 watcher 在 pre flush 时机触发，这里让它们先跑完并因标志位返回
      await nextTick()
      if (tabs.value.has(tab.id)) await reloadCurrentView(tab.id)
    } finally {
      isSwitchingTab.value = false
    }
  }

  /**
   * 等标签页上进行中的加载结束（标签页被关掉也算结束）。
   *
   * @param tab 标签页状态
   * @returns 加载结束时兑现
   */
  function waitTabIdle(tab: TabState): Promise<void> {
    const idle = () => !tab.isLoading || !tabs.value.has(tab.id)
    if (idle()) return Promise.resolve()
    return new Promise(resolve => {
      // sync：isLoading 一落地就兑现，不等调度队列
      const stop = watch(idle, done => {
        if (!done) return
        stop()
        resolve()
      }, { flush: 'sync' })
    })
  }

  /**
   * 「在工作区中显示」（媒体库视角的 CTX-01）：新开一个工作区视角的标签页，进到文件所在目录并选中它。
   *
   * 所在工作区取包含文件路径的最里层工作区（不分大小写与分隔符）。浏览模式沿用当前标签页
   * 进媒体库之前的那一种，它不按目录浏览（全部文件）时用资源管理器。新标签页经 addTab →
   * switchTab 打开：appStore 的工作区由 switchTab 同步过去，组件里的工作区 watcher 被
   * isSwitchingTab 压住，原来的媒体库标签页不动。目录内容分页时一直往后加载到找到该文件，
   * 或没有更多为止；每次判断前先等进行中的加载落地（蜂巢挂载后会按同一目录再加载一次）。
   * 文件未入库（被忽略等）时不选中，静默结束。
   *
   * @param file 要显示的文件
   * @returns status：'no-workspace' 不在任何工作区里，'tab-limit' 标签页已满（已给 tabLimitHits 加一），
   *   'missing' 新标签页已打开但目录里没找到该文件，'shown' 已选中；后两种带新标签页 id，'shown' 还带文件在列表里的下标
   */
  async function revealFileInWorkspace(file: FileSummary): Promise<
    | { status: 'no-workspace' | 'tab-limit' }
    | { status: 'missing'; tabId: string }
    | { status: 'shown'; tabId: string; index: number }
  > {
    const workspace = workspaceOfPath(file.path, useAppStore().workspaces)
    if (!workspace) return { status: 'no-workspace' }
    if (tabOrder.value.length >= MAX_TABS) {
      // store 不碰界面：标签栏监听它给出「已达上限」的提示
      tabLimitHits.value++
      return { status: 'tab-limit' }
    }
    const current = activeTab.value
    const back = toWorkspaceBrowseMode(current.browseMode, current.returnMode)
    const mode: WorkspaceBrowseMode = isFolderScoped(back) ? back : 'explorer'
    // 文件所在目录与目录树节点同为正斜杠写法；就在工作区根下时用工作区自己的写法（与蜂巢/树窗的根节点一致）
    const parent = toPosixPath(file.path).replace(/\/[^/]*$/, '')
    const folder = isPathWithin(workspace, parent) ? workspace : parent

    const tabId = await addTab({
      workspace,
      isGlobalView: false,
      browseMode: mode,
      returnMode: mode,
      currentFolderPath: folder,
    })
    if (!tabId || !tabs.value.has(tabId)) return { status: 'tab-limit' }
    const tab = tabs.value.get(tabId)!
    rememberFolder(workspace, folder, tabId)

    // 蜂巢挂载后读完目录树会 emit select，再按同一目录重载一次：它可能顶掉 switchTab 的首批加载
    // 或下面的分页加载。所以每次判断前先等进行中的加载落地，加载中「没加载出东西」不算没有更多
    const stillThere = () => tabs.value.has(tabId) && isPathWithin(tab.currentFolderPath, folder) && isPathWithin(folder, tab.currentFolderPath)
    let index = -1
    for (;;) {
      await waitTabIdle(tab)
      if (!stillThere()) break
      index = tab.files.findIndex(item => item.id === file.id)
      if (index !== -1 || !tab.hasMore) break
      const before = tab.files.length
      await loadMoreFolderContents(tabId)
      // 没变长且已不在加载：翻不动了（出错等）；还在加载说明被同目录的重载顶掉，回到开头等它落地
      if (tab.files.length <= before && !tab.isLoading) break
    }
    if (index === -1 || !stillThere()) return { status: 'missing', tabId }
    selectFile(file.id, false, tabId)
    if (!tab.selectedIds.has(file.id)) return { status: 'missing', tabId }
    return { status: 'shown', tabId, index }
  }

  /**
   * 媒体库模式下点了一个标签（详情栏媒体信息区的维度取值）。
   *
   * 按标签在当前库里的身份分流：
   *   - 维度本身：切到这个维度的取值墙
   *   - 维度的取值：进这个取值的取值页
   *   - 取值的后代：进所属取值的取值页，并把这个后代作为附加条件（再点一次去掉）
   *   - 其他标签：作为附加条件切换有无；取值墙与未整理清单不带附加条件，
   *     在那里点会先回到「全部」
   * 取值与它的后代走 jumpToLibraryValue：标签页已固定时开新标签页，并可以返回。
   *
   * @param tagId 标签 id
   * @param tabId 目标标签页；不传则为当前激活标签页
   */
  async function applyLibraryTag(tagId: number, tabId?: string) {
    if (tabId && !tabs.value.has(tabId)) return
    const tab = getTab(tabId)
    const library = libraryOf(tab)
    if (!library) return
    const view = tab.library
    const place = useLibraryStore().locateTag(library, tagId)

    if (place && place.valueId === null) {
      return setLibraryView({ facetId: place.facetId, valueId: null, conds: [], unsorted: false }, tab.id)
    }
    if (place && place.valueId === tagId) {
      return jumpToLibraryValue(tab, { facetId: place.facetId, valueId: tagId, conds: [] })
    }
    if (place) {
      const here = !view.unsorted && view.valueId === place.valueId
      const conds = here && view.conds.includes(tagId)
        ? view.conds.filter(id => id !== tagId)
        : [...(here ? view.conds : []), tagId]
      return jumpToLibraryValue(tab, { facetId: place.facetId, valueId: place.valueId, conds })
    }

    if (view.unsorted || isLibraryWall(view)) {
      return setLibraryView({ facetId: null, valueId: null, conds: [tagId], unsorted: false }, tab.id)
    }
    const conds = view.conds.includes(tagId)
      ? view.conds.filter(id => id !== tagId)
      : [...view.conds, tagId]
    return setLibraryView({ conds }, tab.id)
  }

  /**
   * 给标签页当前这一页拍快照，返回时照它恢复。
   *
   * @param tab 标签页状态
   * @param fromTabId 返回时要切回的标签页；为空表示在原地恢复
   * @returns 快照
   */
  function snapshotLibraryPage(tab: TabState, fromTabId: string | null): LibraryBackEntry {
    // 留在未整理清单里的已补全文件，重新查询时不会再列出来，按没列出来的算
    const kept = unsortedKept.get(tab.id)
    const loaded = new Set(tab.files.map(file => file.id).filter(id => !kept?.has(id)))
    const selected = new Map([...tab.selectedIds].flatMap(id => {
      const file = findSelectedRecord(tab, id)
      return file ? [[id, file] as const] : []
    }))
    return {
      view: { ...tab.library, conds: [...tab.library.conds] },
      searchText: tab.searchText,
      searchType: tab.searchType,
      scrollTop: tab.id === activeTabId.value ? scrollHooks?.capture() ?? tab.scrollTop : tab.scrollTop,
      loadedCount: tab.files.length,
      selected,
      hiddenIds: new Set([...selected.keys()].filter(id => !loaded.has(id))),
      activeId: tab.activeId,
      fromTabId,
    }
  }

  /**
   * 跳到一个取值页，并记下跳转前的页面供返回。
   *
   * 取值页要列出这个取值名下的全部文件，不带上一页的搜索词与类型。标签页已固定时不改写它，
   * 每次都另开一个标签页（已满时只给 tabLimitHits 加一）；已经停在这一页时只刷新。
   *
   * @param tab 标签页状态
   * @param target 要去的维度、取值与附加条件
   */
  async function jumpToLibraryValue(tab: TabState, target: Pick<LibraryView, 'facetId' | 'valueId' | 'conds'>) {
    const view = normalizeLibraryView({ ...target, libraryId: tab.library.libraryId, unsorted: false })
    if (isSameLibraryView(view, tab.library) && !tab.searchText && !tab.searchType) {
      return setLibraryView({}, tab.id)
    }
    if (tab.pinned) {
      if (tabOrder.value.length >= MAX_TABS) {
        tabLimitHits.value++
        return
      }
      await addTab({
        workspace: tab.workspace,
        isGlobalView: tab.isGlobalView,
        currentFolderPath: tab.currentFolderPath,
        browseMode: 'library',
        returnMode: tab.returnMode,
        library: view,
        libraryBack: [snapshotLibraryPage(tab, tab.id)],
      })
      return
    }
    tab.libraryBack = [...tab.libraryBack, snapshotLibraryPage(tab, null)].slice(-MAX_LIBRARY_BACK)
    tab.searchText = ''
    tab.searchType = ''
    await setLibraryView(view, tab.id)
    // 滚动容器还是原来那个，不会自己回到顶部；等待期间又跳走或返回了就不动它
    if (tab.id === activeTabId.value && isSameLibraryView(tab.library, view)) scrollHooks?.restore(0)
  }

  /**
   * 标签页的「返回」会回到哪一页。
   *
   * @param tab 标签页状态
   * @returns 上一页的快照；没有跳转过、或已不在那个库里时为 undefined
   */
  function libraryBackOf(tab: TabState): LibraryBackEntry | undefined {
    const entry = tab.libraryBack[tab.libraryBack.length - 1]
    return entry && tab.browseMode === 'library' && entry.view.libraryId === tab.library.libraryId ? entry : undefined
  }

  /**
   * 「返回」要切回的那个标签页。
   *
   * @param entry 上一页的快照
   * @returns 从固定标签页跳过来、且它还停在这个库里时为那个标签页；否则为 undefined（在原地恢复）
   */
  function libraryBackTab(entry: LibraryBackEntry): TabState | undefined {
    const source = entry.fromTabId ? tabs.value.get(entry.fromTabId) : undefined
    return source && entry.view.libraryId !== null && isTabAt(source, { libraryId: entry.view.libraryId })
      ? source : undefined
  }

  /**
   * 返回跳到取值页之前的那一页：位置、搜索词、类型、选择与滚动位置都恢复。
   *
   * 从固定标签页跳过来的，切回那个标签页，本标签页留着；它已经关掉或去了别处时在原地恢复。
   */
  async function goBackLibrary() {
    const tab = activeTab.value
    const entry = libraryBackOf(tab)
    if (!entry) return
    const source = libraryBackTab(entry)
    if (source) return switchTab(source.id)

    tab.libraryBack = tab.libraryBack.slice(0, -1)
    const view = normalizeLibraryView(entry.view)
    tab.library = view
    tab.searchText = entry.searchText
    tab.searchType = entry.searchType
    await reloadLibraryView(tab.id, entry.loadedCount)
    // 中途又来了一次刷新时上面那次会提前返回，等它落地
    await waitTabIdle(tab)
    // 没加载成、又去了别处，或原来的取值已经不在：选择与滚动位置对不上，不恢复
    if (!tabs.value.has(tab.id) || tab.dirty || tab.queryError || tab.queryKey !== tab.appliedQuery) return
    if (!isSameLibraryView(tab.library, view)) return
    const loaded = new Set(tab.files.map(file => file.id))
    const selected = [...entry.selected].filter(([id]) => loaded.has(id) || entry.hiddenIds.has(id) || tab.hasMore)
    tab.selectedRecords = new Map(selected)
    tab.selectedIds = new Set(selected.map(([id]) => id))
    tab.activeId = entry.activeId !== null && tab.selectedIds.has(entry.activeId) ? entry.activeId : _firstSelectedId(tab)
    // 原来列着、这次取回的部分里没有的：等后几页加载完再核对
    const waiting = selected.map(([id]) => id).filter(id => !loaded.has(id) && !entry.hiddenIds.has(id))
    if (waiting.length) missingSelected.set(tab.id, new Set(waiting))
    tab.scrollTop = entry.scrollTop
    if (tab.id === activeTabId.value) { await nextTick(); scrollHooks?.restore(entry.scrollTop) }
  }

  /**
   * 媒体库里按 Esc 往回退一级。
   *
   * 顺序是：去掉最后一个附加条件 → 从取值页回到取值墙 → 从未整理清单的某个维度回到
   * 全部缺失 → 从取值墙或未整理清单回到「全部」。
   * 取消文件选择排在这些之前，由视图自己处理。
   *
   * @param tabId 目标标签页；不传则为当前激活标签页
   * @returns 是否退了一级；已经在「全部」且没有条件时为假
   */
  function stepBackLibraryView(tabId?: string): boolean {
    if (tabId && !tabs.value.has(tabId)) return false
    const tab = getTab(tabId)
    if (tab.browseMode !== 'library' || !libraryOf(tab)) return false
    const view = tab.library
    if (view.conds.length) {
      void setLibraryView({ conds: view.conds.slice(0, -1) }, tab.id)
    } else if (view.valueId !== null) {
      void setLibraryView({ valueId: null, conds: [] }, tab.id)
    } else if (view.unsorted && view.facetId !== null) {
      // 必须带上 unsorted，否则给了维度会被当成离开未整理
      void setLibraryView({ facetId: null, unsorted: true }, tab.id)
    } else if (view.unsorted || view.facetId !== null) {
      void setLibraryView({ facetId: null, valueId: null, conds: [], unsorted: false }, tab.id)
    } else {
      return false
    }
    return true
  }

  /**
   * 在取值墙或未整理清单里输入了搜索词：回到「全部」再筛。
   *
   * 取值墙不列文件，搜不出东西；未整理清单只是库的一小部分，
   * 用户搜片名时要找的是整个库里的那一部。
   *
   * @param tabId 目标标签页；不传则为当前激活标签页
   * @returns 位置是否因此改变
   */
  function leaveLibraryWallForSearch(tabId?: string): boolean {
    // 防抖期间标签页可能已被关掉：不能让 getTab 的兜底落到别的标签页上
    if (tabId && !tabs.value.has(tabId)) return false
    const tab = getTab(tabId)
    if (tab.browseMode !== 'library' || !tab.searchText.trim()) return false
    if (!tab.library.unsorted && !isLibraryWall(tab.library)) return false
    tab.library = { ...defaultLibraryView(), libraryId: tab.library.libraryId }
    return true
  }

  /**
   * 清掉媒体库里的全部筛选：附加条件、搜索词与类型。
   *
   * 位置（哪个库、哪个维度、哪个取值）不动：在某位演员的页面上清除筛选，
   * 看到的是这位演员的全部作品，而不是回到整个库。
   *
   * @param tabId 目标标签页；不传则为当前激活标签页
   */
  async function clearLibraryFilters(tabId?: string) {
    if (tabId && !tabs.value.has(tabId)) return
    const tab = getTab(tabId)
    tab.searchText = ''
    tab.searchType = ''
    await setLibraryView({ conds: [] }, tab.id)
  }

  /**
   * 「随便挑一部」：在当前位置的全部结果里随机挑一个，并只选中它。
   *
   * 停在取值墙上时没有文件可挑，先回到「全部」再挑。挑中的那一项若还没加载到，
   * 单独把它取回来，只作为选中项记下（详情栏照常显示），不为了它把前面的几千项都加载进来。
   * 取这一项失败时异常原样抛出，由视图提示。
   *
   * @param tabId 目标标签页；不传则为当前激活标签页
   * @param random 取 [0, 1) 随机数的函数，测试时替换
   * @returns 挑中的文件与它在已加载列表里的下标（没加载到时为 -1）；没有可挑的为 null
   */
  async function pickRandomLibraryFile(
    tabId?: string,
    random: () => number = Math.random,
  ): Promise<{ file: FileSummary; index: number } | null> {
    if (tabId && !tabs.value.has(tabId)) return null
    const tab = getTab(tabId)
    if (!libraryOf(tab)) return null
    if (isLibraryWall(tab.library)) {
      await setLibraryView({ facetId: null, valueId: null, conds: [], unsorted: false }, tab.id)
      if (!tabs.value.has(tab.id) || !libraryOf(tab)) return null
    }
    // 列表还没按当前位置加载出来（或上一次加载失败）：此时的总数不是这个位置的总数
    if (tab.queryError || tab.queryKey !== tab.appliedQuery) return null

    const total = tab.totalCount
    if (total <= 0) return null
    let index = Math.min(total - 1, Math.floor(random() * total))
    // 尽量不重复挑中正在看的那一个
    const activeIndex = tab.activeId === null ? -1 : tab.files.findIndex(file => file.id === tab.activeId)
    if (total > 1 && index === activeIndex) index = (index + 1) % total

    if (index < tab.files.length) {
      const file = tab.files[index]
      tab.selectedIds = new Set([file.id])
      tab.selectedRecords = new Map()
      tab.activeId = file.id
      return { file, index }
    }

    const key = tab.queryKey
    // 留在未整理清单里的已补全文件排在已加载的部分里，服务端的偏移要把它们扣掉
    const offset = index - (unsortedKept.get(tab.id)?.size ?? 0)
    const result = await fileApi.search({ ...composeQuery(tab), offset, limit: 1 })
    // 等待期间换了位置或关了标签页：挑中的那一项已经不属于眼前的结果
    if (!tabs.value.has(tab.id) || tab.queryKey !== key) return null
    const file = result.files[0]
    if (!file) return null
    selectExternalFile(file, tab.id)
    return { file, index: -1 }
  }

  let libraryRefreshQueued = false

  /**
   * 标签或文件的标签关联变了：媒体库的墙与计数过期，停在媒体库里的标签页重载。
   *
   * 同一轮里的多次调用合并成一次（批量打标签时每个文件都会调到这里）。
   * 文件列表只重载当前标签页，后台标签页标记过期，切过去时再加载。
   */
  function queueLibraryRefresh() {
    if (libraryRefreshQueued) return
    libraryRefreshQueued = true
    queueMicrotask(() => {
      libraryRefreshQueued = false
      useLibraryStore().invalidate()
      for (const tab of tabs.value.values()) {
        if (tab.browseMode !== 'library') continue
        if (tab.id === activeTabId.value) void reloadLibraryView(tab.id)
        else tab.dirty = true
      }
    })
  }

  // ══════════════════════════════════════════════════════════════
  // 标签页操作
  // ══════════════════════════════════════════════════════════════

  /**
   * 视图层注册的滚动读写钩子。
   *
   * store 不碰 DOM，但切换标签页时「存旧位置」必须发生在 activeTabId 改变
   * 之前（改后 DOM 立刻按新标签页数据 patch，旧位置已被夹掉），
   * 「恢复新位置」又必须在数据落地之后——这个时序只有 switchTab 内部知道，
   * 用 watcher 在组件侧做不到，故由视图注册钩子交给 store 调度。
   */
  let scrollHooks: {
    capture: () => number
    restore: (top: number) => void
    locate?: (options?: LocateOptions) => Promise<boolean>
  } | null = null

  /**
   * 注册滚动位置读写钩子（由 BrowserView 在挂载时调用）。
   *
   * @param hooks capture 读当前视图滚动位置；restore 恢复到指定位置；
   *   locate（可选）把文件区滚到选中的文件面前，见 locateSelection
   * @returns 注销函数
   */
  function registerScrollHooks(hooks: {
    capture: () => number
    restore: (top: number) => void
    locate?: (options?: LocateOptions) => Promise<boolean>
  }): () => void {
    scrollHooks = hooks
    return () => {
      if (scrollHooks === hooks) scrollHooks = null
    }
  }

  /**
   * 把文件区滚到选中的文件面前（UI-07 的「定位」按钮）。
   *
   * 滚动与挑目标都在视图里（BrowserView 注册的 locate 钩子）：store 不碰 DOM。
   * 只滚动，不改选择、不改活动文件。
   *
   * @param options focus 为真时把键盘焦点移到目标卡片上
   * @returns 是否定位到了某个文件；视图还没挂载、选中项都不在已加载的列表里时为 false
   */
  async function locateSelection(options?: LocateOptions): Promise<boolean> {
    return (await scrollHooks?.locate?.(options)) ?? false
  }

  /**
   * 把当前视图的滚动位置存入指定标签页。
   *
   * 只认确实存在的标签页，不走 getTab 的兜底：closeTab 会先把 activeTabId
   * 置空再切走，兜底会把即将关闭标签页的滚动位置写到 tabOrder[0] 上去。
   *
   * @param tabId 目标标签页 id
   */
  function captureTabScroll(tabId?: string) {
    if (!scrollHooks || !tabId) return
    const tab = tabs.value.get(tabId)
    if (!tab) return
    tab.scrollTop = scrollHooks.capture()
  }

  /**
   * 确保标签页已有数据，尚未加载或已过期时按其自身浏览上下文加载。
   *
   * @param tabId 目标标签页 id
   */
  async function ensureTabLoaded(tabId?: string) {
    const tab = getTab(tabId)
    if (tab.loaded && !tab.dirty) return
    // 拖拽期间不做「过期重载」：重载会换掉 files 数组，被拖拽的源卡片随之卸载，
    // 绑在它上面的 dragend 永不触发，拖拽状态残留。dirty 保持置位，
    // 拖拽结束后由 refreshDirtyActiveTab 补上。
    // 但从未加载过的标签页仍要加载——否则悬停切过去是一片空白。
    if (tab.loaded && isItemDragInProgress()) return
    await reloadCurrentView(tab.id)
  }

  /**
   * 拖拽结束后补上被跳过的过期重载。
   *
   * 由视图在 window dragend/drop 时调用；此刻拖拽状态已被兜底清理清空，
   * ensureTabLoaded 不会再跳过。
   */
  async function refreshDirtyActiveTab() {
    const tab = activeTab.value
    if (!tab.dirty) return
    await reloadCurrentView(tab.id)
  }

  /**
   * 切换到指定标签页。
   *
   * 先置 isSwitchingTab 抑制组件 watcher，等一轮 flush 让它们空转掉，
   * 再按目标标签页自身的工作区与位置恢复数据。
   *
   * 工作区归标签页所有：appStore 的 activeWorkspace/isGlobalView 是
   * 「当前标签页的工作区」的投影，切换标签页时反向同步过去，
   * 侧栏高亮、标签面板、蜂巢导航等消费方无需各自感知标签页。
   *
   * @param tabId 目标标签页 id
   */
  async function switchTab(tabId: string) {
    if (!tabs.value.has(tabId) || tabId === activeTabId.value) return

    const appStore = useAppStore()
    const tagStore = useTagStore()

    // 必须在 activeTabId 改变前读：改后 DOM 立即按新标签页数据重绘，
    // 此时读到的是新列表的滚动位置（多为 0），旧位置就丢了
    captureTabScroll(activeTabId.value)

    isSwitchingTab.value = true
    activeTabId.value = tabId
    const tab = tabs.value.get(tabId)!

    try {
      const wsChanged =
        tab.workspace !== (appStore.activeWorkspace || '') ||
        tab.isGlobalView !== appStore.isGlobalView

      if (wsChanged) {
        // 同步 appStore 到该标签页所属工作区
        if (tab.isGlobalView) {
          appStore.setGlobalView(true)
        } else if (tab.workspace) {
          appStore.switchWorkspace(tab.workspace)
        }
      }
      // 标签按工作区隔离：换到要另一棵标签树的标签页时重载（媒体库与全局视图用
      // 全部工作区的那一棵）。不能只看已落地的 loadedRoot：另一棵树可能正在路上，
      // ensureLoaded 会等同一棵、顶掉另一棵，已经到位时直接返回，不重复请求
      await tagStore.ensureLoaded(tagRootOf(tab))

      // 工作区视角不恢复属于媒体库的标签：标签面板里看不到它们，选中了也去不掉。
      // 条件里真有残留时把它清掉，已加载的列表是按旧条件查的，标脏后由下面重载
      if (dropLibraryTagFilter(tab)) tab.dirty = true
      tagStore.selectedTagIds = new Set(workspaceTagFilter(tab) ?? [])

      // 先取出目标位置：脏标签页会走重载，而重载（loadFolderContents/search）
      // 会把 scrollTop 归零，等它跑完再读就只剩 0 了
      const targetScroll = tab.scrollTop

      // watcher 默认在 pre flush 时机触发，这里让它们先跑完并因标志位返回
      await nextTick()
      await ensureTabLoaded(tabId)
      // 停在媒体库里、数据却没就绪（等待期间点开了媒体库，或标签树被别处换过）：补一次加载
      if (tab.id === activeTabId.value && tab.browseMode === 'library' && !libraryReady(tab) && !tab.isLoading) {
        await reloadLibraryView(tab.id)
      }
      // 数据落地后再恢复滚动位置：虚拟滚动容器的高度由列表长度撑起，
      // 数据未就位时赋值会被夹到 0
      scrollHooks?.restore(targetScroll)
    } finally {
      isSwitchingTab.value = false
    }
  }

  /**
   * 新建标签页并切换过去。
   *
   * @param init 初始字段；不传 workspace 时沿用当前标签页的工作区
   * @returns 新标签页 id；已达数量上限时返回空串
   */
  async function addTab(init?: Partial<TabState>): Promise<string> {
    if (tabOrder.value.length >= MAX_TABS) return ''

    const current = activeTab.value
    const workspace = init?.workspace ?? current.workspace
    const isGlobalView = init?.isGlobalView ?? current.isGlobalView
    const browseMode = init?.browseMode ?? current.browseMode
    // 逐字段取值而非 { ...defaults, ...init }：后者在 init 显式带
    // undefined 字段时会把算好的默认值冲掉
    const tab = createTab({
      workspace,
      isGlobalView,
      // 沿用当前标签页的浏览模式（或媒体库视角），位置则回到工作区根目录
      browseMode,
      returnMode: init?.returnMode ?? current.returnMode,
      currentFolderPath: init?.currentFolderPath ?? workspace,
      searchText: init?.searchText ?? '',
      searchType: init?.searchType ?? '',
      // 新标签页从当前这个库的「全部」开始（媒体库与工作区无关）
      library: init?.library ?? { ...defaultLibraryView(), libraryId: current.library.libraryId },
      libraryBack: init?.libraryBack,
    })
    tabs.value.set(tab.id, tab)
    tabOrder.value.push(tab.id)
    await switchTab(tab.id)
    return tab.id
  }

  /**
   * 关闭标签页。
   *
   * 恒保留至少一个标签页（activeTab 的兜底依赖该不变量）。
   * 固定的标签页要先取消固定才能关。
   *
   * @param tabId 待关闭的标签页 id
   * @param force 固定的也照关（所在工作区被移除、已失效时用）
   */
  async function closeTab(tabId: string, force = false) {
    if (!force && tabs.value.get(tabId)?.pinned) return
    if (tabOrder.value.length <= 1) return
    const idx = tabOrder.value.indexOf(tabId)
    if (idx === -1) return

    tabOrder.value.splice(idx, 1)
    tabs.value.delete(tabId)

    // 关闭当前标签页时激活右邻，没有右邻则取左邻（与浏览器一致）
    if (activeTabId.value === tabId) {
      const nextId = tabOrder.value[idx] ?? tabOrder.value[idx - 1]
      activeTabId.value = ''
      await switchTab(nextId)
    }
  }

  /**
   * 关闭属于指定工作区的所有标签页（工作区被移除时调用）。
   *
   * 恒保留至少一个标签页；若全部标签页都属于该工作区，最后一个会被重置
   * 到新的活动工作区，而非留着指向已移除工作区的失效内容。
   *
   * @param ws 被移除的工作区根路径
   */
  async function closeWorkspaceTabs(ws: string) {
    // 停在媒体库里的标签页与工作区无关，不关；只把它离开媒体库时要回的工作区换掉
    const appStore = useAppStore()
    for (const t of tabs.value.values()) {
      if (t.browseMode !== 'library' || t.isGlobalView || t.workspace !== ws) continue
      t.workspace = appStore.activeWorkspace || ''
      t.currentFolderPath = t.workspace
      delete t.folderByWorkspace[ws]
    }
    const victims = tabOrder.value.filter(id => {
      const t = tabs.value.get(id)
      return t && t.browseMode !== 'library' && !t.isGlobalView && t.workspace === ws
    })

    for (const id of victims) {
      if (tabOrder.value.length <= 1) break
      // 工作区已经不在了，固定的也照关
      await closeTab(id, true)
    }

    // 只剩一个且仍指向被移除的工作区：原地重置，交由调用方重新加载
    const last = activeTab.value
    if (last && !last.isGlobalView && last.workspace === ws) {
      const fallback = appStore.activeWorkspace || ''
      releaseTabPlace(last)
      last.workspace = fallback
      last.currentFolderPath = fallback
      last.folderByWorkspace = {}
      last.files = []
      last.childDirs = []
      last.selectedIds = new Set()
      last.activeId = null
      last.totalCount = 0
      last.hasMore = false
      invalidateRequests(last.id)
      last.searchQuery = {}
      last.searchText = ''
      last.searchType = ''
      last.library = defaultLibraryView()
      last.loaded = false
      last.dirty = true
    }
  }

  /**
   * 剔除指向已不存在工作区的恢复标签页（appStore 工作区列表就绪后调用一次）。
   *
   * 跨会话恢复时 store 无从判断落盘的 workspace 是否还在列表里——工作区可能
   * 在上次会话之后被移除。不剔除会留下一个点开就报错的死标签页。
   *
   * 恒保留至少一个标签页；全部失效时最后一个被重置到活动工作区。
   *
   * @param validWorkspaces 当前有效的工作区根路径列表
   */
  async function pruneInvalidTabs(validWorkspaces: string[]) {
    const valid = new Set(validWorkspaces)
    // 停在媒体库里的标签页与工作区无关，留着；只把它要回的工作区换成还在的
    for (const t of tabs.value.values()) {
      if (t.browseMode !== 'library' || t.isGlobalView || !t.workspace || valid.has(t.workspace)) continue
      t.workspace = validWorkspaces[0] || ''
      t.currentFolderPath = t.workspace
      t.folderByWorkspace = {}
    }
    const victims = tabOrder.value.filter(id => {
      const t = tabs.value.get(id)
      // workspace 为空的是「新标签页」（工作区尚未补齐），不算失效
      return t && t.browseMode !== 'library' && !t.isGlobalView && t.workspace && !valid.has(t.workspace)
    })
    for (const id of victims) {
      if (tabOrder.value.length <= 1) break
      // 工作区已经不在了，固定的也照关
      await closeTab(id, true)
    }
    const last = activeTab.value
    if (last && !last.isGlobalView && last.workspace && !valid.has(last.workspace)) {
      const fallback = validWorkspaces[0] || ''
      releaseTabPlace(last)
      last.workspace = fallback
      last.currentFolderPath = fallback
      last.folderByWorkspace = {}
      invalidateRequests(last.id)
      last.searchQuery = {}
      last.searchText = ''
      last.searchType = ''
      last.library = defaultLibraryView()
      last.loaded = false
      last.dirty = true
    }
  }

  /**
   * 设置标签页所属工作区（切换工作区时由外部调用）。
   *
   * @param workspace 工作区根路径
   * @param isGlobalView 是否为跨工作区全局视图
   * @param tabId 目标标签页；不传则为当前激活标签页
   */
  function setTabWorkspace(workspace: string, isGlobalView: boolean, tabId?: string) {
    const tab = getTab(tabId)
    if (tab.workspace !== workspace || tab.isGlobalView !== isGlobalView) {
      invalidateRequests(tab.id)
      tab.searchQuery = {}
    }
    tab.workspace = workspace
    tab.isGlobalView = isGlobalView
  }

  /**
   * 固定或取消固定一个标签页。
   *
   * @param tabId 标签页 id
   * @param pinned 是否固定
   */
  function setTabPinned(tabId: string, pinned: boolean) {
    const tab = tabs.value.get(tabId)
    if (tab) tab.pinned = pinned
  }

  /**
   * 给一个标签页起名字；只影响这个标签页的标题，不动工作区、目录和媒体库。
   *
   * @param tabId 标签页 id
   * @param title 新名字；留空则恢复按所在位置显示
   */
  function renameTab(tabId: string, title: string) {
    const tab = tabs.value.get(tabId)
    if (tab) tab.customTitle = title.trim()
  }

  /**
   * 把一个标签页挪到指定位置。
   *
   * @param tabId 标签页 id
   * @param toIndex 挪完之后它在标签栏里的序号
   */
  function moveTab(tabId: string, toIndex: number) {
    const from = tabOrder.value.indexOf(tabId)
    if (from === -1 || from === toIndex) return
    tabOrder.value.splice(from, 1)
    tabOrder.value.splice(toIndex, 0, tabId)
  }

  /** 标签页所在的工作区或媒体库已经不在了：固定与用户起的名字都是冲着它去的，一并取消 */
  function releaseTabPlace(tab: TabState) {
    tab.pinned = false
    tab.customTitle = ''
  }

  /** 因标签页已满而没能另开标签页的次数；界面监听它给出提示（store 不碰界面） */
  const tabLimitHits = ref(0)

  /**
   * 固定的标签页不改写：要去别的工作区或媒体库时，切到已停在那里的标签页，没有就新建。
   *
   * 标签页已满又没有可切过去的标签页时什么都不做，只给 tabLimitHits 加一。
   *
   * @param place 要去的地方
   * @param tabId 目标标签页；不传则为当前激活标签页
   * @returns 已接手时返回 Promise（调用方不要再改写原标签页）；没固定或本来就在那里返回 null
   */
  function divertPinnedTab(place: TabPlace, tabId?: string): Promise<void> | null {
    const tab = getTab(tabId)
    if (!tab.pinned || isTabAt(tab, place)) return null
    const existing = tabList.value.find(item => item.id !== tab.id && isTabAt(item, place))
    if (existing) return switchTab(existing.id)
    if (tabOrder.value.length >= MAX_TABS) {
      tabLimitHits.value++
      return Promise.resolve()
    }
    // 新标签页沿用固定页的工作区浏览模式；进媒体库的那一种还带上「离开后回哪」
    const mode = toWorkspaceBrowseMode(tab.browseMode, tab.returnMode)
    const init: Partial<TabState> = 'libraryId' in place
      ? {
          workspace: tab.workspace,
          isGlobalView: tab.isGlobalView,
          currentFolderPath: tab.isGlobalView ? '' : tab.workspace,
          browseMode: 'library',
          returnMode: mode,
          library: { ...defaultLibraryView(), libraryId: place.libraryId },
        }
      : {
          workspace: place.workspace,
          isGlobalView: place.isGlobalView,
          currentFolderPath: place.isGlobalView ? '' : place.workspace,
          browseMode: mode,
          returnMode: mode,
        }
    return addTab(init).then(() => undefined)
  }

  /**
   * 工作区标签页所在的地方是否还在。
   *
   * 全局视图页在还有工作区时才算有地方；工作区页要它的工作区还在清单里
   * （空白标签页还没有工作区，不算）。
   *
   * @param tab 标签页状态（不是媒体库视角）
   * @returns 所在的地方还在时为真
   */
  function isPlaceAlive(tab: TabState): boolean {
    const app = useAppStore()
    return tab.isGlobalView ? app.workspaces.length > 0 : app.workspaces.includes(tab.workspace)
  }

  /** 是固定的工作区标签页、且所在的地方还在 */
  function isAnchoredPin(tab: TabState): boolean {
    return tab.pinned && tab.browseMode !== 'library' && isPlaceAlive(tab)
  }

  /**
   * appStore 的工作区被换到这里时，当前标签页是否固定着不跟过去。
   *
   * 为真时 followAppWorkspace 会另开或切到对应标签页（满了就把 appStore 换回来）。
   * 同样监听工作区的组件（标签面板）据此跳过对当前标签页的改写：它的 watcher 先于
   * followAppWorkspace 触发，照旧清标签选择的话，清掉的是固定页的过滤条件。
   *
   * @param workspace appStore 现在的工作区根路径
   * @param isGlobalView appStore 现在是否处于全局视图
   * @returns 当前标签页固定在别处、不跟过去时为真
   */
  function pinnedTabStays(workspace: string, isGlobalView: boolean): boolean {
    const tab = activeTab.value
    return isAnchoredPin(tab) && !isTabAt(tab, { workspace, isGlobalView })
  }

  /**
   * appStore 的工作区被标签页体系之外的操作换掉时（添加工作区、移除工作区、启动恢复），
   * 让当前标签页跟上；固定的工作区标签页不跟，改为另开或切到对应标签页。
   *
   * 目标与当前标签页一致时是空操作，可以重复调用。
   *
   * @param workspace appStore 现在的工作区根路径
   * @param isGlobalView appStore 现在是否处于全局视图
   */
  function followAppWorkspace(workspace: string, isGlobalView: boolean) {
    const tab = activeTab.value
    if (tab.browseMode !== 'library') {
      if (isAnchoredPin(tab)) {
        if (divertPinnedTab({ workspace, isGlobalView }, tab.id)) {
          // 标签页已满、没切走：仍停在固定页。appStore 已被换走，按切换标签页的流程换回来，
          // 标签树与标签选择一并恢复（与 closeTab 一样先置空再切回）
          if (activeTabId.value === tab.id) {
            captureTabScroll(tab.id)
            activeTabId.value = ''
            void switchTab(tab.id)
          }
          return
        }
      } else if (tab.workspace && !isPlaceAlive(tab)) {
        // 自己的工作区已经不在了：原地改写成新的去处
        releaseTabPlace(tab)
      }
    }
    setTabWorkspace(workspace, isGlobalView)
  }

  /**
   * 排序变了：重载当前标签页，其他标签页标记过期，切过去时再按新排序加载。
   *
   * 排序由全部标签页共用。其他标签页正在途中的请求带的是旧排序，一并作废，
   * 否则它返回时会清掉过期标记，切过去仍是旧顺序。
   */
  function applySortChange() {
    for (const tab of tabs.value.values()) {
      if (tab.id === activeTabId.value || !tab.isLoading) continue
      invalidateRequests(tab.id)
      tab.isLoading = false
    }
    markTabsDirty(activeTabId.value)
    void reloadCurrentView()
  }

  // 切换排序字段：同字段切换升/降序，异字段切换到升序，随后按当前视图重载
  function setSortBy(field: string) {
    if (sortBy.value === field) {
      sortDesc.value = !sortDesc.value
    } else {
      sortBy.value = field
      sortDesc.value = false
    }
    applySortChange()
  }

  // 明确指定排序字段与方向，随后按当前视图重载
  function setSort(field: string, desc: boolean) {
    sortBy.value = field
    sortDesc.value = desc
    applySortChange()
  }

  // 以下就地更新类操作遍历所有标签页：同一文件可能同时出现在多个标签页的
  // 列表快照中，只改当前标签页会让其它标签页显示过期的标签/元数据。

  // 回填惰性探测得到的媒体元数据，避免同一会话内重复请求
  function updateFileMediaInfo(fileId: number, info: MediaInfo) {
    for (const tab of tabs.value.values()) {
      const file = tab.files.find(f => f.id === fileId)
      if (!file) continue
      file.duration = info.duration
      file.width = info.width
      file.height = info.height
      file.bitrate = info.bitrate
    }
  }

  /**
   * 回填修改媒体信息后服务端返回的摘要：片名、年份、封面。
   *
   * 只就地改已加载的那一条，不重新查询：刚改完片名就让这一项按新名字换位置，
   * 用户会找不到自己正在编辑的东西。顺序等下一次刷新或换排序时再更新。
   * 媒体信息只有媒体库的查询才带，所以只回填停在媒体库里的标签页。
   *
   * @param summary 接口返回的文件摘要（带媒体信息）
   */
  function applyMediaMeta(summary: FileSummary) {
    for (const tab of tabs.value.values()) {
      if (tab.browseMode !== 'library') continue
      // 同一个文件可能既在已加载列表里、又作为选中项留有一份旧记录，都要改
      recordsOf(tab).forEach(file => {
        if (file.id !== summary.id) return
        file.title = summary.title ?? null
        file.year = summary.year ?? null
        file.cover_path = summary.cover_path ?? null
        file.cover_custom = !!summary.cover_custom
        file.cover_mode = summary.cover_mode ?? null
      })
    }
  }

  /**
   * 文件改名、移动之后，回填选中项留着的记录。
   *
   * 列表重载会换掉列出来的那些；被筛选挡住的选中项不在结果里，不回填的话详情栏一直是旧名字、旧路径。
   *
   * @param files 接口返回的文件摘要
   */
  function updateFileRecords(files: FileSummary[]) {
    const fresh = new Map(files.map(file => [file.id, file]))
    for (const tab of tabs.value.values()) {
      recordsOf(tab).forEach(record => {
        const file = fresh.get(record.id)
        if (!file) return
        record.name = file.name
        record.path = file.path
        record.type = file.type
        record.size = file.size
        record.modified_at = file.modified_at
        // 跨工作区移动会去掉不再适用的标签
        record.tag_ids = [...file.tag_ids]
      })
    }
  }

  // 凡是改了文件与标签关联的回填，末尾都调一次 queueLibraryRefresh：
  // 媒体库的墙、计数与文件清单都由这些关联算出来，关联变了它们就过期了。

  function updateFileTags(fileId: number, tagIds: number[]) {
    updateBatchFileTags([fileId], tagIds)
  }

  function updateBatchFileTags(fileIds: number[], tagIds: number[]) {
    const idSet = new Set(fileIds)
    for (const tab of tabs.value.values()) {
      recordsOf(tab).forEach(file => {
        if (idSet.has(file.id)) file.tag_ids = [...tagIds]
      })
    }
    queueLibraryRefresh()
  }

  function addTagsToFile(fileId: number, tagIds: number[]) {
    addTagsToFiles([fileId], tagIds)
  }

  function addTagsToFiles(fileIds: number[], tagIds: number[]) {
    const idSet = new Set(fileIds)
    for (const tab of tabs.value.values()) {
      recordsOf(tab).forEach(file => {
        if (idSet.has(file.id)) file.tag_ids = Array.from(new Set([...file.tag_ids, ...tagIds]))
      })
    }
    queueLibraryRefresh()
  }

  function removeTagFromAllFiles(tagId: number) {
    for (const tab of tabs.value.values()) {
      recordsOf(tab).forEach(file => {
        const idx = file.tag_ids.indexOf(tagId)
        if (idx !== -1) {
          file.tag_ids.splice(idx, 1)
        }
      })
    }
    queueLibraryRefresh()
  }

  function removeTagFromFiles(fileIds: number[], tagId: number) {
    const idSet = new Set(fileIds)
    for (const tab of tabs.value.values()) {
      recordsOf(tab).forEach(file => {
        if (!idSet.has(file.id)) return
        const idx = file.tag_ids.indexOf(tagId)
        if (idx !== -1) {
          file.tag_ids.splice(idx, 1)
        }
      })
    }
    queueLibraryRefresh()
  }

  /**
   * 从一批已加载的文件上一次去掉多个标签。
   *
   * 不可交叉维度里新加的取值替换了原有的，后端报回被替换的标签，这里同步去掉。
   *
   * @param fileIds 文件 ID
   * @param tagIds 要去掉的标签 ID
   */
  function removeTagsFromFiles(fileIds: number[], tagIds: number[]) {
    if (!fileIds.length || !tagIds.length) return
    const idSet = new Set(fileIds)
    const drop = new Set(tagIds)
    for (const tab of tabs.value.values()) {
      recordsOf(tab).forEach(file => {
        if (!idSet.has(file.id) || !file.tag_ids.some(id => drop.has(id))) return
        file.tag_ids = file.tag_ids.filter(id => !drop.has(id))
      })
    }
    queueLibraryRefresh()
  }

  /**
   * 一个标签并入了另一个：已加载的文件与各标签页的媒体库位置就地改挂过去。
   *
   * @param sourceId 被并入、随后被删除的标签
   * @param targetId 并入到的标签
   */
  function replaceTagInAllFiles(sourceId: number, targetId: number) {
    const swap = (ids: number[]) => [...new Set(ids.map(id => (id === sourceId ? targetId : id)))]
    for (const tab of tabs.value.values()) {
      recordsOf(tab).forEach(file => {
        if (file.tag_ids.includes(sourceId)) file.tag_ids = swap(file.tag_ids)
      })
      const moved = (view: LibraryView) => normalizeLibraryView({
        ...view,
        valueId: view.valueId === sourceId ? targetId : view.valueId,
        conds: swap(view.conds),
      })
      const view = tab.library
      if (view.valueId === sourceId || view.conds.includes(sourceId)) tab.library = moved(view)
      tab.libraryBack.forEach(entry => { entry.view = moved(entry.view) })
    }
  }

  /**
   * 一批标签并入了别的标签：各标签页的标签过滤条件、媒体库位置的附加条件里
   * 指向它们的 id 改指到并入的目标。
   *
   * 手里的文件记录也改过去：调用方随后的重载只换掉列出来的，被筛选挡住的选中项不会更新。
   *
   * @param pairs 每项为 [被并入的标签 id, 并入到的标签 id]
   */
  function remapMergedTags(pairs: [number, number][]) {
    if (!pairs.length) return
    const target = new Map(pairs)
    const swap = (ids: number[]) => [...new Set(ids.map(id => target.get(id) ?? id))]
    for (const tab of tabs.value.values()) {
      recordsOf(tab).forEach(file => {
        if (file.tag_ids.some(id => target.has(id))) file.tag_ids = swap(file.tag_ids)
      })
      const tags = tab.searchQuery.tags
      if (tags?.some(id => target.has(id))) tab.searchQuery = { ...tab.searchQuery, tags: swap(tags) }
      const view = tab.library
      if (view.conds.some(id => target.has(id))) {
        tab.library = normalizeLibraryView({ ...view, conds: swap(view.conds) })
      }
      tab.libraryBack.forEach(entry => {
        entry.view = normalizeLibraryView({ ...entry.view, conds: swap(entry.view.conds) })
      })
    }
  }

  /**
   * 一批标签被删除了：各标签页已加载的文件、已选记录和标签过滤条件里指向它们的 id 一次去掉。
   *
   * 一趟遍历处理整个 id 集合，被删的标签成百上千时也只扫一遍文件。
   * 过滤条件被改动的后台标签页标记过期，切过去时再加载；当前标签页的交给调用方重载。
   * 媒体库视角的标签页不在这里处理位置：调用方等标签树到位后调 queueLibraryRefresh，
   * 重载时由 reconcileLibraryView 把指向已删除标签的位置收回来。
   *
   * @param tagIds 被删除的标签 id
   * @returns 当前标签页的标签过滤条件被改动时为它的 id，否则为 null
   */
  function purgeDeletedTags(tagIds: Iterable<number>): string | null {
    const gone = new Set(tagIds)
    if (!gone.size) return null
    let staleActiveTabId: string | null = null
    for (const tab of tabs.value.values()) {
      recordsOf(tab).forEach(file => {
        if (file.tag_ids.some(id => gone.has(id))) file.tag_ids = file.tag_ids.filter(id => !gone.has(id))
      })
      const tags = tab.searchQuery.tags
      if (!tags?.some(id => gone.has(id))) continue
      tab.searchQuery = { ...tab.searchQuery, tags: tags.filter(id => !gone.has(id)) }
      // 媒体库视角不用标签面板的过滤条件，它的重载由 queueLibraryRefresh 负责
      if (tab.browseMode === 'library') continue
      if (tab.id === activeTabId.value) staleActiveTabId = tab.id
      else tab.dirty = true
    }
    return staleActiveTabId
  }

  function removeFile(fileId: number) {
    for (const tab of tabs.value.values()) {
      tab.libraryBack.forEach(entry => entry.selected.delete(fileId))
      const index = tab.files.findIndex(f => f.id === fileId)
      if (index === -1 && !tab.selectedRecords.has(fileId)) continue
      if (index !== -1) tab.files.splice(index, 1)
      unsortedKept.get(tab.id)?.delete(fileId)
      tab.selectedIds.delete(fileId)
      tab.selectedRecords.delete(fileId)
      if (tab.activeId === fileId) {
        tab.activeId = _firstSelectedId(tab)
      }
      // 只是被筛选挡住的选中项（列表已全部加载却没有它）不在总数里
      if (index !== -1 || tab.hasMore) tab.totalCount--
    }
  }

  function removeBatchFiles(fileIds: number[]) {
    fileIds.forEach(fileId => {
      removeFile(fileId)
    })
  }

  /**
   * 目录被删掉之后，把各标签页手里属于它的文件一并去掉，包括被筛选挡住的选中项。
   *
   * @param dir 被删除的目录
   */
  function removeFilesWithin(dir: string) {
    const gone = new Set<number>()
    for (const tab of tabs.value.values()) {
      recordsOf(tab).forEach(file => { if (isPathWithin(file.path, dir)) gone.add(file.id) })
    }
    removeBatchFiles([...gone])
  }

  // 扫描状态操作
  function startScanning() {
    isScanning.value = true
    scanProgress.value = 0
    scanCount.value = 0
    scanTotal.value = 0
    scanCurrentFile.value = ''
  }

  function updateScanProgress(count: number, total: number, percentage: number, currentFile?: string) {
    scanCount.value = count
    scanTotal.value = total
    scanProgress.value = percentage
    if (currentFile) {
      scanCurrentFile.value = currentFile
    }
  }

  function completeScanning() {
    isScanning.value = false
    scanProgress.value = 100
    scanCurrentFile.value = ''
  }

  function resetScanning() {
    isScanning.value = false
    scanProgress.value = 0
    scanCount.value = 0
    scanTotal.value = 0
    scanCurrentFile.value = ''
  }

  return {
    // 标签页
    invalidateRequests,
    tabs,
    tabOrder,
    activeTabId,
    activeTab,
    tabList,
    getTab,
    isSwitchingTab,
    switchTab,
    addTab,
    closeTab,
    ensureTabLoaded,
    closeWorkspaceTabs,
    pruneInvalidTabs,
    setTabWorkspace,
    setTabPinned,
    renameTab,
    moveTab,
    tabLimitHits,
    divertPinnedTab,
    pinnedTabStays,
    followAppWorkspace,
    markTabsDirty,
    refreshChangedPaths,
    refreshDirtyActiveTab,
    registerScrollHooks,
    locateSelection,
    captureTabScroll,
    // 按标签页隔离的字段（代理）
    files,
    selectedIds,
    activeId,
    renamingFileId,
    searchQuery,
    totalCount,
    hasMore,
    isLoading,
    browseMode,
    currentFolderPath,
    childDirs,
    // 全局视图偏好
    viewMode,
    gridItemSize,
    sortBy,
    sortDesc,
    selectedFiles,
    activeFile,
    selectedCount,
    hiddenSelectedCount,
    locatableSelectedCount,
    hasSelection,
    activeFolder,
    hasDetailTarget,
    isAllSelected,
    isScanning,
    scanProgress,
    scanCount,
    scanTotal,
    scanCurrentFile,
    search,
    loadMore,
    loadFolderContents,
    loadMoreFolderContents,
    tryLoadMore,
    rememberFolder,
    getRememberedFolder,
    getTabFolder,
    forgetWorkspaceFolder,
    selectFile,
    selectRange,
    selectAll,
    clearSelection,
    selectFolder,
    patchChildDirCover,
    toggleViewMode,
    setViewMode,
    setGridItemSize,
    toggleBrowseMode,
    setBrowseMode,
    setSortBy,
    setSort,
    reloadCurrentView,
    filterByTags,
    // 媒体库模式
    currentLibrary,
    libraryOf,
    tagRootOf,
    libraryScopeOf,
    setLibraryView,
    openLibrary,
    leaveLibrary,
    revealFileInWorkspace,
    applyLibraryTag,
    libraryBackOf,
    libraryBackTab,
    goBackLibrary,
    stepBackLibraryView,
    leaveLibraryWallForSearch,
    clearLibraryFilters,
    pickRandomLibraryFile,
    selectExternalFile,
    queueLibraryRefresh,
    applyMediaMeta,
    updateFileRecords,
    updateFileMediaInfo,
    updateFileTags,
    updateBatchFileTags,
    addTagsToFile,
    addTagsToFiles,
    removeTagFromAllFiles,
    removeTagFromFiles,
    removeTagsFromFiles,
    replaceTagInAllFiles,
    remapMergedTags,
    purgeDeletedTags,
    removeFile,
    removeBatchFiles,
    removeFilesWithin,
    startScanning,
    updateScanProgress,
    completeScanning,
    resetScanning,
  }
})
