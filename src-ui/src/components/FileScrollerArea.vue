<template>
  <!-- Grid 模式 -->
  <RecycleScroller
    v-if="viewMode === 'grid'"
    ref="scrollerInst"
    class="scroller grid-view"
    role="listbox" aria-label="文件" aria-multiselectable="true"
    :items="gridRows"
    :item-size="gridItemHeight"
    key-field="rowIndex"
    @scroll-end="$emit('load-more')"
  >
    <!-- before / after 随列表一起滚动（媒体库的取值页头、交叉筛选条、空状态放在这里） -->
    <template v-if="$slots.before" #before><slot name="before" /></template>
    <template #default="{ item: row }">
    <div class="grid-row" :style="gridRowStyle">
      <div
        v-for="file in row.files"
        :key="file.id"
        class="grid-cell"
        :class="{ 'file-drop-active': activeDropFileId === file.id }"
        :style="cellDropStyle(file.id)"
        :data-file-id="file.id"
        :data-flip-key="`f:${file.id}`"
        role="option"
        :aria-label="file.name"
        :aria-selected="selectedIds.has(file.id)"
        :tabindex="fileTabIndex(file.id)"
        @keydown="handleFileKey(file, $event)"
        draggable="true"
        @dragstart="$emit('file-dragstart', file, $event)"
        @dragend="$emit('file-dragend')"
        @dragover.prevent.stop="$emit('file-drag-over', file.id, $event)"
        @dragleave="$emit('file-drag-leave', file.id)"
        @drop.prevent.stop="$emit('file-drop', file, $event)"
      >
        <FileCard
          v-if="cardVariant === 'file'"
          :file="file"
          :selected="selectedIds.has(file.id)"
          :active="fileStore.activeId === file.id"
          :multi-select="multiSelectMode"
          :size="gridItemWidth"
          @click="$emit('file-click', file.id, $event)"
          @checkbox-click="(id: number) => $emit('checkbox-click', id)"
          @dblclick="$emit('file-dblclick', file)"
          @contextmenu.prevent="$emit('file-contextmenu', file, $event)"
        />
        <!-- 媒体库里换成媒体卡片；拖放仍由外层单元格接管，与文件卡片完全一致 -->
        <MediaCard
          v-else
          :file="file"
          :variant="cardVariant"
          :selected="selectedIds.has(file.id)"
          :active="fileStore.activeId === file.id"
          :multi-select="multiSelectMode"
          :drop-active="activeDropFileId === file.id"
          :width="gridItemWidth"
          @click="$emit('file-click', file.id, $event)"
          @checkbox-click="(id: number) => $emit('checkbox-click', id)"
          @dblclick="$emit('file-dblclick', file)"
          @contextmenu.prevent="$emit('file-contextmenu', file, $event)"
        />
        <div
          v-if="activeDropFileId === file.id && dragTagMeta"
          class="tag-drop-badge"
        >
          <span class="tag-drop-badge-plus">+</span>
          <span v-if="dragTagMeta.icon" class="tag-drop-badge-icon">{{ dragTagMeta.icon }}</span>
          <span v-else class="tag-drop-badge-dot"></span>
          <span class="tag-drop-badge-name">{{ dragTagMeta.name }}</span>
        </div>
      </div>
    </div>
    </template>
    <template v-if="$slots.after" #after><slot name="after" /></template>
  </RecycleScroller>

  <!-- List 模式 -->
  <RecycleScroller
    v-else
    ref="scrollerInst"
    class="scroller list-view"
    role="listbox" aria-label="文件" aria-multiselectable="true"
    :items="files"
    :item-size="LIST_ITEM_SIZE"
    key-field="id"
    @scroll-end="$emit('load-more')"
  >
    <template v-if="$slots.before" #before><slot name="before" /></template>
    <template #default="{ item }">
    <div
      class="list-drop-target"
      :data-file-id="item.id"
      role="option"
      :aria-label="item.name"
      :aria-selected="selectedIds.has(item.id)"
      :tabindex="fileTabIndex(item.id)"
      @keydown="handleFileKey(item, $event)"
      :class="{ 'file-drop-active': activeDropFileId === item.id }"
      :style="cellDropStyle(item.id)"
      draggable="true"
      @dragstart="$emit('file-dragstart', item, $event)"
      @dragend="$emit('file-dragend')"
      @dragover.prevent.stop="$emit('file-drag-over', item.id, $event)"
      @dragleave="$emit('file-drag-leave', item.id)"
      @drop.prevent.stop="$emit('file-drop', item, $event)"
    >
      <FileListItem
        :file="item"
        :selected="selectedIds.has(item.id)"
        @click="$emit('file-click', item.id, $event)"
        @dblclick="$emit('file-dblclick', item)"
        @contextmenu.prevent="$emit('file-contextmenu', item, $event)"
      />
      <div
        v-if="activeDropFileId === item.id && dragTagMeta"
        :class="['tag-drop-badge', listBadgeModifier ? 'tag-drop-badge--list' : '']"
      >
        <span class="tag-drop-badge-plus">+</span>
        <span v-if="dragTagMeta.icon" class="tag-drop-badge-icon">{{ dragTagMeta.icon }}</span>
        <span v-else class="tag-drop-badge-dot"></span>
        <span class="tag-drop-badge-name">{{ dragTagMeta.name }}</span>
      </div>
    </div>
    </template>
    <template v-if="$slots.after" #after><slot name="after" /></template>
  </RecycleScroller>
