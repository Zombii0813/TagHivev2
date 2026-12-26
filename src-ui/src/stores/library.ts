// 媒体库 store。
//
// 媒体库是标签的一种浏览视图：一组范围目录（可以分属不同的工作区）、一组有序的
// 浏览维度、一种卡片样式。媒体库不属于任何工作区，侧栏里只有一份清单。
// 这里只管三样东西：媒体库清单、取值墙与计数（含交叉筛选条的收窄结果）的缓存、
// 以及从标签树推出来的维度与取值。
// 浏览标签页停在媒体库的哪个位置由 fileStore 的 TabState 负责。

import { computed, ref } from 'vue'
import type { ComputedRef, Ref } from 'vue'
import { defineStore } from 'pinia'
import type {
  AssignValuesResult,
  FacetCountScope,
  FacetWall,
  LibraryDeleteResult,
  LibraryFacetCounts,
  LibrarySummary,
  LibraryView,
  MediaLibrary,
  MediaLibraryCreate,
  MediaLibraryUpdate,
  Tag,
} from '../types'
import { libraryApi } from '../api/library'
import { tagApi } from '../api/tags'
import type { FacetTidyResult } from '../api/tags'
import { isBelowFacet, isFacetTag, useTagStore } from './tags'
import { useFileStore } from './files'
import type { TabState } from './browserTabs'
import { buildCrossFilterScopes } from '../utils/crossFilter'

/**
 * 一个标签在某个媒体库里的身份。
 *
 * valueId 为空表示它就是维度本身；否则它是这个取值，或这个取值的后代。
 */
export interface TagPlace {
  facetId: number
  valueId: number | null
}

const NO_PLACES: Map<number, TagPlace> = new Map()

/** 交叉筛选条的收窄结果最多留几份（按「库 + 各组条件」各一份），超出丢最早写入的 */
const FACET_COUNTS_KEEP = 24

/**
 * 按「缓存代数」取数的小工具。
 *
 * 同一代里取过就直接用缓存，正在取就等那一次，换代后重新请求。
 * 过期的旧值不清掉：调用方先照旧显示，新值到了再替换，界面不会闪一下空白。
 *
 * @param revision 缓存代数，变化即表示之前取到的值都过期了
 * @param read 读缓存
 * @param write 写缓存
 */
function createRevisionCache<V>(
  revision: Ref<number>,
  read: (key: string) => V | undefined,
  write: (key: string, value: V) => void
) {
  // 在途请求：键 → 发起时的代数与 Promise
  const inflight = new Map<string, { revision: number; promise: Promise<V> }>()
  // 键 → 缓存里那份值是在哪一代取到的
  const fetchedAt = new Map<string, number>()

  function load(key: string, fetcher: () => Promise<V>, force = false): Promise<V> {
    const current = revision.value
    if (!force) {
      const cached = read(key)
      if (cached !== undefined && fetchedAt.get(key) === current) return Promise.resolve(cached)
      const pending = inflight.get(key)
      if (pending && pending.revision === current) return pending.promise
    }
    const promise: Promise<V> = fetcher().then(
      value => {
        // 只认最后发起的那次请求：慢的旧响应不能盖掉新的
        if (inflight.get(key)?.promise === promise) {
          inflight.delete(key)
          write(key, value)
          fetchedAt.set(key, current)
        }
        return value
      },
      error => {
        if (inflight.get(key)?.promise === promise) inflight.delete(key)
        throw error
      }
    )
    inflight.set(key, { revision: current, promise })
    return promise
  }

  /** 忘掉一批键（对应的数据由调用方自己删） */
  function forget(match: (key: string) => boolean) {
    for (const key of [...fetchedAt.keys()]) if (match(key)) fetchedAt.delete(key)
    for (const key of [...inflight.keys()]) if (match(key)) inflight.delete(key)
  }

  /**
   * 只忘掉一个键「在这一代取到过」的记号，不动它在途的请求。
   *
   * 调用方自己淘汰了数据时用：之后别的途径又往这个键写了东西（例如失败时的空占位），
   * 也不会被当成这一代已取到的结果。
   */
  function expire(key: string) {
    fetchedAt.delete(key)
  }

  return { load, forget, expire }
}

