<template>
  <div class="browser-context-bar" :class="{ 'has-selection': fileStore.hasSelection }" :role="fileStore.hasSelection ? 'toolbar' : 'region'" :aria-label="fileStore.hasSelection ? '所选文件操作' : '当前范围与筛选'">
    <!-- 选择态与筛选摘要原位互换：旧内容先上移淡出，新内容自下方滑入；栏高固定且裁剪溢出 -->
    <Transition name="context-swap" mode="out-in">
      <div v-if="fileStore.hasSelection" class="selection-toolbar" :class="{ 'with-batch': batchFacets.length > 0 }">
        <!-- 定位：把文件区滚到选中的文件面前。只有准星图标的圆钮，用途写在悬停提示里；
             放在计数左边，离右端的批量删除与取消选择远一些。
             选中项都不在已加载的列表里时不可用；用 aria-disabled 而不是 disabled，悬停提示才出得来 -->
        <button
          type="button"
          class="locate-btn"
          :class="{ 'is-disabled': !canLocate }"
          :aria-disabled="!canLocate"
          aria-label="定位到选中项"
          :title="locateTitle"
          @click="locateSelection"
        >
          <el-icon :size="14"><Aim /></el-icon>
        </button>
        <div class="context-description" :title="selectionSummary">
          <span class="selection-count">已选 {{ fileStore.selectedCount }} 项</span>
          <span class="selection-total">/ 共 {{ fileStore.totalCount }} 项</span>
          <span v-if="fileStore.hiddenSelectedCount" class="hidden-selection">含 {{ fileStore.hiddenSelectedCount }} 项未显示</span>
        </div>
        <!-- 媒体库：每个维度一个按钮，给选中的文件一起添加取值。
             一行放不下的按钮换到下一行被裁掉，改从右边的「更多」菜单进 -->
        <div v-if="batchFacets.length" ref="batchRowRef" class="library-batch-actions">
          <button
            v-for="(facet, index) in batchFacets"
            :key="facet.id"
            type="button"
            class="batch-add-btn"
            :class="{ on: batchFacet?.id === facet.id, clipped: index >= batchFit }"
            :style="{ '--fc': facet.color || 'var(--color-accent)' }"
            :tabindex="index < batchFit ? 0 : -1"
            :aria-hidden="index >= batchFit"
            aria-haspopup="dialog"
            :aria-expanded="batchFacet?.id === facet.id"
            :title="isExclusiveFacet(facet)
              ? `把选中的 ${fileStore.selectedCount} 项的${facet.name}设为同一个（取值不可交叉，替换原有的）`
              : `给选中的 ${fileStore.selectedCount} 项添加${facet.name}`"
            @click="toggleBatch(facet, $event)"
          >
            <el-icon :size="12"><Plus /></el-icon>{{ facet.name }}
          </button>
        </div>
      </div>
      <div v-else class="filter-summary">
        <!-- 媒体库：面包屑「库名 › 维度 › 取值」，点前面的某一段回到那一层；附加条件逐个可去掉 -->
        <template v-if="libraryCrumbs">
          <nav class="library-crumbs" aria-label="媒体库里的位置" :title="scopeLabel">
            <template v-for="(crumb, index) in libraryCrumbs" :key="crumb.key">
              <span v-if="index > 0" class="crumb-sep" aria-hidden="true">›</span>
              <button v-if="crumb.go" type="button" class="crumb-link" @click="crumb.go">{{ crumb.label }}</button>
              <span v-else class="crumb-current" aria-current="location">{{ crumb.label }}</span>
            </template>
          </nav>
          <span v-for="cond in libraryConds" :key="cond.id" class="filter-chip cond-chip" :title="`附加条件：${cond.name}`">
            <span class="cond-name">{{ cond.name }}</span>
            <button type="button" class="cond-remove" :aria-label="`去掉条件“${cond.name}”`" @click="removeCond(cond.id)">
              <el-icon :size="10"><Close /></el-icon>
            </button>
          </span>
        </template>
        <span v-else class="scope-text" :title="`范围：${scopeLabel}`">范围：{{ scopeLabel }}</span>
        <span v-for="filter in chipFilters" :key="filter.label" class="filter-chip" :title="`${filter.label}：${filter.value}`">
          {{ filter.label }}：{{ filter.value }}
        </span>
      </div>
    </Transition>

    <el-popover v-if="filters.length" placement="bottom-end" trigger="click" :width="320">
      <template #reference>
        <el-button class="filter-entry" size="small" :icon="Filter" :aria-label="`查看筛选条件，共 ${filterCount} 项`">
          筛选 · {{ filterCount }}
        </el-button>
      </template>
      <div class="filter-details">
        <strong>当前筛选</strong>
        <div class="filter-detail"><span>范围</span><span>{{ scopeLabel }}</span></div>
        <div v-for="filter in filters" :key="filter.label" class="filter-detail">
          <span>{{ filter.label }}</span><span>{{ filter.value }}</span>
        </div>
        <el-button size="small" @click="emit('clear-filters')">{{ clearLabel }}</el-button>
      </div>
    </el-popover>

    <div v-if="fileStore.hasSelection" class="context-actions">
      <el-button class="manage-tags-action" size="small" :icon="CollectionTag" @click="emit('manage-tags')">批量管理标签</el-button>
      <el-button class="delete-action" size="small" type="danger" :icon="Delete" @click="emit('delete-selected')">批量删除</el-button>
      <el-dropdown trigger="click" placement="bottom-end">
        <el-button ref="moreButtonRef" size="small" :icon="MoreFilled" circle aria-label="更多所选文件操作" title="更多操作" />
        <template #dropdown>
          <el-dropdown-menu>
            <el-dropdown-item v-if="fileStore.hiddenSelectedCount" disabled>含 {{ fileStore.hiddenSelectedCount }} 项当前未显示</el-dropdown-item>
            <!-- 操作条上放不下的维度按钮收在这里 -->
            <el-dropdown-item v-for="facet in overflowFacets" :key="facet.id" @click="openBatchFromMenu(facet)">
              <el-icon><Plus /></el-icon>{{ isExclusiveFacet(facet) ? '设置' : '添加' }}{{ facet.name }}
            </el-dropdown-item>
            <el-dropdown-item :divided="overflowFacets.length > 0" @click="emit('manage-tags')"><el-icon><CollectionTag /></el-icon>批量管理标签</el-dropdown-item>
            <el-dropdown-item @click="fileStore.selectAll()">全选已加载（{{ fileStore.files.length }}）</el-dropdown-item>
            <el-dropdown-item divided @click="emit('delete-selected')"><el-icon><Delete /></el-icon>批量删除</el-dropdown-item>
          </el-dropdown-menu>
        </template>
      </el-dropdown>
      <el-button size="small" :icon="Close" circle aria-label="取消选择" title="取消选择" @click="fileStore.clearSelection()" />
    </div>
    <el-button v-else-if="filters.length" class="clear-filters-action" size="small" @click="emit('clear-filters')">{{ clearLabel }}</el-button>

    <!-- 批量添加的浮层：上下文栏会裁剪溢出，所以挂到 body 上、定位在按钮下方 -->
    <el-popover
      :visible="!!batchFacet"
      :virtual-ref="batchAnchor"
      virtual-triggering
      placement="bottom-start"
      :width="252"
      popper-class="batch-value-popover"
    >
      <div v-if="batchFacet" ref="batchBodyRef" class="batch-popover-body">
        <div class="batch-popover-title">
          <template v-if="isExclusiveFacet(batchFacet)">
            给选中的 {{ batchTargets.length }} {{ wording.unit }}{{ wording.noun }}设置{{ batchFacet.name }}（替换原有的）
          </template>
          <template v-else>
            给选中的 {{ batchTargets.length }} {{ wording.unit }}{{ wording.noun }}添加{{ batchFacet.name }}
          </template>
        </div>
        <ValuePicker
          ref="batchPickerRef"
          :key="batchFacet.id"
          :facet="batchFacet"
          :file-ids="batchFileIds"
          :exclude="batchExclude"
          @assigned="handleBatchAssigned"
          @close="closeBatch"
        />
      </div>
    </el-popover>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Aim, Close, CollectionTag, Delete, Filter, MoreFilled, Plus } from '@element-plus/icons-vue'
