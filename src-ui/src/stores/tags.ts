import { ref, computed } from 'vue'
import { defineStore } from 'pinia'
import type { FacetKind, Tag } from '../types'
import { tagApi } from '../api/tags'
import type { BatchAssignResult } from '../api/tags'
import { useFileStore } from './files'

/** 旧版本把标签顺序记在浏览器里，每个工作区一份，全局视图与媒体库共用 __global__ 那份 */
const LEGACY_TAG_ORDER_PREFIX = 'taghive:tag-order:'

function buildTagFilterModeKey(root?: string | null) {
  return `taghive:tag-filter-mode:${root || '__global__'}`
}

// 用户手动展开过的维度。维度与取值是全局标签，每个工作区的树里都是同一批，所以不按工作区分
const EXPANDED_FACETS_KEY = 'taghive:tag-expanded-facets'

/** 读出记住的「手动展开过的维度」；没有记录或记录损坏时是空集 */
function readExpandedFacetIds(): Set<number> {
  try {
    const raw = localStorage.getItem(EXPANDED_FACETS_KEY)
    if (raw) {
      const parsed = JSON.parse(raw)
      if (Array.isArray(parsed)) {
        return new Set(parsed.filter((id): id is number => typeof id === 'number'))
      }
    }
  } catch (error) {
    console.warn('Failed to parse expanded facets:', error)
  }
  return new Set()
}

/** 标签过滤模式：
 * - with-descendants：选中父标签时连同所有后代标签一起作为过滤条件（默认，与历史行为一致）
 * - self-only：仅以用户实际点选的标签作为过滤条件，不展开后代
 */
export type TagFilterMode = 'with-descendants' | 'self-only'

export interface TagTreeNode {
  tag: Tag
  children: TagTreeNode[]
  depth: number
}

/**
 * 标签是不是媒体库的浏览维度（facet_kind 非空的顶级标签）。
 *
 * 维度本身不能加给文件，只能加它下面的取值；维度下只有一层取值。
 *
 * @param tag 标签
 * @returns 是维度时为真
 */
export function isFacetTag(tag: Pick<Tag, 'parent_id' | 'facet_kind'> | null | undefined): boolean {
  return !!tag && tag.parent_id == null && !!tag.facet_kind
}

/**
 * 标签是不是取值不可交叉的浏览维度：一个文件在它下面只有一个取值，新加的替换原有的。
 *
 * facet_multi 与 facet_kind 相互独立：facet_kind 管浏览外观，facet_multi 管文件关联的规则。
 * 缺省（旧数据、普通标签）一律当作可交叉。
 *
 * @param tag 标签
 * @returns 是不可交叉的维度时为真
 */
export function isExclusiveFacet(
  tag: Pick<Tag, 'parent_id' | 'facet_kind' | 'facet_multi'> | null | undefined,
): boolean {
  return isFacetTag(tag) && tag!.facet_multi === false
}

/**
 * 标签是不是某个浏览维度的取值（维度的直接子标签）。取值下面不能再有子标签。
 *
 * @param tag 标签
 * @param tagMap 全部标签，用来找父标签
 * @returns 是取值时为真
 */
export function isFacetValue(
  tag: Pick<Tag, 'parent_id'> | null | undefined,
  tagMap: ReadonlyMap<number, Tag>
): boolean {
  return !!tag && tag.parent_id != null && isFacetTag(tagMap.get(tag.parent_id))
}

/**
 * 标签是不是在某个浏览维度下面：取值，或历史数据里取值下面更深的标签。
 * 维度下只有一层，这些标签都不能再挂子标签。
 *
 * @param tag 标签
 * @param tagMap 全部标签，用来沿父标签上溯
 * @returns 某个祖先是维度时为真
 */
export function isBelowFacet(
  tag: Pick<Tag, 'parent_id'> | null | undefined,
  tagMap: ReadonlyMap<number, Tag>
): boolean {
  const visited = new Set<number>()
  let parentId = tag?.parent_id ?? null
  while (parentId != null && !visited.has(parentId)) {
    visited.add(parentId)
    const parent = tagMap.get(parentId)
    if (isFacetTag(parent)) return true
    parentId = parent?.parent_id ?? null
  }
  return false
}

