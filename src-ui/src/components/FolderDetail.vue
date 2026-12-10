<template>
  <!-- UI-09-07 目录详情区：资源管理器模式下单击（或右键）目录卡片时代替文件详情。
       排版与文件详情一致：预览、名称与属性表、下方的功能区块 -->
  <div
    v-if="dir"
    class="folder-detail"
  >
    <!-- 目录封面预览：与目录卡片同一份封面（自定义封面或 2x2 拼图），方形、圆角带阴影；
         点击（或聚焦后 Enter/空格）打开封面弹窗 -->
    <div class="folder-preview">
      <div
        class="folder-preview-box"
        role="button"
        :tabindex="busy ? -1 : 0"
        :aria-disabled="busy"
        aria-label="更换封面"
        title="更换封面"
        @click="openCoverPicker"
        @keydown.enter.prevent="openCoverPicker"
        @keydown.space.prevent="openCoverPicker"
      >
        <FolderCover :dir="dir" :cell-size="GRID_COVER_SIZE" solo-size="xl-fit" :icon-size="64" />
      </div>
    </div>

    <div class="info">
      <h3 class="name" :title="dir.name">{{ dir.name }}</h3>

      <!-- 属性表：两列网格，属性名一列、值一列，所有值的左缘对齐 -->
      <div class="meta-list">
        <div class="meta-item">
          <span class="label">类型</span>
          <span class="value">文件夹</span>
        </div>
        <div class="meta-item">
          <span class="label">内容</span>
          <span class="value">{{ countText }}</span>
        </div>
        <div class="meta-item">
          <span class="label">含子目录</span>
          <span class="value">{{ deepText }}</span>
        </div>
        <div class="meta-item">
          <span class="label">路径</span>
          <div class="value path-cell">
            <span
              class="value-link path-value"
              role="button"
              tabindex="0"
              title="在系统文件管理器中打开"
              @click="openInSystem"
              @keydown.enter.prevent="openInSystem"
              @keydown.space.prevent="openInSystem"
            >{{ dir.path }}</span>
            <!-- 与文件详情（UI-09-04）同一套：完整路径用气泡展示，不改变详情栏布局 -->
            <div class="path-actions">
              <el-popover
                :visible="pathPopoverVisible"
                placement="bottom-end"
                width="auto"
                :offset="6"
                :persistent="false"
                popper-class="detail-path-popover"
              >
                <template #reference>
                  <button
                    type="button"
                    class="path-btn"
                    aria-label="展开路径"
                    :aria-expanded="pathPopoverVisible"
                    :title="pathPopoverVisible ? undefined : '展开路径'"
                    @click="togglePathPopover"
                    @mouseenter="cancelPathHide"
                    @mouseleave="schedulePathHide"
                    @focusout="handlePathFocusOut"
                    @keydown.esc.stop="hidePathPopover"
                  ><el-icon><View /></el-icon></button>
                </template>
                <div
                  ref="pathPopoverBodyRef"
                  class="path-popover-body"
                  tabindex="-1"
                  @mouseenter="cancelPathHide"
                  @mouseleave="schedulePathHide"
                  @keydown.esc.stop="hidePathPopover"
                >{{ dir.path }}</div>
              </el-popover>
              <button type="button" class="path-btn" aria-label="复制路径" title="复制路径" @click="copyPath">
                <el-icon><CopyDocument /></el-icon>
              </button>
            </div>
          </div>
        </div>
        <div class="meta-item">
          <span class="label">修改时间</span>
          <span class="value">{{ timeText }}</span>
        </div>
      </div>
    </div>

    <!-- 封面：只留一个「更换封面」，其余命令都在弹窗里 -->
    <div class="folder-cover-section">
      <el-button size="small" :icon="Picture" :disabled="busy" @click="openCoverPicker">更换封面</el-button>
    </div>

    <!-- DLG-09 目录封面弹窗：上传条（本地图片 / 重置封面）+ 目录里（含子目录）图片与视频的网格 -->
    <FolderCoverDialog
      v-model="showCoverPicker"
      :folder-path="pickerDirPath"
      :cover-path="dir.cover_path"
      :busy="busy"
      @pick="handleCoverPick"
      @reset="handleCoverReset"
    />
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { CopyDocument, Picture, View } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { invoke } from '@tauri-apps/api/core'
import FolderCover from './FolderCover.vue'
import FolderCoverDialog from './FolderCoverDialog.vue'
import { folderApi } from '../api/folders'
import { usePathPopover } from '../composables/usePathPopover'
import { useAppStore } from '../stores/app'
import { useFileStore } from '../stores/files'
import type { FolderInfo } from '../types'
import { GRID_COVER_SIZE } from '../utils/cardLayout'
import { workspaceOfPath } from '../utils/libraryDisplay'