import { useFileStore } from '../stores/files'
import { useLibraryStore } from '../stores/library'
import { isExclusiveFacet, useTagStore } from '../stores/tags'
import type { Tag } from '../types'
import { libraryWording } from '../utils/libraryDisplay'
import type { AssignedPayload } from '../utils/valuePicker'
import ValuePicker from './library/ValuePicker.vue'

const emit = defineEmits<{
  'clear-filters': []
  'manage-tags': []
  'delete-selected': []
}>()
const fileStore = useFileStore()
const libraryStore = useLibraryStore()
const tagStore = useTagStore()
const typeLabels: Record<string, string> = { image: '图片', video: '视频', audio: '音频', doc: '文档' }

/** 面包屑的一段；go 为空的是当前所在的那一层，不可点 */
interface Crumb {
  key: string
  label: string
  go?: () => void
}

/** 停在某个媒体库里时的面包屑；不在媒体库里（或库还没加载出来）时为空 */
const libraryCrumbs = computed<Crumb[] | null>(() => {
  const library = fileStore.browseMode === 'library' ? fileStore.currentLibrary : undefined
  if (!library) return null
  const view = fileStore.activeTab.library
  const tagMap = tagStore.tagMap
  const crumbs: Crumb[] = []
  const atAll = view.facetId === null && !view.unsorted
  crumbs.push({
    key: 'library',
    label: library.name,
    go: atAll && !view.conds.length
      ? undefined
      : () => void fileStore.setLibraryView({ facetId: null, valueId: null, conds: [], unsorted: false }),
  })
  if (view.unsorted) {
    // 按维度看未整理：「未整理」可点，回到全部缺失；最后一段是所看的维度
    const missing = view.facetId !== null ? tagMap.get(view.facetId) : undefined
    crumbs.push({
      key: 'unsorted',
      label: '未整理',
      go: missing ? () => void fileStore.setLibraryView({ facetId: null, unsorted: true }) : undefined,
    })
    if (missing) crumbs.push({ key: 'unsorted-facet', label: `缺${missing.name}` })
    return crumbs
  }
  const facet = view.facetId !== null ? tagMap.get(view.facetId) : undefined
  if (facet) {
    crumbs.push({
      key: 'facet',
      label: facet.name,
      go: view.valueId === null ? undefined : () => void fileStore.setLibraryView({ valueId: null, conds: [] }),
    })
  }
  const value = view.valueId !== null ? tagMap.get(view.valueId) : undefined
  if (value) {
    crumbs.push({
      key: 'value',
      label: value.name,
      go: view.conds.length ? () => void fileStore.setLibraryView({ conds: [] }) : undefined,
    })
  }
  return crumbs
})