</template>

<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useFileNavigation } from '../composables/useFileNavigation'
import { useFileStore } from '../stores/files'
const fileStore = useFileStore()
import { RecycleScroller } from 'vue-virtual-scroller'
import FileCard from './FileCard.vue'
import FileListItem from './FileListItem.vue'
import MediaCard from './library/MediaCard.vue'
import type { CardStyle, FileSummary } from '../types'
import type { TagDragMeta } from '../utils/drag'
import type { CSSProperties } from 'vue'

interface GridRow {
  rowIndex: number
  files: FileSummary[]
}

const props = withDefaults(defineProps<{
  viewMode: 'grid' | 'list'
  files: FileSummary[]
  gridRows: GridRow[]
  gridItemHeight: number
  gridItemWidth: number
  gridRowStyle: CSSProperties
  gridCellStyle: CSSProperties
  selectedIds: Set<number>
  multiSelectMode: boolean
  activeDropFileId: number | null
  dragTagMeta: TagDragMeta | null
  /** list 模式下 badge 是否使用 --list 修饰类（all 模式为 true） */
  listBadgeModifier?: boolean
  /** 网格里用哪种卡片：file 是通用的文件卡片，其余是媒体库的媒体卡片（按卡片样式的封面比例） */
  cardVariant?: 'file' | CardStyle
}>(), {
  cardVariant: 'file',
})

/** 列表行高固定为紧凑密度：FileListItem 40px 行盒 + 上下各 4px 外边距 */
const LIST_ITEM_SIZE = 48
/** 列表行盒上下的外边距（FileListItem 的 margin），行本体不含这一段 */
const LIST_ROW_MARGIN = 4

const emit = defineEmits<{
  (e: 'file-click', fileId: number, evt: MouseEvent): void
  (e: 'file-dblclick', file: FileSummary): void
  (e: 'file-contextmenu', file: FileSummary, evt: MouseEvent): void
  (e: 'file-drag-over', fileId: number, evt: DragEvent): void
  (e: 'file-drag-leave', fileId: number): void
  (e: 'file-drop', file: FileSummary, evt: DragEvent): void
  (e: 'file-dragstart', file: FileSummary, evt: DragEvent): void
  (e: 'file-dragend'): void
  (e: 'checkbox-click', fileId: number): void
  (e: 'load-more'): void
}>()

// grid/list 两个 RecycleScroller 由 v-if/v-else 互斥，同时只挂载一个，故共用同名 ref。
// RecycleScroller 非 pageMode 时其根元素即滚动容器，直接存取 $el.scrollTop 即可，
// 无需绕 scrollToPosition（内部实现等价）。
// updateVisibleItems 是 RecycleScroller 实例上的方法：按当前滚动位置立即补齐可见行
const scrollerInst = ref<{
  $el?: HTMLElement
  scrollToItem?: (index: number) => void
  updateVisibleItems?: (checkItem: boolean, checkPositionDiff?: boolean) => void
} | null>(null)

const columnCount = () => props.viewMode === 'grid' ? Math.max(1, props.gridRows[0]?.files.length ?? 1) : 1

/**
 * 把第 index 个文件所在的行滚到视口顶部。
 *
 * RecycleScroller 自带的 scrollToItem 按「行号 × 行高」定位，不知道列表前面
 * 还有 before 插槽的内容；有插槽时自己算位置，把那段高度补上。
 */
function scrollToFile(index: number) {
  const scroller = scrollerInst.value
  if (!scroller) return
  const row = Math.floor(index / columnCount())
  const el = scroller.$el
  const before = getBeforeHeight()
  if (el && before > 0) {
    el.scrollTop = before + row * (props.viewMode === 'grid' ? props.gridItemHeight : LIST_ITEM_SIZE)
  } else {
    scroller.scrollToItem?.(row)
  }
}

const { fileTabIndex, handleFileKey } = useFileNavigation(
  file => emit('file-dblclick', file),
  scrollToFile,
  columnCount,
)

/** 读取当前滚动位置（像素）；容器未挂载时返回 0 */
function getScrollTop(): number {
  return scrollerInst.value?.$el?.scrollTop ?? 0
}

/**
 * 设置滚动位置（像素）。注意：需在列表数据就位、容器已撑高后调用，否则会被夹到 0。
 *
 * @param top 新的滚动位置
 * @param options.sync 为 true 时立即按新位置补齐可见行：RecycleScroller 自己要等下一个
 *   requestAnimationFrame 才补，大幅改滚动位置时会空白一帧（详情栏开合的 FLIP 需要同帧出齐）
 */
