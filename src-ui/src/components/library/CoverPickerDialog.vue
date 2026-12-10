<template>
  <!-- 选一张封面图：文件的封面、人物的头像、分类的封面都用它。
       uploadable 时顶部有「从本地选择图片…」，也可以直接 Ctrl+V 粘贴；
       给了 ratio 时，本地选择、粘贴、在工作区里选的图片都先进裁剪（选框固定为封面比例），
       点「设为封面」（按 label 写成「设为头像」等）才裁出来、上传并设为封面；
       没给 ratio 时粘贴的图片先预览再确认，本地选择与工作区里选的图片直接用。
       resettable 时上传条右端另有「重置封面」，交给调用方恢复默认 -->
  <el-dialog
    :model-value="modelValue"
    :title="title"
    width="min(720px, 94vw)"
    append-to-body
    destroy-on-close
    :close-on-click-modal="!uploading"
    :close-on-press-escape="!uploading && !pending"
    :show-close="!uploading"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <!-- 上传：图片复制进应用数据目录的 covers/ 后再设为封面，原图挪走、删掉都不影响 -->
    <div v-if="uploadable" class="cover-upload-bar">
      <el-button size="small" :icon="Upload" :disabled="uploading || loadingPick" @click="chooseLocal">从本地选择图片…</el-button>
      <span class="upload-hint" aria-live="polite">{{ uploadHint }}</span>
      <el-button
        v-if="resettable"
        class="reset-btn"
        size="small"
        :icon="RefreshLeft"
        :disabled="uploading || !canReset"
        :title="canReset ? `恢复默认${label}` : `已是默认${label}`"
        @click="emit('reset')"
      >重置{{ label }}</el-button>
      <input
        ref="fileInputRef"
        class="upload-input"
        type="file"
        :accept="COVER_ACCEPT"
        tabindex="-1"
        aria-hidden="true"
        @change="handleFileChosen"
      />
    </div>
    <p v-if="uploadable && uploadError" class="upload-error" role="alert">{{ uploadError }}</p>

    <!-- 待确认的图片：本地 blob 地址，不走网络；给了 ratio 时在这里裁剪，确认后才上传并设为封面，取消回到选图。
         焦点在预览上时 Esc 退出预览（不关弹窗）；焦点在预览容器本身或裁剪选框上时 Enter 直接确认，
         焦点在内部按钮上时 Enter 交给按钮自己（例如「取消」） -->
    <div
      v-if="(uploadable || ratio) && pending"
      ref="previewRef"
      class="cover-paste-preview"
      role="group"
      :aria-label="cropping ? `裁剪${label}` : '粘贴的图片预览'"
      tabindex="-1"
      @keydown.esc.stop.prevent="cancelPending"
      @keydown.enter.self.prevent="confirmPending"
    >
      <div class="paste-preview-stage" :class="{ cropping }">
        <CoverCropper
          v-if="cropping && ratio && pending.url"
          ref="cropperRef"
          :src="pending.url"
          :ratio="ratio"
          @load="onPreviewLoad"
          @error="handlePreviewError"
          @confirm="confirmPending"
        />
        <img
          v-else-if="pending.url && !previewBroken"
          :src="pending.url"
          alt="粘贴的图片"
          draggable="false"
          @load="onPreviewLoad"
          @error="handlePreviewError"
        />
        <span v-else class="paste-preview-broken">无法预览这张图片</span>
      </div>
      <div class="paste-preview-side">
        <p class="paste-preview-title">{{ cropping ? `裁剪${label}` : `用这张图片做${label}？` }}</p>
        <p class="paste-preview-meta">{{ previewBroken ? '无法预览，仍可尝试上传' : previewMeta }}</p>
        <p v-if="cropping" class="paste-preview-meta">比例 {{ ratioLabel }}，拖动或滚轮调整选框</p>
        <div class="paste-preview-actions">
          <el-button
            type="primary"
            size="small"
            :loading="uploading"
            :disabled="!cropReady"
            @click="confirmPending"
          >设为{{ label }}</el-button>
          <el-button size="small" :disabled="uploading" @click="cancelPending">取消</el-button>
        </div>
      </div>
    </div>

    <!-- 预览时用 v-show 藏起选图部分：目录位置与已经载入的缩略图都留着，取消后回到原处 -->
    <!-- 媒体库可以跨工作区：库的范围落在几个工作区里，就可以在这几个工作区之间切换着找图 -->
    <div v-if="choices.length > 1" v-show="!pending" class="cover-picker-scope" role="group" aria-label="在哪个工作区里找图">
      <button
        v-for="ws in choices"
        :key="ws"
        type="button"
        class="scope-choice"
        :class="{ on: ws === current }"
        :aria-pressed="ws === current"
        :title="ws"
        @click="current = ws"
      >{{ baseName(ws) }}</button>
    </div>
    <div v-show="!pending" class="cover-picker-body" :class="{ loading: loadingPick }">
      <WorkspaceFilePicker
        :workspace="current"
        :initial-path="current === workspace ? initialPath : undefined"
        file-type="image"
        confirm-text="用这张图片"
        placeholder="搜索工作区里的图片..."
        @pick="handleWorkspacePick"
      />
    </div>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { RefreshLeft, Upload } from '@element-plus/icons-vue'