/** 媒体库里的附加条件（交叉筛选条或标签面板里点上的） */
const libraryConds = computed(() => {
  if (!libraryCrumbs.value) return []
  return fileStore.activeTab.library.conds.map(id => ({ id, name: tagStore.tagMap.get(id)?.name || `#${id}` }))
})

function removeCond(id: number) {
  void fileStore.setLibraryView({ conds: fileStore.activeTab.library.conds.filter(item => item !== id) })
}

const scopeLabel = computed(() => {
  if (libraryCrumbs.value) return libraryCrumbs.value.map(crumb => crumb.label).join(' › ')
  const tab = fileStore.activeTab
  if (tab.browseMode !== 'all' && tab.currentFolderPath) return tab.currentFolderPath
  return tab.isGlobalView ? '全部工作区' : tab.workspace || '尚未添加工作区'
})
/**
 * 摘要里算作「标签」筛选的标签 id。
 *
 * 媒体库与工作区分开浏览：工作区视角（含全局视图）不显示属于媒体库的标签，
 * 以前在工作区里点过的维度取值即使还留在标签页的条件里也不列（查询同样会忽略它们）。
 */
const filterTagIds = computed(() => {
  const tags = fileStore.activeTab.searchQuery.tags ?? []
  return fileStore.browseMode === 'library' ? tags : tagStore.withoutLibraryTags(tags)
})
const filters = computed(() => {
  const tab = fileStore.activeTab
  const values: { label: string; value: string }[] = []
  // 媒体库里的条件放最前面：它们是面包屑的延续
  if (libraryConds.value.length) values.push({ label: '条件', value: libraryConds.value.map(cond => cond.name).join('、') })
  if (tab.searchText) values.push({ label: libraryCrumbs.value ? '搜索' : '名称含', value: tab.searchText })
  if (tab.searchType) values.push({ label: '类型', value: typeLabels[tab.searchType] || tab.searchType })
  if (filterTagIds.value.length) values.push({
    label: '标签',
    value: filterTagIds.value.map(id => tagStore.tagMap.get(id)?.name || `#${id}`).join('、'),
  })
  return values
})
/** 摘要里以文字小块显示的筛选；媒体库的条件已经是带删除按钮的小块，不重复 */
const chipFilters = computed(() => filters.value.filter(filter => !(libraryCrumbs.value && filter.label === '条件')))
const filterCount = computed(() => Number(!!fileStore.activeTab.searchText) + Number(!!fileStore.activeTab.searchType) + filterTagIds.value.length + libraryConds.value.length)
/** 媒体库里清掉的是条件、搜索词与类型，所在位置不动 */
const clearLabel = computed(() => (libraryCrumbs.value ? '清除条件' : '清除筛选'))
const selectionSummary = computed(() => `已选 ${fileStore.selectedCount} 项 / 共 ${fileStore.totalCount} 项${fileStore.hiddenSelectedCount ? `，含 ${fileStore.hiddenSelectedCount} 项当前未显示` : ''}`)

