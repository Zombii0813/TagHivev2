// 侧栏里「看得见的标签树」。
//
// 媒体库与工作区分开浏览：工作区视角与全局视图列出去掉浏览维度（连同取值）的标签树；
// 媒体库视角只列当前媒体库的维度与它们下面的取值，其他媒体库的维度、普通标签都不出现。
// 标签面板（UI-02-06）与折叠后的标签图标列（UI-02-08）共用这一棵树。
// tagStore 里的 tags / tagMap / tagTree 始终是完整的，这里只决定侧栏列什么。

import { computed } from 'vue'
import type { ComputedRef } from 'vue'
import type { Tag } from '../types'
import { useFileStore } from '../stores/files'
import { useLibraryStore } from '../stores/library'
import { useTagStore } from '../stores/tags'
import type { TagTreeNode } from '../stores/tags'

/**
 * 从标签树里挑出指定维度的那几棵子树。
 *
 * 只在顶层节点上挑：整棵子树（取值，以及历史数据里取值下面更深的标签）跟着维度走，
 * 节点保持标签树里原有的先后顺序，不按传入 id 的顺序重排。
 *
 * @param tree 标签树（顶级节点）
 * @param facetIds 要保留的维度标签 id
 * @returns 顶层节点在 facetIds 里的那些；facetIds 为空时是空数组
 */
export function pickFacetTrees(tree: TagTreeNode[], facetIds: Iterable<number>): TagTreeNode[] {
  const wanted = new Set(facetIds)
  if (!wanted.size) return []
  return tree.filter(node => wanted.has(node.tag.id))
}

/**
 * 收集一棵（或几棵）树里全部标签的 id，不看折叠状态。
 *
 * @param nodes 标签树节点
 * @param ids 往这个集合里加；不传则新建一个
 * @returns 节点自己与全部后代的 id
 */
export function collectTreeIds(nodes: TagTreeNode[], ids: Set<number> = new Set()): Set<number> {
  for (const node of nodes) {
    ids.add(node.tag.id)
    collectTreeIds(node.children, ids)
  }
  return ids
}

/** useVisibleTagTree 的返回值 */
export interface VisibleTagTree {
  /** 当前标签页是否停在媒体库视角 */
  inLibrary: ComputedRef<boolean>
  /** 当前媒体库的有效维度，按库里的维度顺序；不在媒体库视角或当前库未知时为空数组 */
  libraryFacets: ComputedRef<Tag[]>
  /** 侧栏要列的标签树（顶级节点） */
  visibleTree: ComputedRef<TagTreeNode[]>
  /** 可见树里全部标签的 id，包括收起来没有列出的 */
  visibleTagIds: ComputedRef<Set<number>>
}

/**
 * 当前视角下侧栏要列的标签树。
 *
 * 媒体库视角：标签树里顶层节点属于当前媒体库有效维度的那些；当前库未知
 * （库清单还没到、标签页没选库、库刚被删）时是空树，不退回显示全部标签。
 * 其余视角（工作区与全局视图）：去掉全部浏览维度及其取值后的标签树。
 *
 * @returns 视角标记、本库维度、可见树与可见范围内的标签 id
 */
export function useVisibleTagTree(): VisibleTagTree {
  const tagStore = useTagStore()
  const fileStore = useFileStore()
  const libraryStore = useLibraryStore()

  const inLibrary = computed(() => fileStore.browseMode === 'library')

  const libraryFacets = computed<Tag[]>(() =>
    inLibrary.value ? libraryStore.facetsOf(fileStore.currentLibrary) : []
  )

  const visibleTree = computed<TagTreeNode[]>(() =>
    inLibrary.value
      ? pickFacetTrees(tagStore.tagTree, libraryFacets.value.map(facet => facet.id))
      : tagStore.workspaceTagTree
  )

  const visibleTagIds = computed(() => collectTreeIds(visibleTree.value))

  return { inLibrary, libraryFacets, visibleTree, visibleTagIds }
}