/**
 * 标签是不是属于媒体库：浏览维度本身，或在某个维度下面（取值，以及历史数据里取值下面更深的标签）。
 *
 * 媒体库与工作区分开浏览：工作区视角（含全局视图）里这些标签一律不列出、不显示，
 * 只在媒体库视角里出现。
 *
 * @param tag 标签
 * @param tagMap 全部标签，用来沿父标签上溯
 * @returns 是维度或在维度下面时为真
 */
export function isLibraryTag(
  tag: Pick<Tag, 'parent_id' | 'facet_kind'> | null | undefined,
  tagMap: ReadonlyMap<number, Tag>
): boolean {
  return isFacetTag(tag) || isBelowFacet(tag, tagMap)
}

/** 将平铺的标签列表构建为树形结构（顶级 → children） */
function buildTagTree(tags: Tag[]): TagTreeNode[] {
  const map = new Map<number, TagTreeNode>()
  const roots: TagTreeNode[] = []

  for (const tag of tags) {
    map.set(tag.id, { tag, children: [], depth: 0 })
  }

  for (const tag of tags) {
    const node = map.get(tag.id)!
    if (tag.parent_id != null && map.has(tag.parent_id)) {
      const parentNode = map.get(tag.parent_id)!
      node.depth = parentNode.depth + 1
      parentNode.children.push(node)
    } else {
      roots.push(node)
    }
  }

  // 递归设置正确的 depth
  function setDepth(nodes: TagTreeNode[], depth: number) {
    for (const n of nodes) {
      n.depth = depth
      setDepth(n.children, depth + 1)
    }
  }
  setDepth(roots, 0)

  return roots
}

/**
 * 将树形结构展开为有序的平铺列表（尊重折叠状态）。
 *
 * @param nodes 标签树（顶级节点）
 * @param expandedIds 展开着的标签 id；不在其中的节点只列它自己
 * @returns 平铺后的节点
 */
export function flattenTree(nodes: TagTreeNode[], expandedIds: ReadonlySet<number>): TagTreeNode[] {
  const result: TagTreeNode[] = []
  for (const node of nodes) {
    result.push(node)
    if (node.children.length > 0 && expandedIds.has(node.tag.id)) {
      result.push(...flattenTree(node.children, expandedIds))
    }
  }
  return result
}

/**
 * 侧栏折叠后的窄列用的平铺列表：父→子→孙全部列出（窄列里没法展开，不看折叠状态），
 * 但不进维度，维度只列它自己，取值不进窄列。
 *
 * @param nodes 标签树（顶级节点）
 * @returns 平铺后的节点
 */
export function flattenWithoutFacetValues(nodes: TagTreeNode[]): TagTreeNode[] {
  const result: TagTreeNode[] = []
  for (const node of nodes) {
    result.push(node)
    if (node.children.length > 0 && !isFacetTag(node.tag)) {
      result.push(...flattenWithoutFacetValues(node.children))
    }
  }
  return result
}

/**
 * 数一个节点下面（不含自己、所有层级）满足条件的标签。
 * 维度收起来以后用来数被收在里面的选中项。
 *
 * @param node 标签树节点
 * @param predicate 标签是否算数
 * @returns 满足条件的后代个数
 */
export function countDescendants(node: TagTreeNode, predicate: (tagId: number) => boolean): number {
  let count = 0
  for (const child of node.children) {
    if (predicate(child.tag.id)) count++
    count += countDescendants(child, predicate)
  }
  return count
}