// ── 定位到选中项 ──

/** 选中项里至少有一个在已加载的列表里，文件区才有地方可滚 */
const canLocate = computed(() => fileStore.locatableSelectedCount > 0)
const locateTitle = computed(() => {
  if (!canLocate.value) return '选中项未显示'
  return fileStore.locatableSelectedCount > 1 ? '定位到最近的选中项' : '定位到选中项'
})

/**
 * 点「定位」：把文件区滚到选中的文件面前（滚动在 BrowserView 里做，经 store 的钩子调过去）。
 *
 * @param event 点击事件；鼠标点的（detail > 0）定位后把焦点移到目标卡片上，
 *   键盘触发的（Enter、空格，detail 为 0）焦点留在按钮上，可以连按
 */
function locateSelection(event: MouseEvent) {
  if (!canLocate.value) return
  void fileStore.locateSelection({ focus: event.detail > 0 })
}

// ── 媒体库：选中后按维度一起添加取值 ──

/** 一个批量添加的目标文件，连同打开浮层时它身上的标签 */
interface BatchTarget {
  id: number
  tagIds: Set<number>
}

const wording = computed(() => libraryWording(fileStore.currentLibrary?.card_style, fileStore.currentLibrary?.media_types))
/** 当前媒体库的维度；不在媒体库里时为空，操作条上就没有这些按钮 */
const batchFacets = computed<Tag[]>(() =>
  fileStore.browseMode === 'library' ? libraryStore.facetsOf(fileStore.currentLibrary) : []
)

const batchRowRef = ref<HTMLElement | null>(null)
const batchBodyRef = ref<HTMLElement | null>(null)
const batchPickerRef = ref<{ focus: () => void } | null>(null)
const moreButtonRef = ref<{ $el?: HTMLElement } | null>(null)
// 一行里完整放得下几个维度按钮；量出来之前先当作都放得下
const batchFit = ref(Number.MAX_SAFE_INTEGER)
const overflowFacets = computed(() => batchFacets.value.slice(batchFit.value))