const fileStore = useFileStore()
const appStore = useAppStore()
// 不收 props，直接读 store：与 DetailPanel 一样跟随当前标签页选中的目录
const dir = computed(() => fileStore.activeFolder)

// ── 统计信息：子目录数、文件数、含子目录的文件数与大小、修改时间 ──
const info = ref<FolderInfo | null>(null)
const infoLoading = ref(false)
const infoFailed = ref(false)
// 发起请求时的目录路径：快速切换目录时丢弃过期响应
let requestPath: string | null = null

/**
 * 读取目录统计；目录变了时立即读，直接子文件数变了时防抖后重读（见下方 watch）。
 *
 * @param path 目录路径；为空时只清空
 * @param keepCurrent 为真时读到之前保留已显示的统计（同一目录的刷新），不闪回「读取中…」
 */
async function loadInfo(path: string | null | undefined, keepCurrent = false) {
  if (!keepCurrent || info.value?.path !== path) info.value = null
  infoFailed.value = false
  requestPath = path ?? null
  if (!path) { infoLoading.value = false; return }
  infoLoading.value = true
  try {
    const result = await folderApi.getInfo(path)
    if (requestPath !== path) return
    info.value = result
  } catch (error) {
    if (requestPath !== path) return
    console.error('Failed to load folder info:', error)
    infoFailed.value = true
  } finally {
    if (requestPath === path) infoLoading.value = false
  }
}

// 直接子文件数变化后等这么久再重读：扫描或外部批量写入时卡片的文件数会连续变化，
// 每变一次就请求一次会反复做子树聚合
const INFO_REFRESH_DELAY = 1000
let infoRefreshTimer: ReturnType<typeof setTimeout> | null = null

/** 取消还没发出的防抖重读 */
function cancelInfoRefresh() {
  if (infoRefreshTimer !== null) {
    clearTimeout(infoRefreshTimer)
    infoRefreshTimer = null
  }
}

// 换了目录：立即读；同一目录的直接子文件数变了：防抖后重读，读到之前保留已显示的统计
watch(
  [() => dir.value?.path, () => dir.value?.file_count],
  ([path, count], previous) => {
    if (path !== previous?.[0]) { cancelInfoRefresh(); void loadInfo(path); return }
    if (count === previous?.[1]) return
    cancelInfoRefresh()
    infoRefreshTimer = setTimeout(() => {
      infoRefreshTimer = null
      void loadInfo(path, true)
    }, INFO_REFRESH_DELAY)
  },
  { immediate: true },
)
onBeforeUnmount(cancelInfoRefresh)

/** 内容：读到统计前先用卡片上的直接文件数 */
const countText = computed(() => {
  if (!dir.value) return ''
  if (info.value) return `${info.value.dir_count} 个子目录 · ${info.value.file_count} 个文件`
  return infoLoading.value ? `${dir.value.file_count} 个文件 · 读取中…` : `${dir.value.file_count} 个文件`
})

/** 含子目录的文件数与总大小 */
const deepText = computed(() => {
  if (info.value) return `${info.value.deep_file_count} 个文件 · ${formatSize(info.value.deep_size)}`
  return infoLoading.value ? '读取中…' : infoFailed.value ? '读取失败' : '-'
})

const timeText = computed(() => {
  if (info.value) return formatDate(info.value.modified_at)
  return infoLoading.value ? '读取中…' : infoFailed.value ? '读取失败' : '-'
})