export const useTagStore = defineStore('tags', () => {
  // State
  const tags = ref<Tag[]>([])
  const selectedTagIds = ref<Set<number>>(new Set())
  const isLoading = ref(false)
  const orderIds = ref<number[]>([])
  const lastLoadedRoot = ref<string>()
  const expandedTagIds = ref<Set<number>>(new Set())
  // 维度默认折叠，这里记着用户手动展开过的那些（落盘），重取标签树后照此恢复
  const expandedFacetIds = readExpandedFacetIds()
  const tagFilterMode = ref<TagFilterMode>('with-descendants')

  // Getters
  const tagMap = computed(() => {
    const map = new Map<number, Tag>()
    tags.value.forEach(tag => map.set(tag.id, tag))
    return map
  })

  const selectedTags = computed(() => {
    return tags.value.filter(t => selectedTagIds.value.has(t.id))
  })

  const hasSelection = computed(() => selectedTagIds.value.size > 0)

  const orderedTags = computed(() => {
    if (!orderIds.value.length) {
      return tags.value
    }

    const orderMap = new Map(orderIds.value.map((id, index) => [id, index]))
    return [...tags.value].sort((left, right) => {
      const leftOrder = orderMap.get(left.id) ?? Number.MAX_SAFE_INTEGER
      const rightOrder = orderMap.get(right.id) ?? Number.MAX_SAFE_INTEGER
      if (leftOrder !== rightOrder) {
        return leftOrder - rightOrder
      }
      return left.name.localeCompare(right.name, 'zh-CN')
    })
  })

  /** 树形结构（按 orderedTags 顺序构建） */
  const tagTree = computed<TagTreeNode[]>(() => buildTagTree(orderedTags.value))

  /**
   * 属于媒体库的标签 id：全部浏览维度连同它们的后代（取值及历史数据里更深的标签）。
   * 工作区视角（含全局视图）里这些标签不列出、不显示；与 isLibraryTag 判定一致。
   */
  const libraryTagIds = computed<Set<number>>(() => {
    const ids = new Set<number>()
    const stack = tagTree.value.filter(node => isFacetTag(node.tag))
    while (stack.length) {
      const node = stack.pop()!
      ids.add(node.tag.id)
      stack.push(...node.children)
    }
    return ids
  })

  /** 工作区视角用的标签树：去掉浏览维度（连同取值）的那些顶级节点，其余原样 */
  const workspaceTagTree = computed<TagTreeNode[]>(() =>
    tagTree.value.filter(node => !isFacetTag(node.tag))
  )

  /** 工作区视角下看得到的标签（按 orderedTags 顺序），即不属于媒体库的那些 */
  const workspaceTags = computed<Tag[]>(() =>
    orderedTags.value.filter(tag => !libraryTagIds.value.has(tag.id))
  )

  /**
   * 去掉一组标签 id 里属于媒体库的那些，工作区视角显示文件标签时用。
   *
   * @param tagIds 标签 id（通常是文件的 tag_ids）
   * @returns 不属于媒体库的 id，保持原有先后
   */
  function withoutLibraryTags(tagIds: readonly number[]): number[] {
    const library = libraryTagIds.value
    return tagIds.filter(id => !library.has(id))
  }

  /** parent_id → 直接子标签 ID 列表，用于 O(1) 父子查找 */
  const childrenIndex = computed<Map<number, number[]>>(() => {
    const map = new Map<number, number[]>()
    for (const tag of tags.value) {
      if (tag.parent_id != null) {
        const list = map.get(tag.parent_id)
        if (list) list.push(tag.id)
        else map.set(tag.parent_id, [tag.id])
      }
    }
    return map
  })

  /** 展开后的平铺列表（用于渲染） */
  const flatTagList = computed<TagTreeNode[]>(() =>
    flattenTree(tagTree.value, expandedTagIds.value)
  )

  /** 所有子标签的ID（递归） - 走 childrenIndex，避免 O(n²) */
  function getDescendantIds(tagId: number): number[] {
    const result: number[] = []
    const idx = childrenIndex.value
    const visited = new Set([tagId])
    const stack = [tagId]
    while (stack.length) {
      const cur = stack.pop()!
      const children = idx.get(cur)
      if (!children) continue
      for (const cid of children) {
        if (visited.has(cid)) continue
        visited.add(cid)
        result.push(cid)
        stack.push(cid)
      }
    }
    return result
  }

  /** 实际下发给查询的标签 ID 集合。
   * - with-descendants：用户选中的标签 ∪ 其所有后代
   * - self-only：仅用户选中的标签本身
   * 注意：selectedTagIds 始终只保存"用户实际点击的标签"，后代展开放在此处计算，便于模式切换。
   */
  const effectiveTagIds = computed<Set<number>>(() => {
    if (tagFilterMode.value === 'self-only') {
      return new Set(selectedTagIds.value)
    }
    const result = new Set<number>(selectedTagIds.value)
    for (const id of selectedTagIds.value) {
      for (const cid of getDescendantIds(id)) {
        result.add(cid)
      }
    }
    return result
  })

  /**
   * 标签是不是用户直接点选的。
   *
   * 「含子标签」模式下，重取标签树或切回标签页时 selectedTagIds 按查询条件恢复，
   * 里面是选中的标签连同全部后代；祖先已在集合里的标签是被带进来的，不算直接点选。
   *
   * @param tagId 标签 id
   * @returns 直接点选时为真
   */
  function isPickedDirectly(tagId: number): boolean {
    if (!selectedTagIds.value.has(tagId)) return false
    if (tagFilterMode.value !== 'with-descendants') return true
    const visited = new Set([tagId])
    let parentId = tagMap.value.get(tagId)?.parent_id ?? null
    while (parentId != null && !visited.has(parentId)) {
      if (selectedTagIds.value.has(parentId)) return false
      visited.add(parentId)
      parentId = tagMap.value.get(parentId)?.parent_id ?? null
    }
    return true
  }

  /** 标签是否处于"激活"视觉态（用于侧栏高亮）。
   * 与 effectiveTagIds 对齐：
   * - self-only：仅用户实际点选的标签高亮
   * - with-descendants：点选的标签及其所有后代标签都高亮
   */
  function isTagActive(tagId: number): boolean {
    return effectiveTagIds.value.has(tagId)
  }

  /**
   * 把旧版本记在浏览器里的标签顺序交给后端，随工作区的标签数据保存。
   *
   * 要赶在打开工作区之前：读入工作区里的标签数据会写下一份顺序，之后就分不出有没有手工排过。
   */
  async function migrateLegacyTagOrders() {
    const keys = Array.from({ length: localStorage.length }, (_, index) => localStorage.key(index) ?? '')
      .filter(key => key.startsWith(LEGACY_TAG_ORDER_PREFIX))
    for (const key of keys) {
      const place = key.slice(LEGACY_TAG_ORDER_PREFIX.length)
      const root = place === '__global__' ? undefined : place
      try {
        const ids: unknown = JSON.parse(localStorage.getItem(key) ?? '[]')
        if (Array.isArray(ids) && ids.length && !(await tagApi.getOrder(root))) {
          await tagApi.setOrder(root, ids.filter((id): id is number => typeof id === 'number'))
        }
        localStorage.removeItem(key)
      } catch (error) {
        console.error('Failed to migrate tag order:', error)
      }
    }
  }

  /** 按保存过的顺序排，没排过的标签接在后面 */
  function applyTagOrder(savedOrder: number[]) {
    const known = new Set(tags.value.map(tag => tag.id))
    orderIds.value = [...new Set([...savedOrder.filter(id => known.has(id)), ...known])]
  }

  // 还没写完的顺序：重取标签树前先等它，免得读回旧顺序
  let savingOrder: Promise<void> = Promise.resolve()
  // 拖动排序的次数：重取期间又排过时，取回来的顺序已经过时
  let orderEdits = 0

  function persistTagOrder(root?: string) {
    const ids = [...orderIds.value]
    orderEdits++
    savingOrder = savingOrder
      .then(() => tagApi.setOrder(root, ids))
      .catch(error => { console.error('Failed to save tag order:', error) })
  }

  function persistExpandedFacets() {
    try {
      localStorage.setItem(EXPANDED_FACETS_KEY, JSON.stringify([...expandedFacetIds]))
    } catch (error) {
      console.warn('Failed to persist expanded facets:', error)
    }
  }

  /**
   * 标签树到位后定出展开状态：普通标签有子标签的都展开（与原来一致），
   * 维度默认折叠，只有手动展开过的才展开。
   */
  function resetExpanded() {
    // 已删除或不再是维度的不用再记（标签 id 可能被新标签复用）。
    // 每棵标签树都带着全部维度，所以可以按当前这棵树判断
    let pruned = false
    for (const id of [...expandedFacetIds]) {
      if (!isFacetTag(tagMap.value.get(id))) {
        expandedFacetIds.delete(id)
        pruned = true
      }
    }
    if (pruned) persistExpandedFacets()
    expandedTagIds.value = new Set(
      [...childrenIndex.value.keys()].filter(id => !isFacetTag(tagMap.value.get(id)) || expandedFacetIds.has(id))
    )
  }

  // Actions
  let loadVersion = 0
  // 进行中的那次加载，供 ensureLoaded 等待；加载结束后清空
  let pendingLoad: { root: string | undefined; promise: Promise<void> } | null = null
  /** 已成功加载的范围：工作区根路径，全局视图为空串，还没成功加载过为 null */
  const loadedRoot = ref<string | null>(null)

  function loadTags(root?: string): Promise<void> {
    const promise = fetchTags(root)
    pendingLoad = { root, promise }
    // fetchTags 自己吞掉了异常，这里不会 reject
    void promise.then(() => {
      if (pendingLoad?.promise === promise) pendingLoad = null
    })
    return promise
  }

  /**
   * 确保指定范围的标签树已经到位。
   *
   * 媒体库把「取值」展开成「取值 + 它的全部后代」再去查文件，查询必须等标签树
   * 到位后才能组；这里等的是正在进行的那次加载，没有才新发起，不会重复请求。
   *
   * @param root 工作区根路径；全局视图不传
   */
  async function ensureLoaded(root?: string): Promise<void> {
    const key = root ?? ''
    // 最多等两轮：第一轮可能等到的是一次被更新的加载顶掉的旧请求
    for (let round = 0; round < 2; round++) {
      if (pendingLoad) {
        if (pendingLoad.root === root) await pendingLoad.promise
        else await loadTags(root)
      } else if (loadedRoot.value === key) {
        return
      } else {
        await loadTags(root)
      }
      // 等待期间别处要了另一棵树（例如刚进媒体库就点回工作区）：以最新的请求为准，
      // 不再替自己补发，免得两个调用方来回把树换掉
      if ((lastLoadedRoot.value ?? '') !== key) return
    }
  }

  async function fetchTags(root?: string) {
    const version = ++loadVersion
    isLoading.value = true
    lastLoadedRoot.value = root
    loadTagFilterMode(root)
    try {
      await savingOrder
      const editsBefore = orderEdits
      const [loaded, savedOrder] = await Promise.all([tagApi.getAll(root), tagApi.getOrder(root)])
      if (version !== loadVersion) return
      tags.value = loaded
      const reorderedMeanwhile = orderEdits !== editsBefore && loadedRoot.value === (root ?? '')
      loadedRoot.value = root ?? ''
      const tab = useFileStore().activeTab
      const saved = tab.searchQuery.tags ?? []
      const kept = saved.filter(id => loaded.some(tag => tag.id === id))
      // 工作区视角不显示媒体库标签：旧条件里留下的维度或取值不恢复成看不见的选中
      // （tags.value 已换成新树，libraryTagIds 按新树算；files.ts 另有 watcher 清理查询条件）
      selectedTagIds.value = new Set(tab.browseMode === 'library' ? kept : withoutLibraryTags(kept))
      applyTagOrder(reorderedMeanwhile ? orderIds.value : savedOrder ?? [])
      // 普通父标签默认展开；维度默认折叠，手动展开过的保持展开
      resetExpanded()
    } catch (error) {
      if (version === loadVersion) console.error('Failed to load tags:', error)
    } finally {
      if (version === loadVersion) isLoading.value = false
    }
  }

  async function reloadTags() {
    await loadTags(lastLoadedRoot.value)
  }

  // facetKind 非空表示把新标签设为媒体库的浏览维度，只有顶级标签可以设（维度建成全局标签）。
  // facetMulti 只对维度有效：传 false 建成取值不可交叉的维度，省略时可交叉。
  // 子标签与父标签同属一个作用域，workspace 只对顶级标签有效
  async function createTag(name: string, color?: string, description?: string, workspace?: string, icon?: string, parentId?: number | null, facetKind?: FacetKind | null, facetMulti?: boolean) {
    try {
      const tag = await tagApi.create({
        name, color, description, workspace, icon, parent_id: parentId,
        ...(facetKind ? { facet_kind: facetKind } : {}),
        ...(facetKind && facetMulti === false ? { facet_multi: false } : {}),
      })
      tags.value.push(tag)
      applyTagOrder(orderIds.value)
      useFileStore().queueLibraryRefresh()
      return tag
    } catch (error) {
      console.error('Failed to create tag:', error)
      throw error
    }
  }

  async function updateTag(id: number, updates: Partial<Tag> & { parent_id?: number | null }) {
    try {
      const tag = await tagApi.update(id, updates)
      const index = tags.value.findIndex(t => t.id === id)
      if (index !== -1) {
        const before = tags.value[index]
        tags.value[index] = tag
        // 维度身份变了，展开状态回到新身份的默认：刚设为维度的折叠，不再是维度的照普通标签展开
        if (isFacetTag(before) !== isFacetTag(tag)) {
          if (expandedFacetIds.delete(id)) persistExpandedFacets()
          if (isFacetTag(tag)) expandedTagIds.value.delete(id)
          else expandedTagIds.value.add(id)
        }
      }
      // 改名、换父级、设为或取消维度都会改变媒体库里取值的归属与计数
      useFileStore().queueLibraryRefresh()
      return tag
    } catch (error) {
      console.error('Failed to update tag:', error)
      throw error
    }
  }

  async function deleteMany(ids: number[], mode: 'promote' | 'descendants') {
    const result = await tagApi.deleteMany(ids, mode)
    const files = useFileStore()
    for (const id of result.deleted_ids) {
      files.removeTagFromAllFiles(id)
      selectedTagIds.value.delete(id)
    }
    await reloadTags()
    // 标签树到位后再通知一次：媒体库要据此把指向已删除标签的位置收回来
    files.queueLibraryRefresh()
    return result
  }

  /**
   * 把一个标签并入另一个：文件与子标签改挂到目标上，随后删除被并入的标签。
   *
   * @param sourceId 被并入的标签
   * @param targetId 并入到的标签
   * @returns 目标标签 id 与受影响的文件数
   */
  async function mergeTag(sourceId: number, targetId: number) {
    const result = await tagApi.merge(sourceId, targetId)
    selectedTagIds.value.delete(sourceId)
    const files = useFileStore()
    // 已加载的文件就地改挂，不必为此重载各标签页
    files.replaceTagInAllFiles(sourceId, targetId)
    await reloadTags()
    files.queueLibraryRefresh()
    return result
  }

  async function deleteTag(id: number) {
    try {
      await tagApi.delete(id)
      tags.value = tags.value.filter(t => t.id !== id)
      selectedTagIds.value.delete(id)
      orderIds.value = orderIds.value.filter(tagId => tagId !== id)
      // 这条路径不重取标签树：展开状态当场清掉，标签 id 可能被之后新建的标签复用
      expandedTagIds.value.delete(id)
      if (expandedFacetIds.delete(id)) persistExpandedFacets()
      const fileStore = useFileStore()
      fileStore.removeTagFromAllFiles(id)
      fileStore.queueLibraryRefresh()
    } catch (error) {
      console.error('Failed to delete tag:', error)
      throw error
    }
  }

  function toggleExpand(tagId: number) {
    const expanded = !expandedTagIds.value.has(tagId)
    if (expanded) expandedTagIds.value.add(tagId)
    else expandedTagIds.value.delete(tagId)
    // 维度的展开状态要记住：标签树经常重取，不能每次都弹回折叠
    if (isFacetTag(tagMap.value.get(tagId))) {
      if (expanded) expandedFacetIds.add(tagId)
      else expandedFacetIds.delete(tagId)
      persistExpandedFacets()
    }
  }

  function selectTag(id: number, multi: boolean = false) {
    // 仅记录"用户点击的标签"。是否在查询时展开后代，由 tagFilterMode + effectiveTagIds 决定。
    if (multi) {
      if (selectedTagIds.value.has(id)) {
        selectedTagIds.value.delete(id)
      } else {
        selectedTagIds.value.add(id)
      }
    } else {
      selectedTagIds.value.clear()
      selectedTagIds.value.add(id)
    }
  }

  function setTagFilterMode(mode: TagFilterMode) {
    if (tagFilterMode.value === mode) return
    tagFilterMode.value = mode
    try {
      localStorage.setItem(buildTagFilterModeKey(lastLoadedRoot.value), mode)
    } catch (error) {
      console.warn('Failed to persist tag filter mode:', error)
    }
  }

  function loadTagFilterMode(root?: string | null) {
    try {
      const raw = localStorage.getItem(buildTagFilterModeKey(root))
      tagFilterMode.value = raw === 'self-only' ? 'self-only' : 'with-descendants'
    } catch {
      tagFilterMode.value = 'with-descendants'
    }
  }

  function clearSelection() {
    useFileStore().activeTab.searchQuery.tags = []
    selectedTagIds.value.clear()
  }

  function selectAll() {
    tags.value.forEach(t => selectedTagIds.value.add(t.id))
  }

  function getTagById(id: number): Tag | undefined {
    return tagMap.value.get(id)
  }

  function getTagsByIds(ids: number[]): Tag[] {
    return ids.map(id => tagMap.value.get(id)).filter((t): t is Tag => t !== undefined)
  }

  function reorderTags(draggedTagId: number, targetTagId?: number | null) {
    const currentOrder = [...orderedTags.value.map(tag => tag.id)]
    const draggedIndex = currentOrder.indexOf(draggedTagId)

    if (draggedIndex === -1) {
      return
    }

    currentOrder.splice(draggedIndex, 1)

    if (targetTagId == null) {
      currentOrder.push(draggedTagId)
    } else {
      const targetIndex = currentOrder.indexOf(targetTagId)
      if (targetIndex === -1) {
        currentOrder.push(draggedTagId)
      } else {
        currentOrder.splice(targetIndex, 0, draggedTagId)
      }
    }

    orderIds.value = currentOrder
    persistTagOrder(lastLoadedRoot.value)
  }

  async function assignTagsToFiles(fileIds: number[], tagIds: number[]): Promise<BatchAssignResult> {
    const uniqueFileIds = Array.from(new Set(fileIds))
    const uniqueTagIds = Array.from(new Set(tagIds))

    if (!uniqueFileIds.length || !uniqueTagIds.length) {
      return { success: true, files: 0, tags: 0, removed_tag_ids: [], replaced_files: 0 }
    }

    try {
      const result = await tagApi.batchAssign(uniqueFileIds, uniqueTagIds)
      const fileStore = useFileStore()
      fileStore.addTagsToFiles(uniqueFileIds, uniqueTagIds)
      // 不可交叉维度里被替换掉的旧取值要从已加载的文件上去掉，否则卡片与详情栏会同时显示新旧两个
      if (result.removed_tag_ids?.length) fileStore.removeTagsFromFiles(uniqueFileIds, result.removed_tag_ids)
      await reloadTags()
      return result
    } catch (error) {
      console.error('Failed to assign tags to files:', error)
      throw error
    }
  }

  async function removeTagFromFiles(fileIds: number[], tagId: number) {
    const uniqueFileIds = Array.from(new Set(fileIds))

    if (!uniqueFileIds.length) {
      return { files: 0, affected: 0 }
    }

    try {
      const result = await tagApi.batchUnassign(uniqueFileIds, tagId)
      const fileStore = useFileStore()
      fileStore.removeTagFromFiles(uniqueFileIds, tagId)
      await reloadTags()
      return result
    } catch (error) {
      console.error('Failed to unassign tag from files:', error)
      throw error
    }
  }

  return {
    tags,
    selectedTagIds,
    isLoading,
    tagMap,
    selectedTags,
    hasSelection,
    orderedTags,
    tagTree,
    libraryTagIds,
    workspaceTagTree,
    workspaceTags,
    withoutLibraryTags,
    flatTagList,
    expandedTagIds,
    lastLoadedRoot,
    loadedRoot,
    tagFilterMode,
    effectiveTagIds,
    isPickedDirectly,
    isTagActive,
    setTagFilterMode,
    loadTags,
    ensureLoaded,
    reloadTags,
    createTag,
    updateTag,
    deleteTag,
    deleteMany,
    mergeTag,
    selectTag,
    clearSelection,
    selectAll,
    getTagById,
    getTagsByIds,
    getDescendantIds,
    toggleExpand,
    reorderTags,
    migrateLegacyTagOrders,
    assignTagsToFiles,
    removeTagFromFiles,
  }
})
