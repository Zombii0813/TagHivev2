<template>
  <!-- DLG-09 目录封面弹窗：版式参考 DLG-19（CoverPickerDialog）。
       顶部上传条：左边「从本地选择图片…」，右端「重置封面」；
       下方列出目录里（含子目录）的图片与视频，可按名称搜索，当前封面高亮，点一个设为封面。
       选中的文件直接引用路径，不裁剪、不上传；Ctrl+V 粘贴的图片先按目录卡片比例（1:1）裁剪，
       确认后上传进 covers/ 再设为封面 -->
  <el-dialog
    :model-value="modelValue"
    title="更换封面"
    width="min(720px, 94vw)"
    append-to-body
    destroy-on-close
    class="folder-cover-dialog"
    :close-on-click-modal="!uploading"
    :close-on-press-escape="!uploading && !pending"
    :show-close="!uploading"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <div class="cover-upload-bar">
      <el-button
        size="small"
        :icon="Upload"
        :disabled="busy || uploading || choosingLocal"
        @click="chooseLocal"
      >从本地选择图片…</el-button>
      <span class="upload-hint" aria-live="polite">{{ uploadHint }}</span>
      <el-button
        class="reset-btn"
        size="small"
        :icon="RefreshLeft"
        :disabled="busy || uploading || !canReset"
        :title="canReset ? '恢复默认封面' : '已是默认封面'"
        @click="emit('reset')"
      >重置封面</el-button>
    </div>
    <p v-if="uploadError" class="upload-error" role="alert">{{ uploadError }}</p>

    <!-- 粘贴的图片：本地 blob 地址，在这里裁剪，确认后才上传并设为封面，取消回到选图。
         焦点在这里时 Esc 退出裁剪（不关弹窗）；焦点在容器本身或裁剪选框上时 Enter 直接确认 -->
    <div
      v-if="pending"
      ref="previewRef"
      class="cover-paste-preview"
      role="group"
      aria-label="裁剪封面"
      tabindex="-1"
      @keydown.esc.stop.prevent="cancelPending"
      @keydown.enter.self.prevent="confirmPending"
    >
      <div class="paste-preview-stage" :class="{ cropping }">
        <CoverCropper
          v-if="cropping && pending.url"
          ref="cropperRef"
          :src="pending.url"
          :ratio="FOLDER_COVER_RATIO"
          @load="onPreviewLoad"
          @error="onPreviewError"
          @confirm="confirmPending"
        />
        <span v-else class="paste-preview-broken">无法预览这张图片</span>
      </div>
      <div class="paste-preview-side">
        <p class="paste-preview-title">{{ cropping ? '裁剪封面' : '用这张图片做封面？' }}</p>
        <p class="paste-preview-meta">{{ previewBroken ? '无法预览，仍可尝试上传' : previewMeta }}</p>
        <p v-if="cropping" class="paste-preview-meta">比例 {{ ratioLabel }}，拖动或滚轮调整选框</p>
        <div class="paste-preview-actions">
          <el-button
            type="primary"
            size="small"
            :loading="uploading"
            :disabled="busy || !cropReady"
            @click="confirmPending"
          >设为封面</el-button>
          <el-button size="small" :disabled="uploading" @click="cancelPending">取消</el-button>
        </div>
      </div>
    </div>

    <!-- 裁剪时用 v-show 藏起选图部分：搜索词与已载入的缩略图都留着，取消后回到原处 -->
    <div v-show="!pending" class="cover-picker-toolbar">
      <span class="cover-picker-note" aria-live="polite">{{ noteText }}</span>
      <el-input
        v-model="keyword"
        size="small"
        clearable
        :prefix-icon="Search"
        placeholder="搜索图片或视频..."
        aria-label="按名称搜索"
        class="cover-picker-search"
      />
    </div>

    <div v-show="!pending" class="cover-picker-body">
      <div v-if="loading && !files.length" class="cover-picker-status">加载中…</div>
      <div v-else-if="failed" class="cover-picker-status">读取失败</div>
      <div v-else-if="!files.length" class="cover-picker-status">{{ emptyText }}</div>
      <div v-else class="cover-picker-grid" :class="{ loading }">
        <button
          v-for="file in files"
          :key="file.id"
          type="button"
          class="cover-picker-cell"
          :class="{ current: isCurrent(file) }"
          :aria-current="isCurrent(file) ? 'true' : undefined"
          :title="file.path"
          :disabled="busy || uploading"
          @click="emit('pick', file.path)"
        >
          <span class="cover-picker-thumb-wrap">
            <ThumbnailImage class="cover-picker-thumb" :file="file" :size="GRID_COVER_SIZE" />
            <span v-if="isCurrent(file)" class="current-badge">当前</span>
          </span>
          <span class="cover-picker-name">{{ relativeName(file) }}</span>
        </button>
      </div>
    </div>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { RefreshLeft, Search, Upload } from '@element-plus/icons-vue'