export const useLibraryStore = defineStore('library', () => {
  /**
   * 全部媒体库，按侧栏顺序。
   * null 表示还没加载过，空数组表示加载过但没有库。
   */
  const libraries = ref<MediaLibrary[] | null>(null)
  /** `${媒体库 id}:${维度 id}` → 取值墙 */
  const walls = ref<Record<string, FacetWall>>({})
  /** 媒体库 id → 不带任何条件的计数（维度条上的数字、取值页头的总数用） */
  const overviews = ref<Record<string, LibrarySummary>>({})
  /** 缓存代数：标签或文件有变化时加一，之前取到的墙与计数都算过期 */
  const revision = ref(0)

  const wallCache = createRevisionCache<FacetWall>(
    revision,
    key => walls.value[key],
    (key, value) => { walls.value = { ...walls.value, [key]: value } }
  )
  const overviewCache = createRevisionCache<LibrarySummary>(
    revision,
    key => overviews.value[key],
    (key, value) => { overviews.value = { ...overviews.value, [key]: value } }
  )

  /** `${媒体库 id}:${各组条件}` → 交叉筛选条各行在收窄条件下仍有内容的取值 */
  const facetCounts = ref<Record<string, LibraryFacetCounts>>({})
  /** 媒体库 id → 新条件的结果还在路上时先照哪一份显示：最近一次「正要它、它也到了」的那一份的键 */
  const facetCountsShown = ref<Record<number, string>>({})
  // 媒体库 id → 最后一次要的键：晚到的旧响应不改「先照哪一份显示」
  const facetCountsWanted = new Map<number, string>()

  /**
   * 记下一份收窄结果，只留最近写入的若干份。
   *
   * 超出时从最早写入的丢起，但不丢正在用的：各库最后一次要的那一份、和回退显示指着的那一份
   * （命中缓存的键不会重写，位置一直停在第一次写入处，别的键晚到的响应不能把它挤掉）。
   * 被丢掉的键不调 forget：forget 会连在途请求一起忘掉，别的键正在路上的响应就落不了地；
   * 只清「这一代取到过」的记号，之后这个键再有数据（例如失败时的空占位）也会重新请求。
   */
  function storeFacetCounts(key: string, value: LibraryFacetCounts) {
    const others = Object.entries(facetCounts.value).filter(([k]) => k !== key)
    const held = new Set([...facetCountsWanted.values(), ...Object.values(facetCountsShown.value)])
    const excess = Math.max(0, others.length - (FACET_COUNTS_KEEP - 1))
    const dropped = new Set(others.map(([k]) => k).filter(k => !held.has(k)).slice(0, excess))
    for (const k of dropped) facetCountsCache.expire(k)
    facetCounts.value = Object.fromEntries([...others.filter(([k]) => !dropped.has(k)), [key, value]])
  }

  const facetCountsCache = createRevisionCache<LibraryFacetCounts>(
    revision,
    key => facetCounts.value[key],
    storeFacetCounts
  )

  // ── 媒体库清单 ──

  /** 全部媒体库；还没加载过时为空数组（用 isLoaded 区分「没加载」与「没有库」） */
  const allLibraries = computed<MediaLibrary[]>(() => libraries.value ?? [])

  /** 媒体库清单是否已经加载过 */
  function isLoaded(): boolean {
    return libraries.value !== null
  }

  /** 按 id 取媒体库 */
  function libraryById(id: number | null | undefined): MediaLibrary | undefined {
    if (id == null) return undefined
    return allLibraries.value.find(item => item.id === id)
  }

  /** 按侧栏顺序排好的新清单 */
  function sorted(list: MediaLibrary[]): MediaLibrary[] {
    return [...list].sort((a, b) => a.position - b.position || a.id - b.id)
  }

  // 在途的清单请求：同一时刻只发一次
  let libraryLoad: Promise<MediaLibrary[]> | null = null

  /**
   * 加载媒体库清单。
   *
   * @param force 为真时忽略缓存重新请求
   * @returns 媒体库清单；请求失败时抛出，缓存保持原样
   */
  function loadLibraries(force = false): Promise<MediaLibrary[]> {
    if (!force) {
      if (libraries.value) return Promise.resolve(libraries.value)
      if (libraryLoad) return libraryLoad
    }
    const promise: Promise<MediaLibrary[]> = libraryApi.list().then(
      list => {
        // 强制重载时可能还有更早的请求在路上：只认最后发起的那次
        if (libraryLoad === promise) {
          libraryLoad = null
          libraries.value = sorted(list)
        }
        return libraries.value ?? list
      },
      error => {
        if (libraryLoad === promise) libraryLoad = null
        throw error
      }
    )
    libraryLoad = promise
    return promise
  }

  // 最近一次 refreshLibraries 的序号：接连来了几次时，只由最后发起的那次决定要不要重载
  let refreshSeq = 0

  /**
   * 库清单在别处变了（范围目录随目录的移动、删除被后端改写）：重新取清单；
   * 清单确实变了，停在媒体库里的标签页才按新的范围重载，墙与计数随之过期。
   *
   * 清单还没取到时什么都不做：首次加载（在途的或以后的）自然拿到最新的，
   * 这里不去顶掉它，等着它的 reloadLibraryView 要在它落地时看到清单到位。
   * 请求失败时保持原样，只记日志。
   */
  async function refreshLibraries(): Promise<void> {
    if (libraries.value === null) return
    const seq = ++refreshSeq
    const before = JSON.stringify(libraries.value)
    try {
      await loadLibraries(true)
    } catch (error) {
      console.error('Failed to refresh media libraries:', error)
      return
    }
    // 等待期间又来了一次：清单只认后发起的那次请求，比较与重载也交给它，免得重载两遍
    if (seq !== refreshSeq) return
    if (JSON.stringify(libraries.value) !== before) useFileStore().queueLibraryRefresh()
  }

  /**
   * 新建媒体库。
   *
   * @param body 新建参数
   * @returns 新建的媒体库
   */
  async function createLibrary(body: MediaLibraryCreate): Promise<MediaLibrary> {
    const library = await libraryApi.create(body)
    if (libraries.value) {
      libraries.value = sorted([...libraries.value, library])
    } else {
      await loadLibraries(true)
    }
    return library
  }

  /**
   * 修改媒体库。
   *
   * 范围目录、收录类型、维度都可能变，这个库的墙与计数随之过期，
   * 停在这个库里的浏览标签页会按新的设置重载。
   *
   * @param id 媒体库 id
   * @param body 只含要修改的字段
   * @returns 修改后的媒体库
   */
  async function updateLibrary(id: number, body: MediaLibraryUpdate): Promise<MediaLibrary> {
    const library = await libraryApi.update(id, body)
    if (libraries.value) {
      libraries.value = sorted(libraries.value.map(item => (item.id === id ? library : item)))
    }
    useFileStore().queueLibraryRefresh()
    return library
  }

  /** 只清这个库的清单项与它的墙、计数缓存（库已经不在了，这些缓存不会再被用到） */
  function dropLibraryLocally(id: number) {
    if (libraries.value) libraries.value = libraries.value.filter(item => item.id !== id)
    const mine = (cacheKey: string) => cacheKey === String(id) || cacheKey.startsWith(`${id}:`)
    walls.value = Object.fromEntries(Object.entries(walls.value).filter(([cacheKey]) => !mine(cacheKey)))
    overviews.value = Object.fromEntries(Object.entries(overviews.value).filter(([cacheKey]) => !mine(cacheKey)))
    facetCounts.value = Object.fromEntries(Object.entries(facetCounts.value).filter(([cacheKey]) => !mine(cacheKey)))
    wallCache.forget(mine)
    overviewCache.forget(mine)
    facetCountsCache.forget(mine)
    facetCountsShown.value = Object.fromEntries(
      Object.entries(facetCountsShown.value).filter(([libraryId]) => libraryId !== String(id))
    )
    facetCountsWanted.delete(id)
    placeIndexes.delete(id)
  }

  /**
   * 删除媒体库。由后端在同一事务里：只有这个库在用的维度连同它们下面的全部标签一并删除；
   * 与其他媒体库共用的维度保留，只移除这个库范围里（且不在其他在用库范围里）的文件关联，
   * 因此被清空的共用取值也会删除。文件本身不动。
   *
   * 删了标签时的善后与批量删除标签一致：先把被删标签从各标签页已加载的文件与过滤条件里去掉，
   * 再重取标签树，标签树到位后让停在媒体库里的标签页按新的标签树收回位置。
   * 有文件失去了关联（unlinked_files > 0）时，标签计数变了，同样重取标签树；
   * 不知道是已加载的哪些文件丢了共用取值，就让其余标签页过期，当前标签页重载。
   *
   * 接口返回 404 时视为库已经不在了（别的窗口删的，或超时后自动重发的那一次）：
   * 不知道当时连带删了哪些标签，就重取库清单与标签树、重载视图，不抛错。
   * 其他错误照常抛出，本地状态不变。
   *
   * @param id 媒体库 id
   * @returns 后端实际删除的维度与标签、失去关联的文件数；404 时都为空
   */
  async function removeLibrary(id: number): Promise<LibraryDeleteResult> {
    let result: LibraryDeleteResult
    try {
      result = await libraryApi.remove(id)
    } catch (error) {
      if ((error as { response?: { status?: number } })?.response?.status !== 404) throw error
      dropLibraryLocally(id)
      await resyncAfterUnknownDeletion()
      return { success: true, deleted_facet_ids: [], deleted_tag_ids: [], unlinked_files: 0 }
    }

    dropLibraryLocally(id)
    const fileStore = useFileStore()
    const unlinked = result.unlinked_files ?? 0
    if (!result.deleted_tag_ids.length && unlinked <= 0) {
      fileStore.queueLibraryRefresh()
      return result
    }

    const tagStore = useTagStore()
    const staleTabId = fileStore.purgeDeletedTags(result.deleted_tag_ids)
    for (const tagId of result.deleted_tag_ids) tagStore.selectedTagIds.delete(tagId)
    await tagStore.reloadTags()
    // 标签树到位后再收：墙与计数过期，停在媒体库里的标签页据此把指向已删除标签的位置收回来
    fileStore.queueLibraryRefresh()
    if (unlinked > 0) {
      // 已加载的文件里哪些丢了共用维度下的取值说不清：其余标签页过期，切过去时再加载；
      // 当前标签页在媒体库里时由上面的 queueLibraryRefresh 重载，否则这里立即重载
      fileStore.markTabsDirty(fileStore.activeTabId)
      if (fileStore.activeTab.browseMode !== 'library') await fileStore.reloadCurrentView()
    } else if (staleTabId) {
      await fileStore.reloadCurrentView(staleTabId)
    }
    return result
  }

  /**
   * 删除结果不明时的整体刷新：库清单与标签树都重取，墙与计数过期，
   * 当前标签页立即重载，其余标签页标记过期。每一步自己接住异常，只记日志。
   */
  async function resyncAfterUnknownDeletion(): Promise<void> {
    const fileStore = useFileStore()
    try {
      await loadLibraries(true)
    } catch (error) {
      console.error('Failed to reload media libraries:', error)
    }
    const tagStore = useTagStore()
    // 不知道当时删了哪些标签。删媒体库只会带走维度子树里的标签，它们是全局标签，任何一棵标签树里都有：
    // 重取前属于维度子树、重取后不见了的就是被删的。不能拿「不在当前标签树里」来判断——
    // 工作区视角的标签树里没有别的工作区的标签
    const before = tagStore.tagMap
    const facetTagIds = new Set<number>()
    for (const tab of fileStore.tabList) {
      for (const tagId of tab.searchQuery.tags ?? []) {
        const tag = before.get(tagId)
        if (isFacetTag(tag) || isBelowFacet(tag, before)) facetTagIds.add(tagId)
      }
    }
    await tagStore.reloadTags()
    // 不去掉的话标签页会带着一个看不见的条件把文件筛空；标签树没取到时 tagMap 还是旧的，这里什么都不去掉
    fileStore.purgeDeletedTags([...facetTagIds].filter(tagId => !tagStore.tagMap.has(tagId)))
    invalidate()
    fileStore.markTabsDirty(fileStore.activeTabId)
    try {
      await fileStore.reloadCurrentView()
    } catch (error) {
      console.error('Failed to reload the current view:', error)
    }
  }

  /**
   * 用到某个维度的媒体库。
   *
   * @param facetId 维度标签 id
   * @returns 维度列表里有它的媒体库，按侧栏顺序
   */
  function librariesUsingFacet(facetId: number): MediaLibrary[] {
    return allLibraries.value.filter(library => library.facet_ids.includes(facetId))
  }

  // ── 取值墙与计数 ──

  const wallKey = (libraryId: number, facetId: number) => `${libraryId}:${facetId}`

  /** 已缓存的取值墙（可能是过期的旧数据，先显示着） */
  function wallOf(libraryId: number, facetId: number): FacetWall | undefined {
    return walls.value[wallKey(libraryId, facetId)]
  }

  /**
   * 加载取值墙：一个维度下有内容的全部取值及各自的条目数。
   *
   * @param libraryId 媒体库 id
   * @param facetId 维度标签 id
   * @param force 为真时忽略缓存重新请求
   */
  function loadWall(libraryId: number, facetId: number, force = false): Promise<FacetWall> {
    return wallCache.load(wallKey(libraryId, facetId), () => libraryApi.wall(libraryId, facetId), force)
  }

  /** 已缓存的整库计数（可能是过期的旧数据） */
  function overviewOf(libraryId: number | null | undefined): LibrarySummary | undefined {
    return libraryId == null ? undefined : overviews.value[String(libraryId)]
  }

  /**
   * 加载整库计数：不带任何条件时的条目总数、未整理数、各维度各取值的条目数。
   *
   * @param libraryId 媒体库 id
   * @param force 为真时忽略缓存重新请求
   */
  function loadOverview(libraryId: number, force = false): Promise<LibrarySummary> {
    return overviewCache.load(String(libraryId), () => libraryApi.summary(libraryId, {}), force)
  }

  /**
   * 把媒体库位置里的条件展开成查询用的标签组。
   *
   * 取值与每个附加条件各成一组，组与组之间是「且」；
   * 一组内部是「这个标签或它的任意后代」。
   *
   * @param view 媒体库位置
   * @returns 标签组；没有条件时为空数组
   */
  function tagGroupsOf(view: LibraryView): number[][] {
    return expandConds([view.valueId, ...view.conds].filter((id): id is number => id !== null))
  }

  /** 每个条件各成一组：这个标签或它的任意后代 */
  function expandConds(ids: readonly number[]): number[][] {
    const tagStore = useTagStore()
    return ids.map(id => [id, ...tagStore.getDescendantIds(id)])
  }

  // ── 交叉筛选条的收窄 ──

  /**
   * 交叉筛选条各行要按哪组条件收窄：每组是「这些维度按这组条件统计」。
   *
   * 取值页所在的取值收窄每一行，附加条件只收窄别的维度（见 crossFilterNarrowing）；
   * 条件的归属与芯片摆在哪一行用的是同一份 placesOf 索引，展开方式与文件列表的查询相同。
   *
   * @param library 媒体库
   * @param view 标签页在库里的位置
   * @returns 各组；没有任何行需要收窄（没有条件、未整理清单、取值墙）时为空数组
   */
  function crossScopesOf(library: MediaLibrary, view: LibraryView): FacetCountScope[] {
    if (view.unsorted) return []
    return buildCrossFilterScopes({ facets: facetsOf(library), places: placesOf(library), view })
      .map(scope => ({ facet_ids: scope.facetIds, tag_groups: expandConds(scope.conds) }))
  }

  /** 收窄结果的缓存键：库与各组条件 */
  function facetCountsKey(libraryId: number, scopes: FacetCountScope[]): string {
    return `${libraryId}:${JSON.stringify(scopes)}`
  }

  /**
   * 已缓存的收窄结果（可能是过期的旧数据）。
   *
   * 这组条件的结果还没到时，先照这个库最近一次「正要它、它也到了」的那一份显示，
   * 免得各行先全列再缩回去；一份都没有时为空，各行照旧全列。
   *
   * @param libraryId 媒体库 id
   * @param scopes crossScopesOf 的结果
   * @returns 收窄结果；不需要收窄或还没有任何一份时为 undefined
   */
  function facetCountsOf(libraryId: number, scopes: FacetCountScope[]): LibraryFacetCounts | undefined {
    if (!scopes.length) return undefined
    return facetCounts.value[facetCountsKey(libraryId, scopes)]
      ?? facetCounts.value[facetCountsShown.value[libraryId] ?? '']
  }

  /**
   * 加载收窄结果：各维度在各自的收窄条件下仍有内容的取值。
   *
   * 结果只写自己的键，慢的旧响应盖不掉新条件的结果。请求失败且这个键没有旧数据时
   * 记一份空结果（各行全列）再抛出，不让别的条件的结果一直挂在这组条件上。
   *
   * @param libraryId 媒体库 id
   * @param scopes crossScopesOf 的结果；为空时不请求
   * @param force 为真时忽略缓存重新请求
   */
  function loadFacetCounts(libraryId: number, scopes: FacetCountScope[], force = false): Promise<LibraryFacetCounts> {
    if (!scopes.length) return Promise.resolve({ facets: {} })
    const key = facetCountsKey(libraryId, scopes)
    facetCountsWanted.set(libraryId, key)
    // 只在「它仍是最后一次要的键、数据也在」时才把它定为回退显示的那一份
    const show = () => {
      if (facetCountsWanted.get(libraryId) !== key || !(key in facetCounts.value)) return
      if (facetCountsShown.value[libraryId] !== key) {
        facetCountsShown.value = { ...facetCountsShown.value, [libraryId]: key }
      }
    }
    show() // 这一份已有（哪怕过期）：眼前显示的就是它
    return facetCountsCache.load(key, () => libraryApi.facetCounts(libraryId, { scopes }), force).then(
      value => { show(); return value },
      error => {
        // 取不到又没有旧的：记一份空结果，这组条件下各行照旧全列，不拿别的条件的结果一直收窄着。
        // 没经过缓存的 write，下次用到时仍会重新请求。库在等待期间被删掉了（没有「最后一次要的键」）就不记
        if (facetCountsWanted.has(libraryId) && !(key in facetCounts.value)) storeFacetCounts(key, { facets: {} })
        throw error
      }
    )
  }

  /** 标签或文件有变化：之前取到的墙与计数都算过期，下次用到时重新请求 */
  function invalidate() {
    revision.value += 1
  }

  /**
   * 按名字给一批文件加上某个维度的取值：维度下已有同名取值就复用，没有就新建。
   *
   * 成功后先重新取标签树（可能多了新取值），再就地给已加载的文件补上标签，
   * 墙与计数随之过期。不可交叉的维度一次只能给一个名字，后端替换掉文件在该维度下
   * 原有的取值，被替换的标签同样从已加载的文件上去掉。失败时什么都不改，异常交给调用方显示。
   *
   * @param fileIds 目标文件 id：调用方在打开选择器时固定下来的快照，等待期间选择变了也不受影响
   * @param facetId 维度标签 id
   * @param names 取值名字
   * @returns 本次用到的取值标签、实际处理的文件数，以及被替换掉的标签与文件数
   */
  async function assignValues(fileIds: number[], facetId: number, names: string[]): Promise<AssignValuesResult> {
    const targets = [...fileIds]
    const result = await libraryApi.assignValues({ file_ids: targets, facet_id: facetId, names })
    await useTagStore().reloadTags()
    const fileStore = useFileStore()
    fileStore.addTagsToFiles(targets, result.tags.map(tag => tag.id))
    // 不可交叉维度里被替换掉的旧取值要从已加载的文件上去掉
    if (result.removed_tag_ids?.length) fileStore.removeTagsFromFiles(targets, result.removed_tag_ids)
    invalidate()
    return result
  }

  /**
   * 一次性整理不合维度规则的历史数据（直接挂在维度上的文件关联、取值下面的子标签）。
   *
   * 接口成功后一律刷新，不看返回的数字：请求超时会自动重发一次，重发的那次可能返回全 0，
   * 而数据已经被第一次改掉了。过滤条件与库位置里已并入的标签改指到取值，标签树重取，
   * 墙与计数过期，当前标签页立即重载，其余标签页标记过期。
   * 不重取库清单：整理不改库的维度列表。接口之后的几步都自己接住异常，
   * 所以这里抛出的只可能是整理接口本身的失败，那时什么都没改，异常交给调用方显示。
   *
   * @returns 后端的整理结果
   */
  async function tidyFacets(): Promise<FacetTidyResult> {
    const result = await tagApi.tidyFacets()
    const fileStore = useFileStore()
    fileStore.remapMergedTags(result.merged)
    await useTagStore().reloadTags()
    invalidate()
    fileStore.markTabsDirty(fileStore.activeTabId)
    await fileStore.reloadCurrentView()
    return result
  }

  // ── 从标签树推出维度与取值 ──

  /** 父标签 id → 直接子标签。取值墙、选择器、交叉筛选条都按维度取取值，建一次索引 */
  const childrenByParent = computed(() => {
    const map = new Map<number, Tag[]>()
    for (const tag of useTagStore().tags) {
      if (tag.parent_id == null) continue
      const list = map.get(tag.parent_id)
      if (list) list.push(tag)
      else map.set(tag.parent_id, [tag])
    }
    return map
  })

  /**
   * 媒体库的维度标签，按维度条上的顺序。
   *
   * 库列表是缓存，可能比标签树旧：标签已被删除、或已被取消维度的，都跳过。
   */
  function facetsOf(library: MediaLibrary | null | undefined): Tag[] {
    if (!library) return []
    const tagMap = useTagStore().tagMap
    return library.facet_ids
      .map(id => tagMap.get(id))
      .filter((tag): tag is Tag => !!tag && !!tag.facet_kind && tag.parent_id == null)
  }

  /** 维度的全部取值（它的直接子标签） */
  function valuesOf(facetId: number): Tag[] {
    return childrenByParent.value.get(facetId) ?? []
  }

  // 媒体库 id → 「标签 id → 它在这个库里的身份」。卡片、详情栏、交叉筛选条都要
  // 反复问「这个标签属于哪个维度的哪个取值」，每个库建一份索引，标签树或库变了才重算
  const placeIndexes = new Map<number, ComputedRef<Map<number, TagPlace>>>()

  function buildPlaces(library: MediaLibrary | undefined): Map<number, TagPlace> {
    const places = new Map<number, TagPlace>()
    if (!library) return places
    const children = childrenByParent.value
    const facets = facetsOf(library)
    for (const facet of facets) places.set(facet.id, { facetId: facet.id, valueId: null })
    for (const facet of facets) {
      for (const value of children.get(facet.id) ?? []) {
        const place: TagPlace = { facetId: facet.id, valueId: value.id }
        // 取值的后代都算在这个取值名下
        const stack = [value.id]
        while (stack.length) {
          const current = stack.pop()!
          if (places.has(current)) continue
          places.set(current, place)
          for (const child of children.get(current) ?? []) stack.push(child.id)
        }
      }
    }
    return places
  }

  /**
   * 媒体库里每个相关标签的身份索引。
   *
   * @param library 媒体库
   * @returns 标签 id → 身份；与这个库的维度无关的标签不在其中
   */
  function placesOf(library: MediaLibrary | null | undefined): Map<number, TagPlace> {
    if (!library) return NO_PLACES
    let index = placeIndexes.get(library.id)
    if (!index) {
      const id = library.id
      index = computed(() => buildPlaces(libraryById(id)))
      placeIndexes.set(id, index)
    }
    return index.value
  }

  /**
   * 判断一个标签在媒体库里的身份。
   *
   * @param library 媒体库
   * @param tagId 标签 id
   * @returns 维度本身为 `{ facetId, valueId: null }`；某个取值或它的后代为
   *   `{ facetId, valueId: 所属取值 }`；与这个库的维度无关的标签为 null
   */
  function locateTag(library: MediaLibrary, tagId: number): TagPlace | null {
    return placesOf(library).get(tagId) ?? null
  }

  /**
   * 一个文件在媒体库的某个维度下有哪些取值。
   *
   * 文件挂的是取值的后代标签时，算在所属的取值名下。
   *
   * @param library 媒体库
   * @param tagIds 文件的标签 id
   * @param facetId 维度标签 id
   * @returns 取值标签，按文件标签的顺序，不重复
   */
  function fileValuesOf(library: MediaLibrary, tagIds: number[], facetId: number): Tag[] {
    const places = placesOf(library)
    const tagMap = useTagStore().tagMap
    const seen = new Set<number>()
    const values: Tag[] = []
    for (const id of tagIds) {
      const place = places.get(id)
      if (!place || place.facetId !== facetId || place.valueId === null || seen.has(place.valueId)) continue
      seen.add(place.valueId)
      const tag = tagMap.get(place.valueId)
      if (tag) values.push(tag)
    }
    return values
  }

  /**
   * 一个文件在媒体库里还缺哪些维度。
   *
   * @param library 媒体库
   * @param tagIds 文件的标签 id
   * @returns 缺少取值的维度标签，按维度条上的顺序
   */
  function missingFacetsOf(library: MediaLibrary, tagIds: number[]): Tag[] {
    const places = placesOf(library)
    const present = new Set<number>()
    for (const id of tagIds) {
      const place = places.get(id)
      if (place && place.valueId !== null) present.add(place.facetId)
    }
    return facetsOf(library).filter(facet => !present.has(facet.id))
  }

  /**
   * 文件是否仍缺未整理清单所查的维度，即按清单的口径它还该不该列在清单里。
   *
   * 未整理清单按维度看时只查缺这个维度的条目，补上了这个维度就算整理好了，
   * 哪怕它还缺别的维度；不按维度看时缺任何一个维度都算。
   *
   * @param library 媒体库
   * @param view 标签页在库里的位置（unsorted 为真时才有意义）
   * @param tagIds 文件的标签 id
   * @returns 仍缺清单所查的维度时为真
   */
  function isStillUnsorted(library: MediaLibrary, view: LibraryView, tagIds: number[]): boolean {
    const missing = missingFacetsOf(library, tagIds)
    if (view.facetId !== null) return missing.some(facet => facet.id === view.facetId)
    return missing.length > 0
  }

  // ── 媒体库设置弹窗 ──
  //
  // 弹窗只挂一份（在 MainLayout 里），侧栏、空状态里的按钮都通过这里打开它。

  /** 弹窗状态；libraryId 为空表示新建媒体库 */
  const dialog = ref<{ open: boolean; libraryId: number | null }>({ open: false, libraryId: null })

  /**
   * 打开媒体库弹窗。
   *
   * @param libraryId 要设置的媒体库；不传表示新建
   */
  function openDialog(libraryId: number | null = null) {
    dialog.value = { open: true, libraryId }
  }

  function closeDialog() {
    dialog.value = { ...dialog.value, open: false }
  }

  /**
   * 媒体库模式下浏览标签页的标题：「库名」或「库名：所在位置」。
   *
   * @param tab 浏览标签页
   * @returns 标题；库列表还没到、或标签页没选库时为空串，由调用方退回默认标题
   */
  function tabTitleOf(tab: TabState): string {
    const library = libraryById(tab.library.libraryId)
    if (!library) return ''
    const view = tab.library
    const tagMap = useTagStore().tagMap
    if (view.unsorted) {
      // 按维度看未整理时带上维度名
      const facet = view.facetId !== null ? tagMap.get(view.facetId) : undefined
      return facet ? `${library.name}：未整理·${facet.name}` : `${library.name}：未整理`
    }
    const place = view.valueId !== null ? tagMap.get(view.valueId)
      : view.facetId !== null ? tagMap.get(view.facetId)
        : undefined
    return place ? `${library.name}：${place.name}` : library.name
  }

  return {
    libraries,
    allLibraries,
    walls,
    overviews,
    facetCounts,
    revision,
    isLoaded,
    libraryById,
    librariesUsingFacet,
    loadLibraries,
    refreshLibraries,
    createLibrary,
    updateLibrary,
    removeLibrary,
    wallOf,
    loadWall,
    overviewOf,
    loadOverview,
    tagGroupsOf,
    crossScopesOf,
    facetCountsKey,
    facetCountsOf,
    loadFacetCounts,
    invalidate,
    assignValues,
    tidyFacets,
    facetsOf,
    valuesOf,
    placesOf,
    locateTag,
    fileValuesOf,
    missingFacetsOf,
    isStillUnsorted,
    dialog,
    openDialog,
    closeDialog,
    tabTitleOf,
  }
})