/** 量一下操作条上有几个按钮没被换到下一行、也没被右边界切掉 */
function measureBatchRow() {
  const row = batchRowRef.value
  if (!row) return
  const buttons = Array.from(row.children) as HTMLElement[]
  const top = buttons[0]?.offsetTop ?? 0
  const right = row.offsetLeft + row.clientWidth
  batchFit.value = buttons.filter(
    button => button.offsetTop === top && button.offsetLeft + button.offsetWidth <= right + 1
  ).length
}

let batchRowObserver: ResizeObserver | null = null
watch(batchRowRef, row => {
  batchRowObserver?.disconnect()
  batchRowObserver = null
  if (!row) {
    batchFit.value = Number.MAX_SAFE_INTEGER
    return
  }
  batchRowObserver = new ResizeObserver(measureBatchRow)
  batchRowObserver.observe(row)
  measureBatchRow()
}, { flush: 'post' })
// 维度增减或改名后按钮的宽度变了，容器宽度却没变，观察器不会通知
watch(() => batchFacets.value.map(facet => `${facet.id}:${facet.name}`).join('|'), () => {
  void nextTick(measureBatchRow)
})

const batchFacet = ref<Tag | null>(null)
const batchAnchor = ref<HTMLElement>()
// 打开浮层时固定下来的目标：之后选择变了，这一次添加仍然只加给当时选中的那些
const batchTargets = ref<BatchTarget[]>([])
const batchFileIds = computed(() => batchTargets.value.map(target => target.id))
/** 全部目标都已经有的标签不再列出 */
const batchExclude = computed(() => {
  const targets = batchTargets.value
  if (!targets.length) return []
  return [...targets[0].tagIds].filter(id => targets.every(target => target.tagIds.has(id)))
})

/**
 * 打开某个维度的批量添加浮层。
 *
 * @param facet 要添加取值的维度
 * @param anchor 浮层贴着的按钮
 */
function openBatch(facet: Tag, anchor: HTMLElement | undefined) {
  if (!anchor || !fileStore.selectedIds.size) return
  // 选中项里滚出已加载范围的那些也算上；连记录都没有的只知道 id，当作还没有任何标签
  const records = new Map(fileStore.selectedFiles.map(file => [file.id, file]))
  batchTargets.value = [...fileStore.selectedIds].map(id => ({
    id,
    tagIds: new Set(records.get(id)?.tag_ids ?? []),
  }))
  batchAnchor.value = anchor
  batchFacet.value = facet
}

function closeBatch() {
  batchFacet.value = null
}

function toggleBatch(facet: Tag, event: MouseEvent) {
  if (batchFacet.value?.id === facet.id) closeBatch()
  else openBatch(facet, event.currentTarget as HTMLElement)
}

/** 从「更多」菜单打开：浮层贴着「更多」按钮 */
function openBatchFromMenu(facet: Tag) {
  openBatch(facet, moreButtonRef.value?.$el)
  // 菜单收起时会把焦点还给「更多」按钮，等它收完再把焦点放进输入框
  window.setTimeout(() => batchPickerRef.value?.focus(), 160)
}

function handleBatchAssigned(payload: AssignedPayload) {
  const facet = batchFacet.value
  if (!facet) return
  const ids = payload.tags.map(tag => tag.id)
  const targets = batchTargets.value
  const already = targets.filter(target => ids.every(id => target.tagIds.has(id))).length
  // 不可交叉的维度：后端替换掉的旧取值先从快照里去掉，再并入新的
  targets.forEach(target => {
    payload.removedTagIds.forEach(id => target.tagIds.delete(id))
    ids.forEach(id => target.tagIds.add(id))
  })
  const total = targets.length
  const changed = total - already
  const { unit, noun } = wording.value
  const replaced = payload.replaced > 0 ? `，其中 ${payload.replaced} ${unit}替换了原有的${facet.name}` : ''
  ElMessage.success(changed
    ? `已给 ${changed} ${unit}${noun}加上${payload.created ? '新建的' : ''}${facet.name}“${payload.name}”${already ? `，另外 ${already} ${unit}本来就有` : ''}${replaced}`
    : `选中的 ${total} ${unit}${noun}都已经有“${payload.name}”了${replaced}`)
}