import WorkspaceFilePicker from '../WorkspaceFilePicker.vue'
import CoverCropper from './CoverCropper.vue'
import { libraryApi } from '../../api/library'
import { thumbnailApi } from '../../api/thumbnails'
import { cropOutputType, ratioText } from '../../utils/coverCrop'
import { toPosixPath } from '../../utils/libraryDisplay'
import { usePastePreview } from '../../composables/usePastePreview'
import {
  checkCoverImage, checkCropSource, COVER_ACCEPT, imageFromClipboardData, isTextPaste, uploadErrorText,
} from '../../utils/coverUpload'

const props = withDefaults(defineProps<{
  modelValue: boolean
  /** 弹窗标题，例如「更换封面」「设置头像」 */
  title: string
  /** 打开时在哪个工作区里选 */
  workspace: string
  /** 还可以切换过去选图的工作区（媒体库的范围落在的那些）；不传或只有一个时不显示切换 */
  workspaces?: string[]
  /** 打开时所在的目录；不传则从工作区根开始 */
  initialPath?: string
  /** 是否开放上传：从本地选择图片、Ctrl+V 粘贴 */
  uploadable?: boolean
  /** 是否显示「重置」按钮（恢复默认，由调用方处理 reset 事件） */
  resettable?: boolean
  /** 当前不是默认、可以重置；为 false 时「重置」按钮置灰 */
  canReset?: boolean
  /** 选中的图片用作什么，写进粘贴预览的提问与按钮，例如「封面」「头像」；默认「封面」 */
  label?: string
  /** 封面比例（宽与高）：给了就先按这个比例裁剪，再上传裁好的图 */
  ratio?: readonly [number, number]
}>(), { label: '封面', ratio: undefined })

const emit = defineEmits<{
  'update:modelValue': [open: boolean]
  /** 选定了一张图片，参数是它的路径（上传的图是它在数据目录 covers/ 里的路径） */
  pick: [path: string]
  /** 点了「重置」：恢复默认 */
  reset: []
}>()

