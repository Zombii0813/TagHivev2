<template>
  <!-- 外观与 UI-08-03 文件卡片统一（共用样式见 styles/cards.css 的 .th-card）：卡片透明，
       圆角与阴影画在封面上，悬停时封面上浮，选中时整卡浅色底。单击选中（详情栏显示目录），双击进入 -->
  <div
    class="folder-card"
    :class="['th-card', { 'drop-active': isDropActive, selected, active: selected }]"
    :title="dir.name"
    :style="cardStyle"
    draggable="true"
    @click="emit('select', dir, $event)"
    @dblclick="emit('open', dir)"
    @contextmenu.prevent="emit('contextmenu', dir, $event)"
    @dragstart="handleDragStart"
    @dragend="handleDragEnd"
    @dragenter="handleDragOver"
    @dragover="handleDragOver"
    @dragleave="handleDragLeave"
    @drop="handleDrop"
  >
    <div class="cover">
      <!-- 自定义封面 / 2x2 拼图 / 文件夹图标；缩略图生成好之后自动换上，不必进出目录刷新 -->
      <FolderCover :dir="dir" :cell-size="GRID_COVER_SIZE" :icon-size="52" />

      <!-- 文件夹角标，区分于文件卡片 -->
      <div class="folder-badge">
        <el-icon :size="14"><FolderOpened /></el-icon>
      </div>
    </div>

    <div class="card-title">{{ dir.name }}</div>
    <div class="card-meta">
      <span class="count">{{ dir.file_count }} 项</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { FolderOpened } from '@element-plus/icons-vue'
import FolderCover from './FolderCover.vue'
import type { ChildDir } from '../types'
import { CARD_GAP, CARD_PADDING, GRID_COVER_SIZE } from '../utils/cardLayout'
import {
  setItemDragData,
  clearItemDragState,
  hasItemDrag,
  getItemDrag,
  itemDropEffect,
} from '../utils/dragItems'

const props = defineProps<{
  dir: ChildDir
  /** 卡片宽度（像素），即卡片大小滑块的值；高度与文件卡片相同（utils/cardLayout.ts 的 fileCardHeight） */
  size?: number
  /** 是否为选中的目录（详情栏正在显示它） */
  selected?: boolean
}>()

const emit = defineEmits<{
  // 单击：选中目录（BrowserView 延迟处理，双击进入时取消）
  select: [dir: ChildDir, evt: MouseEvent]
  // 双击进入目录
  open: [dir: ChildDir]
  contextmenu: [dir: ChildDir, evt: MouseEvent]
  // 有文件/文件夹拖放到本目录卡片上；copy 由 Ctrl/Cmd 决定
  'item-drop': [payload: { targetPath: string; copy: boolean }]
}>()

// 拖拽悬停高亮
const isDropActive = ref(false)

// ─── 拖拽：本卡片作为「文件夹」拖拽源 ──────────────────────────
function handleDragStart(event: DragEvent) {
  setItemDragData(event, {
    kind: 'folder',
    folderPath: props.dir.path,
    label: props.dir.name,
  })
}

function handleDragEnd() {
  clearItemDragState()
  isDropActive.value = false
}

// ─── 拖拽：本卡片作为放置目标 ─────────────────────────────────
// 与 FolderTreeNode 同构：hasItemDrag 读 dataTransfer.types（drop 前唯一可靠的
// 来源判定），getItemDrag 读模块级兜底（部分场景 types 取不到）。
function handleDragOver(event: DragEvent) {
  if (!hasItemDrag(event) && !getItemDrag()) return
  const drag = getItemDrag()
  // 文件夹拖到自身上不允许
  if (drag?.kind === 'folder' && drag.folderPath === props.dir.path) return
  event.preventDefault()
  // 阻止冒泡到 .explorer-scroll 的空白区落点，否则会同时高亮两处
  event.stopPropagation()
  isDropActive.value = true
  if (event.dataTransfer) {
    event.dataTransfer.dropEffect = itemDropEffect(event)
  }
}

function handleDragLeave(event: DragEvent) {
  // 在卡片内部子元素之间移动也会触发 dragleave，此时不应撤掉高亮
  const to = event.relatedTarget as Node | null
  const el = event.currentTarget as HTMLElement
  if (to && el.contains(to)) return
  isDropActive.value = false
}

function handleDrop(event: DragEvent) {
  if (!hasItemDrag(event) && !getItemDrag()) return
  event.preventDefault()
  event.stopPropagation()
  isDropActive.value = false
  emit('item-drop', { targetPath: props.dir.path, copy: event.ctrlKey || event.metaKey })
}

// 卡片样式：宽度跟着卡片大小滑块；内边距与间隔与文件卡片同一来源，两种卡片同屏时高度一致
const cardStyle = computed(() => ({
  ...(props.size ? { width: `${props.size}px`, maxWidth: `${props.size}px` } : {}),
  padding: `${CARD_PADDING}px`,
  gap: `${CARD_GAP}px`,
}))
</script>

<style scoped>
/* 通用外观（透明卡片、封面圆角与阴影、悬停上浮、选中底色）见 styles/cards.css，
   这里只留目录卡片自己的排版 */
.folder-card {
  width: 100%;
}

/* 方形封面框：与文件卡片同样大小（边长 = 卡片宽 - 边框 2 - 内边距 * 2） */
.cover {
  width: 100%;
  aspect-ratio: 1;
}

/* 拖拽悬停：作为放置目标时虚线描边加浅色底 */
.folder-card.drop-active {
  border-color: var(--color-accent);
  border-style: dashed;
  background: var(--color-accent-light);
}

/* 左上角文件夹角标，区分于文件卡片 */
.folder-badge {
  position: absolute;
  top: 6px;
  left: 6px;
  z-index: 1;
  width: 24px;
  height: 24px;
  border-radius: var(--radius-sm);
  display: flex;
  align-items: center;
  justify-content: center;
  color: #fff;
  background: rgba(99, 102, 241, 0.85);
  box-shadow: var(--shadow-sm);
  backdrop-filter: blur(4px);
  pointer-events: none;
}

/* 目录名一行，超出省略 */
.card-title {
  white-space: nowrap;
  text-overflow: ellipsis;
}
</style>