/** 点在浮层和它贴着的按钮之外：收起浮层 */
function handleOutsidePointerDown(event: PointerEvent) {
  const target = event.target as Node | null
  if (!target || batchBodyRef.value?.contains(target)) return
  // 点的是正开着的那个维度按钮：交给它的点击处理去收起，免得先收起又被点开
  const anchor = batchAnchor.value
  if (anchor && batchRowRef.value?.contains(anchor) && anchor.contains(target)) return
  closeBatch()
}

watch(batchFacet, facet => {
  document.removeEventListener('pointerdown', handleOutsidePointerDown, true)
  if (facet) document.addEventListener('pointerdown', handleOutsidePointerDown, true)
})
// 选择清空（操作条消失）、换了标签页或换了位置：浮层贴着的按钮已经不在了
watch(
  () => [fileStore.hasSelection, fileStore.activeTabId, fileStore.browseMode, fileStore.activeTab.queryKey],
  closeBatch,
)

onBeforeUnmount(() => {
  batchRowObserver?.disconnect()
  document.removeEventListener('pointerdown', handleOutsidePointerDown, true)
})
</script>

<style scoped>
.browser-context-bar {
  container-type: inline-size;
  display: flex;
  align-items: center;
  gap: 8px;
  height: 40px;
  flex: 0 0 40px;
  box-sizing: border-box;
  min-width: 0;
  padding: 0 14px;
  border-bottom: 1px solid var(--color-border);
  background: var(--color-bg-secondary);
  font-size: 12px;
  color: var(--color-text-secondary);
  overflow: hidden;
  transition: background-color var(--motion-base) var(--ease-standard);
}
.browser-context-bar.has-selection { background: var(--color-accent-light); }

/* 选择态 ↔ 筛选摘要互换（out-in）：退场要短，避免点选文件后计数出现得拖沓 */
.context-swap-enter-active { transition: opacity var(--motion-base) var(--ease-out), transform var(--motion-base) var(--ease-out); }
.context-swap-leave-active { transition: opacity 90ms var(--ease-in), transform 90ms var(--ease-in); }
.context-swap-enter-from { opacity: 0; transform: translateY(8px); }
.context-swap-leave-to { opacity: 0; transform: translateY(-8px); }