/** 可选的工作区：打开时的那个排第一，重复的去掉 */
const choices = computed(() => {
  const list = [props.workspace, ...(props.workspaces ?? [])].filter(Boolean)
  const seen = new Set<string>()
  return list.filter(ws => {
    const key = toPosixPath(ws).toLowerCase()
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
})

const current = ref(props.workspace)
// 每次打开都从调用方指定的工作区开始
watch(() => [props.modelValue, props.workspace] as const, ([open]) => {
  if (open) current.value = props.workspace
})

function baseName(path: string): string {
  return toPosixPath(path).split('/').filter(Boolean).pop() || path
}

// ── 上传 ──

const fileInputRef = ref<HTMLInputElement | null>(null)
const uploading = ref(false)
const uploadError = ref('')

// 粘贴的图片先预览再确认；预览地址在替换、取消、确认成功、关窗与卸载时释放
const {
  pending, previewMeta, previewBroken, stage, cancel, clear: clearPending, confirm, onPreviewLoad, onPreviewError,
} = usePastePreview()
const previewRef = ref<HTMLElement | null>(null)

/** 裁剪组件：确认时按选框导出裁好的图 */
const cropperRef = ref<{
  exportCrop: (type: 'image/png' | 'image/jpeg') => Promise<Blob | null>
  ready: boolean
} | null>(null)

/** 正在读取工作区里选中的图片 */
const loadingPick = ref(false)
/** 原图读不出来时退回的缩略图（工作区里选的、浏览器解不了码的格式） */
let fallbackPath = ''
/** 读取序号：关窗或换了一张后，迟到的结果作废 */
let loadToken = 0

/** 正在裁剪：给了比例，且这张图能在浏览器里显示 */
const cropping = computed(() => !!props.ratio && !previewBroken.value)
const ratioLabel = computed(() => (props.ratio ? ratioText(props.ratio) : ''))
/** 可以确认：不裁剪时随时可以；裁剪时要等图片载入、选框就位 */
const cropReady = computed(() => !cropping.value || !!cropperRef.value?.ready)

/** 上传条右侧的提示 */
const uploadHint = computed(() => {
  if (uploading.value) return '正在上传…'
  if (loadingPick.value) return '正在读取图片…'
  if (pending.value) return '再按 Ctrl+V 可换一张'
  return 'Ctrl+V 粘贴图片'
})

/**
 * 工作区里选中了一张：给了比例时读进来裁剪，否则直接用它的路径。
 * 上传、读取进行中或正在预览时不接受，免得两次选择互相覆盖。
 */
function handleWorkspacePick(file: { id?: number; path: string }) {
  if (uploading.value || loadingPick.value || pending.value) return
  if (!props.ratio) {
    emit('pick', file.path)
    return
  }
  void loadWorkspaceImage(file)
}

/**
 * 取一个地址的图片内容。
 *
 * @param url 图片地址（已带凭据）
 * @returns 图片
 */
async function fetchImage(url: string): Promise<Blob> {
  const response = await fetch(url)
  if (!response.ok) throw new Error(`HTTP ${response.status}`)
  return response.blob()
}

/**
 * 把工作区里的图片读进来裁剪：先取原图；浏览器解不了码（或取不到原图）时退回大号缩略图。
 *
 * @param file 选中的图片
 */
async function loadWorkspaceImage(file: { id?: number; path: string }) {
  const token = ++loadToken
  loadingPick.value = true
  uploadError.value = ''
  let blob: Blob | null = null
  /** 拿到的是原图（不是缩略图）：原图解不了码时还能退回缩略图 */
  let fromOriginal = false
  try {
    if (file.id) {
      try {
        const original = await fetchImage(thumbnailApi.getFileUrl(file.id))
        // 原图不能拿来裁（太大、类型不对）：同样改用大号缩略图
        if (!checkCropSource(original)) {
          blob = original
          fromOriginal = true
        }
      } catch (error) {
        console.warn('Failed to read original image, falling back to thumbnail:', error)
      }
    }
    if (!blob) blob = await fetchImage(thumbnailApi.getThumbnailUrlByPath(file.path, 'xl-fit'))
  } catch (error) {
    console.error('Failed to read picked image:', error)
    if (token === loadToken) uploadError.value = '读不到这张图片'
    return
  } finally {
    if (token === loadToken) loadingPick.value = false
  }
  // 读取期间关了弹窗、或已经换成别的图：不再显示
  if (token !== loadToken || !props.modelValue || pending.value || uploading.value) return
  stagePastedImage(blob)
  // 裁的是原图：浏览器解不了码时还可以退回大号缩略图
  fallbackPath = fromOriginal && pending.value ? file.path : ''
}

/**
 * 预览图解码失败：工作区里选的原图浏览器解不了码时，改用大号缩略图再裁；
 * 其余情况显示「无法预览」，仍可把原图直接上传。
 */
function handlePreviewError() {
  const path = fallbackPath
  fallbackPath = ''
  if (path && props.ratio) {
    clearPending()
    void loadFallback(path)
    return
  }
  onPreviewError()
}

/**
 * 读大号缩略图来裁剪（原图解不了码时）。
 *
 * @param path 图片路径
 */
async function loadFallback(path: string) {
  const token = ++loadToken
  loadingPick.value = true
  try {
    const blob = await fetchImage(thumbnailApi.getThumbnailUrlByPath(path, 'xl-fit'))
    if (token !== loadToken || !props.modelValue || pending.value || uploading.value) return
    stagePastedImage(blob)
  } catch (error) {
    console.error('Failed to read fallback thumbnail:', error)
    if (token === loadToken) uploadError.value = '读不到这张图片'
  } finally {
    if (token === loadToken) loadingPick.value = false
  }
}

/**
 * 粘贴得到一张图：先检查，再放进预览等用户确认；预览中再次粘贴则替换当前这张。
 *
 * @param blob 粘贴得到的图片
 */
function stagePastedImage(blob: Blob) {
  // 上传进行中不替换预览：读剪贴板可能等很久，回来时上一张可能已经开始上传
  if (uploading.value) return
  // 换了一张：之前那张的缩略图退路与还在读的图作废
  fallbackPath = ''
  loadToken++
  loadingPick.value = false
  // 要裁剪的原图只是素材，大小上限放宽，上传的是裁好的图
  const problem = props.ratio ? checkCropSource(blob) : checkCoverImage(blob)
  if (problem) {
    uploadError.value = problem
    return
  }
  uploadError.value = ''
  stage(blob)
  // 焦点移到预览上：Esc 退出预览、Enter 确认
  void nextTick(() => previewRef.value?.focus())
}

/** 确认预览：裁剪（给了比例时）后上传并设为封面；失败时保留预览，错误显示在上方，可以重试 */
async function confirmPending() {
  if (uploading.value) return
  await confirm(uploadPending)
}

/**
 * 上传待确认的图：正在裁剪时先按选框裁出来再上传，否则原样上传。
 *
 * @param blob 待确认的原图
 * @returns 是否上传成功
 */
async function uploadPending(blob: Blob): Promise<boolean> {
  if (!cropping.value) return uploadImage(blob)
  const cropper = cropperRef.value
  // 图片还没载入完、选框还没出来：不确认，等载入后再点
  if (!cropper?.ready) return false
  const cropped = await cropper.exportCrop(cropOutputType(blob.type))
  if (!cropped) {
    uploadError.value = '裁剪失败，请换一张图片'
    return false
  }
  return uploadImage(cropped)
}

/** 取消预览，回到选图，连同上一张的错误提示；上传进行中不响应 */
function cancelPending() {
  if (uploading.value) return
  cancel()
  fallbackPath = ''
  uploadError.value = ''
}

/** 打开系统的选择文件窗口 */
function chooseLocal() {
  if (uploading.value) return
  uploadError.value = ''
  fileInputRef.value?.click()
}

function handleFileChosen(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  // 清空选择：同一张图可以再选一次
  input.value = ''
  if (!file) return
  // 给了比例：先裁剪；否则直接上传
  if (props.ratio) stagePastedImage(file)
  else void uploadImage(file)
}

/**
 * 弹窗开着时的粘贴：只拦截图片，往搜索框里粘贴文字不受影响。
 *
 * 焦点在输入框里、剪贴板又有文字时（从 Excel 复制的单元格同时带着一张位图）按文字粘贴，
 * 不拦截也不上传；其余带图片的粘贴才拦下，放进预览等用户确认。
 */
function handlePaste(event: ClipboardEvent) {
  if (uploading.value) return
  if (isTextPaste(event.target, event.clipboardData)) return
  const image = imageFromClipboardData(event.clipboardData)
  if (!image) return
  event.preventDefault()
  stagePastedImage(image)
}

/**
 * 上传一张图，成功后把它在数据目录里的路径当作选中的图片交出去。
 *
 * @param blob 要上传的图片
 * @returns 是否上传成功
 */
async function uploadImage(blob: Blob): Promise<boolean> {
  const problem = checkCoverImage(blob)
  if (problem) {
    uploadError.value = problem
    return false
  }
  uploading.value = true
  uploadError.value = ''
  try {
    const { path } = await libraryApi.uploadCover(blob)
    // 上传期间弹窗被关掉了：不再替用户改封面
    if (props.modelValue) emit('pick', path)
    return true
  } catch (error) {
    console.error('Failed to upload cover:', error)
    uploadError.value = uploadErrorText(error)
    return false
  } finally {
    uploading.value = false
  }
}

// 粘贴监听只在弹窗开着、且开放上传时挂上
watch(() => props.modelValue && !!props.uploadable, on => {
  if (!on) {
    // 弹窗本身不随 destroy-on-close 卸载，关窗时要自己清掉错误、预览与还在读的图
    uploadError.value = ''
    clearPending()
    fallbackPath = ''
    loadToken++
    loadingPick.value = false
  }
  if (typeof document === 'undefined') return
  document.removeEventListener('paste', handlePaste)
  if (on) document.addEventListener('paste', handlePaste)
}, { immediate: true })

onBeforeUnmount(() => {
  if (typeof document !== 'undefined') document.removeEventListener('paste', handlePaste)
  clearPending()
})
</script>

<style scoped>
/* 选择器自己撑满父容器并让网格滚动，所以这里给一个确定的高度 */
.cover-picker-body {
  height: min(56vh, 480px);
}

/* 粘贴预览：与选图区同高，弹窗高度不跳 */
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

/* 读取工作区图片期间不接受再次选择 */
.cover-picker-body.loading {
  opacity: 0.6;
  pointer-events: none;
}

.paste-preview-stage img {
  display: block;
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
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

/* 「重置」靠右 */
.reset-btn {
  margin-left: auto;
}

.upload-input {
  display: none;
}

.upload-hint {
  font-size: 12px;
  color: var(--color-text-tertiary);
}

.upload-error {
  margin: -4px 0 8px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--color-danger);
}

.cover-picker-scope {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin: -4px 0 10px;
}

/* 上传条下面紧跟切换时，不再往上收 */
.cover-upload-bar + .cover-picker-scope {
  margin-top: 0;
}

.scope-choice {
  height: 26px;
  padding: 0 10px;
  border: 1px solid var(--color-border);
  border-radius: 999px;
  font-size: 12px;
  color: var(--color-text-secondary);
  background: transparent;
  transition:
    border-color var(--motion-fast) ease,
    color var(--motion-fast) ease,
    background-color var(--motion-fast) ease;
}

.scope-choice:hover {
  border-color: var(--color-accent);
  color: var(--color-accent);
}

.scope-choice.on {
  border-color: var(--color-accent);
  color: #fff;
  background: var(--color-accent);
}
</style>