function formatSize(bytes: number): string {
  if (!bytes) return '0 B'
  const k = 1024
  const sizes = ['B', 'KB', 'MB', 'GB', 'TB']
  const i = Math.min(Math.floor(Math.log(bytes) / Math.log(k)), sizes.length - 1)
  return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i]
}

function formatDate(timestamp: number | null | undefined): string {
  if (!timestamp) return '-'
  return new Date(timestamp * 1000).toLocaleString()
}

// ── 路径：点击在系统文件管理器中打开；行尾展开路径（气泡）与复制路径 ──
const {
  pathPopoverVisible,
  pathPopoverBodyRef,
  togglePathPopover,
  cancelPathHide,
  schedulePathHide,
  hidePathPopover,
  handlePathFocusOut,
} = usePathPopover()

async function openInSystem() {
  const path = dir.value?.path
  if (!path) return
  try {
    await invoke('open_folder', { path })
  } catch (error) {
    console.error('Failed to open folder:', error)
    ElMessage.error(`无法打开目录：${error}`)
  }
}

async function copyPath() {
  const path = dir.value?.path
  if (!path) return
  try { await navigator.clipboard.writeText(path); ElMessage.success('路径已复制') }
  catch { ElMessage.error('复制失败，请展开路径后手动复制') }
}

// ── 封面设置 ──
const busy = ref(false)
const showCoverPicker = ref(false)
// 弹窗打开时针对的目录：弹窗是模态的，开着时选中的目录不会变，这里仍单独记下，设封面时以它为准
const pickerDirPath = ref('')

/** 打开封面弹窗（「更换封面」按钮与点封面预览图） */
function openCoverPicker() {
  const target = dir.value
  if (!target || busy.value) return
  pickerDirPath.value = target.path
  showCoverPicker.value = true
}

/**
 * 给目录设上封面，并就地改写各标签页里这张目录卡片（不整页重载，列表不闪、不回到顶部）。
 *
 * @param folderPath 目录路径
 * @param coverPath 封面文件路径（目录里的文件，或任意本地图片、视频），直接引用，不复制
 */
async function applyCover(folderPath: string, coverPath: string) {
  if (busy.value) return
  busy.value = true
  try {
    // 全局视图下 currentWorkspace 为空：按目录所在的工作区记，便于移除工作区时一并清理
    const workspace = workspaceOfPath(folderPath, appStore.workspaces) ?? appStore.currentWorkspace ?? undefined
    const result = await folderApi.setCover(folderPath, coverPath, workspace || undefined)
    fileStore.patchChildDirCover(result?.folder_path ?? folderPath, result?.cover_path ?? coverPath)
    ElMessage.success('已设置目录封面')
  } catch (error: any) {
    ElMessage.error(error?.response?.data?.detail || '设置封面失败')
  } finally {
    busy.value = false
  }
}

/** 弹窗里选定了封面（目录里的一个文件或本地图片）：关闭弹窗并设为封面 */
async function handleCoverPick(path: string) {
  const folderPath = pickerDirPath.value
  showCoverPicker.value = false
  if (!folderPath) return
  await applyCover(folderPath, path)
}

/** 弹窗里点了「重置封面」：关闭弹窗，去掉自定义封面，卡片回到自动拼图 */
async function handleCoverReset() {
  const folderPath = pickerDirPath.value
  showCoverPicker.value = false
  if (!folderPath || busy.value) return
  busy.value = true
  try {
    await folderApi.clearCover(folderPath)
    fileStore.patchChildDirCover(folderPath, null)
    ElMessage.success('已恢复默认封面')
  } catch (error: any) {
    ElMessage.error(error?.response?.data?.detail || '恢复默认封面失败')
  } finally {
    busy.value = false
  }
}

// 换了目录：收起路径气泡
watch(() => dir.value?.path, hidePathPopover)

// 详情栏滚动时由 DetailPanel 调用，收起路径气泡
defineExpose({ hidePathPopover })
</script>

<style scoped>
/* 与 DetailPanel 的文件详情同一套排版（scoped 样式不能共享，这里照抄需要的部分） */
.folder-detail {
  display: flex;
  flex-direction: column;
}

.folder-detail > * {
  flex-shrink: 0;
}