/* 右侧操作区随选择态出现时自右侧滑入 */
@keyframes context-actions-in { from { opacity: 0; translate: 12px 0; } }
.context-actions,
.clear-filters-action { animation: context-actions-in var(--motion-base) var(--ease-out); }
.filter-summary, .selection-toolbar, .context-description {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 1;
  min-width: 0;
  overflow: hidden;
  white-space: nowrap;
}
.scope-text, .filter-chip, .hidden-selection, .selection-count {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.scope-text { flex: 1; min-width: 60px; }
.filter-chip {
  flex: 0 1 auto;
  max-width: 180px;
  padding: 3px 6px;
  border-radius: var(--radius-sm);
  background: var(--color-bg-tertiary);
}
/* 媒体库面包屑：可点的段落是链接样式，当前所在的一段加粗 */
.library-crumbs {
  display: flex;
  align-items: center;
  gap: 4px;
  flex: 0 1 auto;
  min-width: 60px;
  overflow: hidden;
}
.crumb-sep { flex-shrink: 0; color: var(--color-text-tertiary); }
.crumb-link,
.crumb-current {
  min-width: 0;
  max-width: 14em;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.crumb-link {
  flex: 0 1 auto;
  padding: 2px 4px;
  border-radius: var(--radius-sm);
  font-size: 12px;
  color: var(--color-text-secondary);
  transition: background-color var(--motion-fast) ease, color var(--motion-fast) ease;
}
.crumb-link:hover { background: var(--color-bg-tertiary); color: var(--color-accent); }
.crumb-link:focus-visible { outline: 2px solid var(--color-accent); outline-offset: -2px; }
.crumb-current { flex: 0 1 auto; padding: 2px 4px; font-weight: 600; color: var(--color-text-primary); }
.cond-chip {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px 2px 2px 8px;
  background: var(--color-accent-light);
  color: var(--color-text-primary);
}
.cond-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.cond-remove {
  flex-shrink: 0;
  width: 18px;
  height: 18px;
  display: grid;
  place-items: center;
  border-radius: 50%;
  color: var(--color-text-secondary);
  transition: background-color var(--motion-fast) ease, color var(--motion-fast) ease;
}
.cond-remove:hover { background: var(--color-bg-primary); color: var(--color-danger); }
/* 媒体库的批量添加：计数只占自己的宽度，余下的地方给维度按钮 */
.selection-toolbar.with-batch .context-description { flex: 0 1 auto; }
.library-batch-actions {
  display: flex;
  flex-wrap: wrap;
  align-content: flex-start;
  gap: 0 6px;
  flex: 1 1 0;
  min-width: 0;
  /* 只露出第一行：放不下的按钮换到第二行，整个被裁掉而不是露出半个 */
  height: 26px;
  overflow: hidden;
}
/* 「定位」与各维度的批量添加按钮同一族外观；定位是只有图标的圆钮，用强调色，排在计数左边 */
.batch-add-btn,
.locate-btn {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  flex-shrink: 0;
  height: 26px;
  box-sizing: border-box;
  padding: 0 10px 0 7px;
  border: 1px solid color-mix(in srgb, var(--fc) 32%, transparent);
  border-radius: 13px;
  background: var(--color-bg-primary);
  font-size: 12px;
  color: color-mix(in srgb, var(--fc) 72%, var(--color-text-primary));
  white-space: nowrap;
  transition: background-color var(--motion-fast) ease, border-color var(--motion-fast) ease;
}
.batch-add-btn:hover,
.batch-add-btn.on,
.locate-btn:hover {
  background: color-mix(in srgb, var(--fc) 14%, var(--color-bg-primary));
  border-color: color-mix(in srgb, var(--fc) 60%, transparent);
}
.batch-add-btn:focus-visible,
.locate-btn:focus-visible { outline: 2px solid var(--fc); outline-offset: -2px; }
.batch-add-btn.clipped { visibility: hidden; }
.locate-btn {
  --fc: var(--color-accent);
  justify-content: center;
  width: 26px;
  padding: 0;
  cursor: pointer;
}
.locate-btn .el-icon { transition: scale var(--motion-fast) var(--ease-out); }
.locate-btn:active .el-icon { scale: 0.86; }
/* 选中项都没显示：按钮留在原位、变淡，悬停不变色 */
.locate-btn.is-disabled,
.locate-btn.is-disabled:hover {
  opacity: 0.45;
  cursor: default;
  background: var(--color-bg-primary);
  border-color: color-mix(in srgb, var(--fc) 32%, transparent);
}
.locate-btn.is-disabled:active .el-icon { scale: 1; }
.batch-popover-title { margin-bottom: 8px; font-size: 12px; line-height: 1.5; color: var(--color-text-secondary); }
.selection-count { flex-shrink: 0; font-weight: 600; color: var(--color-text-primary); }
.selection-total { flex-shrink: 0; }
.context-actions { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }
.context-actions :deep(.el-button + .el-button) { margin-left: 0; }
.filter-entry, .clear-filters-action { flex-shrink: 0; }
.filter-details { display: flex; flex-direction: column; align-items: flex-start; gap: 12px; max-height: min(60vh, 420px); overflow-y: auto; }
.filter-detail { display: grid; grid-template-columns: 42px minmax(0, 1fr); gap: 8px; width: 100%; }
.filter-detail > span:last-child { overflow-wrap: anywhere; }
@container (max-width: 680px) {
  .filter-chip, .selection-total, .delete-action { display: none; }
}
@container (max-width: 480px) {
  .manage-tags-action, .hidden-selection, .clear-filters-action { display: none; }
  .selection-count { flex-shrink: 1; }
}
</style>