import { ElMessage } from 'element-plus'
import { invoke } from '@tauri-apps/api/core'
import ThumbnailImage from './ThumbnailImage.vue'
import CoverCropper from './library/CoverCropper.vue'
import { fileApi } from '../api/files'
import { libraryApi } from '../api/library'
import type { FileSummary } from '../types'
import { GRID_COVER_SIZE } from '../utils/cardLayout'
import { cropOutputType, ratioText } from '../utils/coverCrop'
import {
  checkCoverImage, checkCropSource, imageFromClipboardData, isTextPaste, uploadErrorText,
} from '../utils/coverUpload'
import { usePastePreview } from '../composables/usePastePreview'

/** 粘贴图片的裁剪比例：与目录卡片、详情栏封面预览一致（1:1） */
const FOLDER_COVER_RATIO = [1, 1] as const

/** 最多列出的图片与视频数（含子目录，按名称排序） */
const COVER_PICKER_LIMIT = 200
/** 搜索框输入后等这么久再查 */
const SEARCH_DELAY = 200
/** 能作为目录封面的本地文件：与后端 utils/file_types.py 的图片、视频扩展名一致 */
const COVER_EXTENSIONS = new Set([
  'jpg', 'jpeg', 'png', 'gif', 'bmp', 'webp', 'tiff',
  'mp4', 'mov', 'mkv', 'avi', 'wmv', 'flv', 'webm', 'm4v', 'mpg', 'mpeg', '3gp',
  'ts', 'm2ts', 'mts', 'm2v', 'vob', 'rmvb', 'rm', 'asf', 'ogv', 'divx', 'f4v', 'mxf', 'dav',
])

const props = defineProps<{
  modelValue: boolean
  /** 要换封面的目录路径 */
  folderPath: string
  /** 当前自定义封面路径；为空时没有自定义封面 */
  coverPath?: string | null
  /** 正在设置或重置封面：按钮与格子禁用 */
  busy?: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [open: boolean]
  /** 选定了封面文件，参数是它的路径（目录里的文件或任意本地图片、视频） */
  pick: [path: string]
  /** 点了「重置封面」：恢复默认拼图 */
  reset: []
}>()

const keyword = ref('')
const files = ref<FileSummary[]>([])
const truncated = ref(false)
const loading = ref(false)
const failed = ref(false)
const choosingLocal = ref(false)
// 请求序号：关窗、换了关键词后，迟到的结果作废
let loadSeq = 0
let searchTimer: ReturnType<typeof setTimeout> | null = null

/** 有自定义封面时才能重置 */
const canReset = computed(() => !!props.coverPath)

const noteText = computed(() => (truncated.value ? `只列出按名称排在前面的 ${COVER_PICKER_LIMIT} 个` : ''))

const emptyText = computed(() => (keyword.value.trim() ? '没有匹配的图片或视频' : '目录里没有图片或视频'))

/**
 * 统一路径写法便于比较：反斜杠换成正斜杠、去掉末尾斜杠、转小写（Windows 路径不分大小写）。
 *
 * @param path 路径
 * @returns 用于比较的路径
 */