/* 内容浮现：与文件详情的属性区、标签区同一动画 */
@keyframes folder-detail-in {
  from { opacity: 0.25; translate: 0 6px; }
}

.info,
.folder-cover-section {
  animation: folder-detail-in var(--motion-base) var(--ease-out) backwards;
}

.info { animation-delay: 30ms; }
.folder-cover-section { animation-delay: 80ms; }

/* ── 封面预览：宽度铺满详情栏的底色条，中间是与卡片同样裁剪的方形封面 ── */
.folder-preview {
  width: 100%;
  padding: 16px;
  box-sizing: border-box;
  background: var(--color-bg-tertiary);
  display: flex;
  justify-content: center;
}

.folder-preview-box {
  position: relative;
  width: min(100%, 280px);
  aspect-ratio: 1;
  border-radius: 10px;
  overflow: hidden;
  background: linear-gradient(160deg, var(--color-bg-tertiary), var(--color-bg-secondary));
  box-shadow: var(--shadow-md);
}

/* ── 区块：属性区与封面设置同一套内边距，之间 1px 分隔线 ── */
.info,
.folder-cover-section {
  padding: 14px 16px;
  border-bottom: 1px solid var(--color-border);
}

.folder-cover-section {
  border-bottom: none;
  padding-bottom: 20px;
}

.name {
  font-size: 15px;
  font-weight: 600;
  line-height: 1.45;
  color: var(--color-text-primary);
  margin: 0 0 12px 0;
  word-break: break-all;
}

/* ── 属性表：两列网格，属性名列按最长的那个定宽，所有值左缘对齐 ── */
.meta-list {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  column-gap: 6px;
  row-gap: 4px;
  align-items: baseline;
  line-height: 1.6;
}

.meta-item {
  display: contents;
}

.label {
  font-size: 12px;
  color: var(--color-text-tertiary);
  white-space: nowrap;
}

.value {
  min-width: 0;
  text-align: left;
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  color: var(--color-text-primary);
  overflow-wrap: anywhere;
  word-break: break-word;
  padding: 2px 6px;
  border-radius: 6px;
}

/* 可点击字段：常态与普通文字一致，悬停时浮出圆角渐变背景 */
.value-link {
  position: relative;
  isolation: isolate;
  cursor: pointer;
  max-width: fit-content;
}

.value-link::before {
  content: '';
  position: absolute;
  inset: 0;
  z-index: -1;
  border-radius: 6px;
  background: linear-gradient(
    135deg,
    var(--color-accent-light) 0%,
    var(--color-bg-hover) 100%
  );
  box-shadow: 0 0 0 1px var(--color-accent-light);
  opacity: 0;
  transition: opacity 0.18s ease;
}

.value-link:hover::before,
.value-link:focus-visible::before {
  opacity: 1;
}

.value-link:focus-visible {
  outline: none;
}

/* ── 路径一行：单行省略的路径，行尾两个图标按钮 ── */
.path-cell {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 0;
}

.path-value {
  flex: 0 1 auto;
  min-width: 0;
  padding: 2px 6px;
  border-radius: 6px;
  overflow: hidden;
  white-space: nowrap;
  text-overflow: ellipsis;
}

.path-actions {
  display: flex;
  flex-shrink: 0;
  gap: 2px;
  margin-left: auto;
}

.path-btn {
  width: 24px;
  height: 24px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--color-text-tertiary);
  display: inline-grid;
  place-items: center;
  font-size: 14px;
  cursor: pointer;
  transition: background-color var(--motion-fast) ease, color var(--motion-fast) ease;
}

.path-btn:hover,
.path-btn:focus-visible,
.path-btn[aria-expanded='true'] {
  background: var(--color-bg-hover);
  color: var(--color-accent);
  outline: none;
}

/* ── 封面：点预览图也能更换封面 ── */
.folder-preview-box[role='button'] {
  cursor: pointer;
  transition: box-shadow var(--motion-fast) ease;
}

.folder-preview-box[role='button']:hover,
.folder-preview-box[role='button']:focus-visible {
  box-shadow: var(--shadow-md), 0 0 0 2px var(--color-accent);
  outline: none;
}

.folder-preview-box[aria-disabled='true'] {
  cursor: default;
}
</style>