function setScrollTop(top: number, options?: { sync?: boolean }) {
  const el = scrollerInst.value?.$el
  if (!el) return
  el.scrollTop = top
  if (options?.sync) scrollerInst.value?.updateVisibleItems?.(false)
}

/**
 * 列表前插槽（媒体库的取值页头、交叉筛选条等）的高度；没有插槽时为 0。
 *
 * before 与 after 插槽同名同类，before 只在它存在时排在第一个子元素；没有时第一个子元素是列表本身。
 */
function getBeforeHeight(): number {
  return scrollerInst.value?.$el?.querySelector<HTMLElement>(':scope > .vue-recycle-scroller__slot:first-child')?.offsetHeight ?? 0
}

/**
 * 当前视图的行几何量，用来算出任意一个文件在滚动内容里的位置（UI-07 的「定位」）：
 * 第 index 个文件的行号是 floor(index / columns)，卡片本体的顶边是 top + 行号 × rowHeight + inset，
 * 高度是 rowHeight − inset × 2。
 *
 * top 直接量列表本体相对滚动容器的偏移，一次包含 before 插槽（媒体库的页头、交叉筛选条）
 * 与容器自己的内边距（列表视图上下各 8px），不用插槽高度加常量去拼。
 * 只读一次 DOM，选中几千项时也不必逐个去量。每次调用按当前的视图与实例现算，不缓存。
 *
 * @returns 行几何量；容器还没挂载时为 null
 */
function getRowGeometry(): { top: number; rowHeight: number; columns: number; inset: number } | null {
  const el = scrollerInst.value?.$el
  const wrapper = el?.querySelector<HTMLElement>(':scope > .vue-recycle-scroller__item-wrapper')
  if (!el || !wrapper) return null
  // 滚动容器是定位元素时 offsetTop 就是相对它的偏移（不受滚动影响）；否则按视口坐标换算
  const top = wrapper.offsetParent === el
    ? wrapper.offsetTop
    : wrapper.getBoundingClientRect().top - el.getBoundingClientRect().top - el.clientTop + el.scrollTop
  if (props.viewMode === 'grid') {
    // 行上下的留白以行样式为准（BrowserView 的 ROW_PADDING_Y），不在这里另记一份
    const inset = parseFloat(String(props.gridRowStyle.paddingTop ?? 0)) || 0
    return { top, rowHeight: props.gridItemHeight, columns: columnCount(), inset }
  }
  return { top, rowHeight: LIST_ITEM_SIZE, columns: 1, inset: LIST_ROW_MARGIN }
}

/**
 * 滚动容器的视口：当前滚动位置、可视高度、最大可滚动位置。
 *
 * @returns 视口；容器还没挂载时为 null
 */
function getViewport(): { scrollTop: number; height: number; maxScroll: number } | null {
  const el = scrollerInst.value?.$el
  if (!el) return null
  return { scrollTop: el.scrollTop, height: el.clientHeight, maxScroll: Math.max(0, el.scrollHeight - el.clientHeight) }
}

defineExpose({ getScrollTop, setScrollTop, scrollToFile, getBeforeHeight, getRowGeometry, getViewport })

// before 插槽（取值页头、交叉筛选条）的高度会在列表数据不变时自己变化（交叉筛选条收窄后行数变少）。
// RecycleScroller 只在滚动、换数据、容器变尺寸时重算可见行，这里在插槽高度变化时补算一次，
// 否则列表上移后视口里会留空白，触底加载也不触发
let beforeObserver: ResizeObserver | null = null

/** 观察当前 RecycleScroller 的 before 插槽；没有插槽或环境不支持 ResizeObserver 时什么都不做 */
function observeBeforeSlot() {
  beforeObserver?.disconnect()
  beforeObserver = null
  const el = scrollerInst.value?.$el?.querySelector<HTMLElement>(':scope > .vue-recycle-scroller__slot:first-child')
  if (!el || typeof ResizeObserver === 'undefined') return
  let height = el.offsetHeight
  beforeObserver = new ResizeObserver(() => {
    if (el.offsetHeight === height) return
    height = el.offsetHeight
    scrollerInst.value?.updateVisibleItems?.(false)
  })
  beforeObserver.observe(el)
}

// 网格与列表各是一个 RecycleScroller，切换视图时实例会换
watch(scrollerInst, () => { void nextTick(observeBeforeSlot) }, { flush: 'post' })
onBeforeUnmount(() => beforeObserver?.disconnect())

// 把拖拽中的标签颜色作为 CSS 变量注入到当前作为 drop 目标的单元格上，
// 让 drop 高亮（外发光、轮廓、徽章背景）都用该标签颜色，便于一眼识别正在添加的是哪个标签。
function cellDropStyle(fileId: number): CSSProperties {
  const isActive = props.activeDropFileId === fileId
  const tagColor = props.dragTagMeta?.color || '#409EFF'
  if (props.viewMode === 'grid') {
    return isActive
      ? { ...props.gridCellStyle, '--tag-color': tagColor } as CSSProperties
      : props.gridCellStyle
  }
  return isActive ? ({ '--tag-color': tagColor } as CSSProperties) : {}
}
</script>