function pathKey(path: string): string {
  return path.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase()
}

/** 当前正在用的封面 */
const currentKey = computed(() => (props.coverPath ? pathKey(props.coverPath) : ''))

function isCurrent(file: FileSummary): boolean {
  return !!currentKey.value && pathKey(file.path) === currentKey.value
}

/** 显示相对目录的子路径，看得出图片在哪个子目录里 */
function relativeName(file: FileSummary): string {
  const root = props.folderPath.replace(/\\/g, '/').replace(/\/$/, '')
  const path = file.path.replace(/\\/g, '/')
  return root && path.toLowerCase().startsWith(root.toLowerCase() + '/') ? path.slice(root.length + 1) : file.name
}

/** 取消还没发出的搜索 */
function cancelSearch() {
  if (searchTimer !== null) {
    clearTimeout(searchTimer)
    searchTimer = null
  }
}

/**
 * 读取目录里（含子目录）的图片与视频，最多 COVER_PICKER_LIMIT 个，按名称排序。
 *
 * @param text 按名称过滤的关键词；为空时不过滤
 */
async function loadFiles(text: string) {
  const seq = ++loadSeq
  const root = props.folderPath
  if (!root) return
  loading.value = true
  failed.value = false
  try {
    const result = await fileApi.search({
      text: text || undefined,
      root,
      types: ['image', 'video'],
      sort_by: 'name',
      sort_desc: false,
      limit: COVER_PICKER_LIMIT,
    })
    if (seq !== loadSeq) return
    files.value = result.files
    truncated.value = result.has_more || result.total > result.files.length
  } catch (error) {
    if (seq !== loadSeq) return
    console.error('Failed to load folder cover candidates:', error)
    files.value = []
    truncated.value = false
    failed.value = true
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

// 打开时读一次；关窗时清空，下次打开从头开始
watch(() => props.modelValue, open => {
  cancelSearch()
  if (open) {
    keyword.value = ''
    void loadFiles('')
    return
  }
  loadSeq++
  loading.value = false
  failed.value = false
  files.value = []
  truncated.value = false
}, { immediate: true })

// 关键词变化：防抖后重查（服务端过滤，不受前 200 个的限制）
watch(keyword, value => {
  if (!props.modelValue) return
  cancelSearch()
  searchTimer = setTimeout(() => {
    searchTimer = null
    void loadFiles(value.trim())
  }, SEARCH_DELAY)
})

onBeforeUnmount(() => {
  cancelSearch()
  loadSeq++
  if (typeof document !== 'undefined') document.removeEventListener('paste', handlePaste)
  clearPending()
})

// ── 粘贴图片：先裁剪，确认后上传进 covers/ 再设为封面 ──

const uploading = ref(false)
const uploadError = ref('')
const previewRef = ref<HTMLElement | null>(null)
const {
  pending, previewMeta, previewBroken, stage, cancel, clear: clearPending, confirm, onPreviewLoad, onPreviewError,
} = usePastePreview()

/** 裁剪组件：确认时按选框导出裁好的图 */
const cropperRef = ref<{
  exportCrop: (type: 'image/png' | 'image/jpeg') => Promise<Blob | null>
  ready: boolean
} | null>(null)

/** 正在裁剪：图片能在浏览器里显示；解不了码时原样上传 */
const cropping = computed(() => !previewBroken.value)
const ratioLabel = ratioText(FOLDER_COVER_RATIO)
/** 可以确认：裁剪时要等图片载入、选框就位 */
const cropReady = computed(() => !cropping.value || !!cropperRef.value?.ready)

/** 上传条中间的提示 */
const uploadHint = computed(() => {
  if (uploading.value) return '正在上传…'
  if (pending.value) return '再按 Ctrl+V 可换一张'
  return 'Ctrl+V 粘贴图片'
})

/**
 * 粘贴得到一张图：检查后放进裁剪区；裁剪中再粘贴一次替换当前这张，上传进行中不替换。
 *
 * @param blob 粘贴得到的图片
 */
function stagePastedImage(blob: Blob) {
  if (uploading.value) return
  // 裁剪用的原图只是素材，大小上限放宽，上传的是裁好的图
  const problem = checkCropSource(blob)
  if (problem) {
    uploadError.value = problem
    return
  }
  uploadError.value = ''
  stage(blob)
  // 焦点移到裁剪区：Esc 退出裁剪、Enter 确认
  void nextTick(() => previewRef.value?.focus())
}

/**
 * 弹窗开着时的粘贴：只拦截图片，往搜索框里粘贴文字不受影响。
 *
 * 焦点在输入框里、剪贴板又有文字时（如从 Excel 复制的单元格同时带着位图）按文字粘贴。
 *
 * @param event 粘贴事件
 */
function handlePaste(event: ClipboardEvent) {
  if (uploading.value || props.busy) return
  if (isTextPaste(event.target, event.clipboardData)) return
  const image = imageFromClipboardData(event.clipboardData)
  if (!image) return
  event.preventDefault()
  stagePastedImage(image)
}

/** 确认裁剪：裁出来、上传并设为封面；失败时保留裁剪区，错误显示在上方，可以重试 */
async function confirmPending() {
  if (uploading.value || props.busy) return
  await confirm(uploadPending)
}

/**
 * 上传待确认的图：能裁剪时按选框裁出来再上传，解不了码时原样上传。
 *
 * @param blob 粘贴的原图
 * @returns 是否上传成功
 */
async function uploadPending(blob: Blob): Promise<boolean> {
  let image = blob
  if (cropping.value) {
    const cropper = cropperRef.value
    // 图片还没载入完、选框还没出来：不确认
    if (!cropper?.ready) return false
    const cropped = await cropper.exportCrop(cropOutputType(blob.type))
    if (!cropped) {
      uploadError.value = '裁剪失败，请换一张图片'
      return false
    }
    image = cropped
  }
  const problem = checkCoverImage(image)
  if (problem) {
    uploadError.value = problem
    return false
  }
  uploading.value = true
  uploadError.value = ''
  try {
    const { path } = await libraryApi.uploadCover(image)
    // 上传期间弹窗被关掉了：不再替用户改封面
    if (props.modelValue) emit('pick', path)
    return true
  } catch (error) {
    console.error('Failed to upload folder cover:', error)
    uploadError.value = uploadErrorText(error)
    return false
  } finally {
    uploading.value = false
  }
}

/** 取消裁剪，回到选图，连同错误提示；上传进行中不响应 */
function cancelPending() {
  if (uploading.value) return
  cancel()
  uploadError.value = ''
}

// 粘贴监听只在弹窗开着时挂上；关窗时清掉裁剪区与错误
watch(() => props.modelValue, open => {
  if (!open) {
    uploadError.value = ''
    clearPending()
  }
  if (typeof document === 'undefined') return
  document.removeEventListener('paste', handlePaste)
  if (open) document.addEventListener('paste', handlePaste)
}, { immediate: true })

/**
 * 本地文件能不能作为目录封面：按扩展名判断是不是图片或视频。
 *
 * @param path 文件路径
 * @returns 是图片或视频时为 true
 */
function isCoverFile(path: string): boolean {
  const name = path.split(/[\\/]/).pop() ?? ''
  const dot = name.lastIndexOf('.')
  return dot > 0 && COVER_EXTENSIONS.has(name.slice(dot + 1).toLowerCase())
}

/** 选择本地任意图片或视频作为封面（Tauri 文件对话框，没有类型过滤，按扩展名拦截），直接引用其路径 */
async function chooseLocal() {
  if (props.busy || choosingLocal.value) return
  choosingLocal.value = true
  let selected: string | null
  try {
    selected = await invoke<string | null>('open_file_dialog', { extension: null })
  } catch (error) {
    console.error('Failed to open file dialog:', error)
    ElMessage.error('选择文件失败')
    return
  } finally {
    choosingLocal.value = false
  }
  // 选文件期间弹窗被关掉了：不再替用户改封面
  if (!selected || !props.modelValue) return
  if (!isCoverFile(selected)) {
    ElMessage.warning('请选择图片或视频文件')
    return
  }
  emit('pick', selected.replace(/\\/g, '/'))
}
</script>

<style scoped>
.cover-upload-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin: -4px 0 10px;
}

.cover-upload-bar .el-button + .el-button {
  margin-left: 0;
}

.upload-hint {
  font-size: 12px;
  color: var(--color-text-tertiary);
}

.upload-error {
  margin: -4px 0 10px;
  font-size: 12px;
  color: var(--el-color-danger);
}

/* 裁剪区：与选图区同高，弹窗高度不跳 */
.cover-paste-preview {
  display: flex;
  gap: 16px;
  height: min(56vh, 480px);
  outline: none;
}

.paste-preview-stage {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: var(--color-bg-tertiary);
  overflow: hidden;
}

/* 裁剪时由裁剪组件自己排版，不留内边距 */
.paste-preview-stage.cropping {
  padding: 0;
}

.paste-preview-broken {
  font-size: 12px;
  color: var(--color-text-tertiary);
}

.paste-preview-side {
  flex: 0 0 168px;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.paste-preview-title {
  margin: 0;
  font-size: 13px;
  color: var(--color-text-primary);
}

.paste-preview-meta {
  margin: 0;
  font-size: 12px;
  color: var(--color-text-tertiary);
}

.paste-preview-actions {
  display: flex;
  gap: 8px;
  margin-top: 6px;
}

.paste-preview-actions .el-button + .el-button {
  margin-left: 0;
}

/* 「重置」靠右 */
.reset-btn {
  margin-left: auto;
}

/* 搜索栏：左边截断提示，右边搜索框（与 DLG-19 选图区的搜索框同宽） */
.cover-picker-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
}

.cover-picker-note {
  flex: 1 1 auto;
  min-width: 0;
  font-size: 12px;
  color: var(--color-text-tertiary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.cover-picker-search {
  flex: 0 0 220px;
  margin-left: auto;
}

/* 与 DLG-19 选图区同高，加载、空状态时弹窗高度不跳 */
.cover-picker-body {
  height: min(56vh, 480px);
  display: flex;
  flex-direction: column;
  min-height: 0;
}

.cover-picker-status {
  flex: 1;
  display: grid;
  place-items: center;
  font-size: 12px;
  color: var(--color-text-tertiary);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
}

.cover-picker-grid {
  flex: 1 1 0;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(110px, 1fr));
  align-content: start;
  gap: 8px;
  padding: 6px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  transition: opacity var(--motion-fast) ease;
}

/* 搜索中保留旧结果，淡一点表示正在刷新 */
.cover-picker-grid.loading {
  opacity: 0.6;
}

.cover-picker-cell {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 4px;
  border: 1px solid transparent;
  border-radius: var(--radius-md);
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
  transition: border-color var(--motion-fast) ease, background-color var(--motion-fast) ease;
}

.cover-picker-cell:hover,
.cover-picker-cell:focus-visible {
  border-color: var(--color-accent);
  background: var(--color-accent-light);
  outline: none;
}

/* 当前封面：常亮的强调色边框 */
.cover-picker-cell.current {
  border-color: var(--color-accent);
  box-shadow: 0 0 0 1px var(--color-accent);
}

.cover-picker-cell:disabled {
  cursor: default;
  opacity: 0.6;
}

.cover-picker-thumb-wrap {
  position: relative;
  display: block;
}

.cover-picker-thumb {
  width: 100%;
  aspect-ratio: 1;
  border-radius: var(--radius-sm);
}

.current-badge {
  position: absolute;
  top: 4px;
  left: 4px;
  padding: 0 6px;
  border-radius: 999px;
  font-size: 11px;
  line-height: 18px;
  color: #fff;
  background: var(--color-accent);
}

.cover-picker-name {
  font-size: 11px;
  color: var(--color-text-secondary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
