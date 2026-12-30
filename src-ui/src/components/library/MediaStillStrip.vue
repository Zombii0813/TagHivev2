<template>
  <!-- UI-09-08 照片墙：详情栏媒体信息区里，维度网格下方。
       照片（截图或其他相关图片）排成网格，悬停时可「设为封面」；标题行右端「添加」打开添加照片弹窗（本地选择或粘贴）。
       点选这一行后也可以直接按 Ctrl+V 粘贴（只在这一行有焦点时生效），粘贴的图片在弹窗里预览后才上传；
       点照片打开大图查看器（DLG-21） -->
  <div
    class="still-row"
    tabindex="0"
    role="group"
    aria-label="照片墙：选中后可按 Ctrl+V 粘贴图片"
    @paste="handlePaste"
  >
    <div class="still-head">
      <span class="still-label">照片墙</span>
      <span v-if="stills.length" class="still-count">{{ stills.length }} 张</span>
      <button type="button" class="still-add" :disabled="busy" @click="openAdd">
        <el-icon :size="12"><Plus /></el-icon><span>添加</span>
      </button>
    </div>

    <div v-if="stills.length" class="still-grid">
      <div
        v-for="(still, index) in stills"
        :key="still.id"
        class="still-item"
        :class="{ cover: isCover(still) }"
      >
        <button
          type="button"
          class="still-thumb"
          :title="isCover(still) ? `照片 ${index + 1}（当前封面），点击看大图` : `照片 ${index + 1}，点击看大图`"
          :aria-label="`查看照片 ${index + 1}`"
          @click="openViewer(index)"
        >
          <img
            v-if="!brokenIds.has(still.id)"
            :src="thumbUrl(still)"
            alt=""
            loading="lazy"
            draggable="false"
            @error="markBroken(still.id)"
          />
          <el-icon v-else :size="16"><Picture /></el-icon>
        </button>
        <span v-if="isCover(still)" class="still-badge">封面</span>
        <button
          v-else
          type="button"
          class="still-set-cover"
          :disabled="busy"
          :aria-label="`把照片 ${index + 1} 设为封面`"
          @click="setCoverAt(index)"
        >设为封面</button>
      </div>
    </div>

    <p v-if="loadError" class="still-error" role="alert">
      照片读取失败<button type="button" class="still-retry" @click="loadStills">重试</button>
    </p>
    <p v-else-if="loaded && !stills.length" class="still-empty">暂无照片</p>

    <!-- 添加照片：本地选择（可多选，逐张上传）或粘贴。弹窗开着时 Ctrl+V 粘贴图片；
         粘贴的图片先在弹窗里预览，点「添加」才上传，点「取消」放弃，再粘贴一次替换预览 -->
    <el-dialog
      v-model="addOpen"
      title="添加照片"
      width="min(520px, 94vw)"
      append-to-body
      :close-on-click-modal="!uploading"
      :close-on-press-escape="!uploading && !pending"
      :show-close="!uploading"
      @opened="focusPreview"
      @closed="restoreFocus"
    >
      <div v-if="!pending" class="add-choices">
        <button type="button" class="add-choice" :disabled="busy" @click="chooseLocal">
          <el-icon :size="22"><Upload /></el-icon>
          <span class="add-choice-title">本地选择</span>
          <span class="add-choice-sub">可多选</span>
        </button>
        <button type="button" class="add-choice" :disabled="busy" @click="pasteFromClipboard">
          <el-icon :size="22"><DocumentCopy /></el-icon>
          <span class="add-choice-title">粘贴图片</span>
          <span class="add-choice-sub">Ctrl+V</span>
        </button>
      </div>

      <!-- 粘贴的图片预览：本地 blob 地址，不走网络。焦点在预览上时 Esc 取消（不关弹窗）；
           焦点在预览容器本身时 Enter 确认，焦点在内部按钮上时 Enter 交给按钮自己 -->
      <div
        v-else
        ref="previewRef"
        class="still-paste-preview"
        role="group"
        aria-label="粘贴的图片预览"
        tabindex="-1"
        @keydown.esc.stop.prevent="cancelPending"
        @keydown.enter.self.prevent="confirmPending"
      >
        <div class="still-preview-stage">
          <img
            v-if="pending.url && !previewBroken"
            :src="pending.url"
            alt="粘贴的图片"
            draggable="false"
            @load="onPreviewLoad"
            @error="onPreviewError"
          />
          <span v-else class="still-preview-broken">无法预览这张图片</span>
        </div>
        <div class="still-preview-side">
          <p class="still-preview-meta">{{ previewBroken ? '无法预览，仍可尝试上传' : previewMeta }}</p>
          <p class="still-preview-meta">再按 Ctrl+V 可换一张</p>
          <div class="still-preview-actions">
            <el-button type="primary" size="small" :loading="uploading" @click="confirmPending">添加</el-button>
            <el-button size="small" :disabled="uploading" @click="cancelPending">取消</el-button>
          </div>
        </div>
      </div>

      <p v-if="uploading" class="still-hint" aria-live="polite">正在上传…</p>
      <p v-if="error" class="still-error" role="alert">{{ error }}</p>
      <input
        ref="fileInputRef"
        class="still-input"
        type="file"
        :accept="COVER_ACCEPT"
        multiple
        tabindex="-1"
        aria-hidden="true"
        @change="handleFilesChosen"
      />
    </el-dialog>

    <!-- DLG-21 照片大图查看器：挂到 body 上；工具栏保留缩放、旋转，另加保存到本地、设为封面、删除 -->
    <el-image-viewer
      v-if="viewerOpen && stills.length"
      :key="viewerKey"
      :url-list="viewerUrls"
      :initial-index="viewerIndex"
      teleported
      infinite
      hide-on-click-modal
      :close-on-press-escape="!confirmingDelete"
      show-progress
      @switch="handleSwitch"
      @close="closeViewer"
    >
      <template #toolbar="{ actions, reset, activeIndex }">
        <el-icon title="缩小" @click="actions('zoomOut')"><ZoomOut /></el-icon>
        <el-icon title="放大" @click="actions('zoomIn')"><ZoomIn /></el-icon>
        <i class="el-image-viewer__actions__divider"></i>
        <el-icon title="适应窗口 / 原始大小" @click="reset"><FullScreen /></el-icon>
        <i class="el-image-viewer__actions__divider"></i>
        <el-icon title="向左旋转" @click="actions('anticlockwise')"><RefreshLeft /></el-icon>
        <el-icon title="向右旋转" @click="actions('clockwise')"><RefreshRight /></el-icon>
        <i class="el-image-viewer__actions__divider"></i>
        <button type="button" class="viewer-action" :disabled="busy" @click="saveAt(activeIndex)">
          <el-icon><Download /></el-icon><span>保存到本地</span>
        </button>
        <button
          type="button"
          class="viewer-action"
          :disabled="busy || isCover(stills[activeIndex])"
          :title="isCover(stills[activeIndex]) ? '已是封面' : '设为封面'"
          @click="setCoverAt(activeIndex)"
        >
          <el-icon><PictureFilled /></el-icon><span>设为封面</span>
        </button>
        <button type="button" class="viewer-action danger" :disabled="busy" @click="deleteAt(activeIndex)">
          <el-icon><Delete /></el-icon><span>删除</span>
        </button>
      </template>
    </el-image-viewer>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import {
  Delete, DocumentCopy, Download, FullScreen, Picture, PictureFilled, Plus, RefreshLeft, RefreshRight, Upload, ZoomIn,
  ZoomOut,
} from '@element-plus/icons-vue'
import { fileApi } from '../../api/files'
import { thumbnailApi } from '../../api/thumbnails'
import { usePastePreview } from '../../composables/usePastePreview'
import type { MediaStill } from '../../types'
import {
  COVER_ACCEPT, checkCoverImage, imageFromClipboardData, isTextPaste, uploadErrorText,
} from '../../utils/coverUpload'
import { saveStillToLocal, stillSaveName } from '../../utils/imageSave'

const props = defineProps<{
  /** 照片所属的文件 */
  fileId: number
  /** 文件名：保存到本地时拼默认文件名 */
  fileName: string
  /** 当前手动指定的封面路径：用来标出哪张照片正在当封面 */
  coverPath?: string | null
}>()

const emit = defineEmits<{
  /** 把一张照片设为封面，参数是照片图片的路径（由媒体信息区提交） */
  'set-cover': [path: string]
}>()

/** 这个文件的照片，按 position 排序 */
const stills = ref<MediaStill[]>([])
/** 第一次读取完成：之前不显示空状态，免得一闪 */
const loaded = ref(false)
const loadError = ref(false)
/** 正在上传（本地添加或确认粘贴） */
const uploading = ref(false)
/** 正在删除或保存 */
const working = ref(false)
/** 添加照片弹窗里的错误提示 */
const error = ref('')
/** 缩略图载入失败的照片 */
const brokenIds = ref(new Set<number>())
const fileInputRef = ref<HTMLInputElement | null>(null)
const previewRef = ref<HTMLElement | null>(null)

const busy = computed(() => uploading.value || working.value)

// 粘贴的图片先预览再确认：与 DLG-19 共用；预览地址在替换、取消、确认成功、关窗与组件卸载时释放
const {
  pending, previewMeta, previewBroken, stage, cancel, clear: clearPending, confirm, onPreviewLoad, onPreviewError,
} = usePastePreview()

/** 添加照片弹窗开着 */
const addOpen = ref(false)

/** 打开弹窗前焦点所在的元素（通常是照片墙这一行）：关窗后还给它，接着按 Ctrl+V 还能粘贴 */
let returnFocus: HTMLElement | null = null

/** 弹窗关着时打开它，并记下当前焦点 */
function showAddDialog() {
  if (addOpen.value) return
  returnFocus = typeof document === 'undefined' ? null : document.activeElement as HTMLElement | null
  addOpen.value = true
}

/** 打开添加照片弹窗 */
function openAdd() {
  if (busy.value) return
  error.value = ''
  showAddDialog()
}

/** 弹窗打开动画结束：有待确认的粘贴图时把焦点放到预览上（Esc 取消、Enter 确认） */
function focusPreview() {
  if (pending.value) previewRef.value?.focus()
}

/** 弹窗完全关闭后把焦点还给打开前的元素；弹窗自己的焦点陷阱此时已经放手 */
function restoreFocus() {
  const target = returnFocus
  returnFocus = null
  if (target?.isConnected) target.focus()
}

/**
 * 这张照片是否正在当封面。
 *
 * @param still 照片；可以为空（查看器里删到最后一张的瞬间）
 */
function isCover(still: MediaStill | undefined): boolean {
  return !!still && !!props.coverPath && still.path === props.coverPath
}

/**
 * 照片的缩略图地址：按路径取原比例的中号图，前端 object-fit: cover 填满。
 *
 * @param still 照片
 */
function thumbUrl(still: MediaStill): string {
  return thumbnailApi.getThumbnailUrlByPath(still.path, 'medium-fit')
}

function markBroken(id: number) {
  brokenIds.value = new Set(brokenIds.value).add(id)
}

/** 读取这个文件的全部照片；详情栏每换一个文件都会重建本组件，不需要跟着 fileId 变 */
async function loadStills() {
  loadError.value = false
  try {
    stills.value = sortStills(await fileApi.listStills(props.fileId))
  } catch (failure) {
    console.error('Failed to load media stills:', failure)
    loadError.value = true
  } finally {
    loaded.value = true
  }
}

function sortStills(list: MediaStill[]): MediaStill[] {
  return [...list].sort((a, b) => a.position - b.position || a.id - b.id)
}

/**
 * 上传前的检查：沿用封面上传的规则，类型不对时说「只能添加图片」。
 *
 * @param blob 要上传的图片
 * @returns 不能上传的原因；没问题时为空串
 */
function checkStillImage(blob: Pick<Blob, 'type' | 'size'>): string {
  return checkCoverImage(blob).replace('只能用图片做封面', '只能添加图片')
}

/**
 * 上传一张照片并加进列表；同一张图重复上传时服务端返回已登记的那一条，不重复追加。
 *
 * @param blob 要上传的图片
 * @returns 是否成功
 */
async function addStill(blob: Blob): Promise<boolean> {
  const problem = checkStillImage(blob)
  if (problem) {
    error.value = problem
    return false
  }
  uploading.value = true
  error.value = ''
  try {
    const still = await fileApi.uploadStill(props.fileId, blob)
    const others = stills.value.filter(item => item.id !== still.id)
    stills.value = sortStills([...others, still])
    return true
  } catch (failure) {
    console.error('Failed to upload media still:', failure)
    error.value = uploadErrorText(failure)
    return false
  } finally {
    uploading.value = false
  }
}

/** 打开系统的选择文件窗口（可以多选） */
function chooseLocal() {
  if (busy.value) return
  error.value = ''
  fileInputRef.value?.click()
}

/**
 * 本地选好了图片：逐张上传，某一张失败不影响后面的，最后说明结果。
 *
 * @param event <input type="file"> 的 change 事件
 */
async function handleFilesChosen(event: Event) {
  const input = event.target as HTMLInputElement
  const files = Array.from(input.files ?? [])
  // 清空选择：同一张图可以再选一次
  input.value = ''
  await uploadFiles(files)
}

/**
 * 逐张上传一批图片；全部成功时关掉添加照片弹窗，有失败的留着弹窗说明原因。
 *
 * @param files 要上传的图片
 * @returns 成功上传的张数
 */
async function uploadFiles(files: Blob[]): Promise<number> {
  let added = 0
  let lastError = ''
  for (const file of files) {
    if (await addStill(file)) added++
    else lastError = error.value
  }
  if (files.length > 1) {
    error.value = added < files.length ? `${files.length - added} 张没有添加：${lastError}` : ''
    if (added) ElMessage.success(`已添加 ${added} 张照片`)
  }
  if (files.length && added === files.length) addOpen.value = false
  return added
}

/**
 * 粘贴得到一张图：打开添加照片弹窗，先检查，再放进预览等用户确认；预览中再次粘贴则替换。
 *
 * @param blob 粘贴得到的图片
 */
function stagePastedImage(blob: Blob) {
  // 上传或删除进行中不替换预览：读剪贴板可能等很久，回来时上一张可能已经开始上传
  if (busy.value) return
  const wasOpen = addOpen.value
  showAddDialog()
  const problem = checkStillImage(blob)
  if (problem) {
    error.value = problem
    return
  }
  error.value = ''
  stage(blob)
  // 焦点移到预览上：Esc 取消、Enter 确认。弹窗刚打开时交给 @opened，
  // 免得被弹窗的焦点陷阱随后挪回容器上
  if (wasOpen) void nextTick(focusPreview)
}

/** 确认预览：上传并加进列表，成功后关掉弹窗；失败时保留预览，可以重试 */
async function confirmPending() {
  if (uploading.value) return
  if (await confirm(addStill)) addOpen.value = false
}

/** 取消预览，连同上一张的错误提示；上传进行中不响应 */
function cancelPending() {
  if (uploading.value) return
  cancel()
  error.value = ''
}

/**
 * 点「粘贴图片」读剪贴板。WebView2 里 navigator.clipboard.read 可能要权限或被拒绝，
 * 读不到时提示改用 Ctrl+V（粘贴事件不需要权限）。
 */
async function pasteFromClipboard() {
  if (busy.value) return
  error.value = ''
  const clipboard = typeof navigator === 'undefined' ? undefined : navigator.clipboard
  if (!clipboard?.read) {
    error.value = '读不到剪贴板，请按 Ctrl+V 粘贴'
    return
  }
  try {
    const items = await clipboard.read()
    for (const item of items) {
      const type = item.types.find(name => name.startsWith('image/'))
      if (type) {
        stagePastedImage(await item.getType(type))
        return
      }
    }
    error.value = '剪贴板里没有图片'
  } catch (failure) {
    console.warn('Failed to read clipboard:', failure)
    error.value = '读不到剪贴板，请按 Ctrl+V 粘贴'
  }
}

/**
 * 照片墙这一行有焦点、或添加照片弹窗开着时的粘贴：只拦截图片，放进弹窗里预览。
 *
 * 弹窗关着时不挂 document 级监听，免得抢走浏览区和其他输入框的 Ctrl+V；焦点在输入框里、
 * 剪贴板又有文字时按文字粘贴，不拦截。
 *
 * @param event 粘贴事件
 */
function handlePaste(event: ClipboardEvent) {
  // 这一行已经处理过、冒泡到 document 上的同一次粘贴
  if (uploading.value || event.defaultPrevented) return
  if (isTextPaste(event.target, event.clipboardData)) return
  const image = imageFromClipboardData(event.clipboardData)
  if (!image) return
  event.preventDefault()
  stagePastedImage(image)
}

// 弹窗开着时在 document 上监听粘贴；关窗时清掉预览与错误
watch(addOpen, open => {
  if (!open) {
    error.value = ''
    clearPending()
  }
  if (typeof document === 'undefined') return
  document.removeEventListener('paste', handlePaste)
  if (open) document.addEventListener('paste', handlePaste)
})

onBeforeUnmount(() => {
  if (typeof document !== 'undefined') document.removeEventListener('paste', handlePaste)
  window.removeEventListener('taghive:pack-loaded', loadStills)
})

// ── 大图查看器 ──

const viewerOpen = ref(false)
const viewerIndex = ref(0)
/** 删除后要按新的列表与位置重建查看器（它只在挂载时读 initial-index） */
const viewerKey = ref(0)
/** 删除确认框开着：期间查看器不响应 Esc，免得在确认框里按 Esc 取消时连查看器一起关掉 */
const confirmingDelete = ref(false)

/** 查看器里的原图地址：照片原图接口以 /preview 结尾，带查询参数凭据 */
const viewerUrls = computed(() => stills.value.map(still => fileApi.stillImageUrl(props.fileId, still.id)))

/**
 * 打开大图查看器，定位到第 index 张。
 *
 * @param index 照片序号
 */
function openViewer(index: number) {
  if (!stills.value.length) return
  viewerIndex.value = Math.min(Math.max(index, 0), stills.value.length - 1)
  viewerKey.value++
  viewerOpen.value = true
}

function closeViewer() {
  viewerOpen.value = false
}

function handleSwitch(index: number) {
  viewerIndex.value = index
}

/**
 * 保存第 index 张到本地：Tauri 里弹系统保存对话框，浏览器 dev 模式下载。
 *
 * @param index 照片序号
 */
async function saveAt(index: number) {
  const still = stills.value[index]
  if (!still || busy.value) return
  working.value = true
  try {
    const result = await saveStillToLocal(props.fileId, still, stillSaveName(props.fileName, index, still.path))
    if (result.saved) ElMessage.success(`已保存到 ${result.path}`)
  } catch (failure) {
    console.error('Failed to save media still:', failure)
    ElMessage.error(uploadErrorText(failure).replace('上传', '保存'))
  } finally {
    working.value = false
  }
}

/**
 * 把第 index 张设为封面：交给媒体信息区提交（与 DLG-19 选图走同一条路）。
 *
 * @param index 照片序号
 */
function setCoverAt(index: number) {
  const still = stills.value[index]
  if (!still || busy.value || isCover(still)) return
  emit('set-cover', still.path)
}

/**
 * 删除第 index 张：先确认，再删除。
 *
 * @param index 照片序号
 */
async function deleteAt(index: number) {
  const still = stills.value[index]
  if (!still || busy.value) return
  confirmingDelete.value = true
  try {
    await ElMessageBox.confirm(
      isCover(still)
        ? `删除照片 ${index + 1}？它正在当封面，封面不受影响。`
        : `删除照片 ${index + 1}？这一步不能撤销。`,
      '删除照片',
      { confirmButtonText: '删除', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  } finally {
    // 等这次按键事件分发完再恢复：确认框的 Esc 与查看器的 Esc 是同一次 keydown，
    // 在微任务里恢复的话查看器随后的监听仍会把自己关掉
    setTimeout(() => { confirmingDelete.value = false })
  }
  await removeStill(still)
}

/**
 * 删除一张照片（不再确认），并修正查看器的位置：删空了就关掉，否则停在原来的序号或最后一张。
 *
 * @param still 要删除的照片
 * @returns 是否删除成功
 */
async function removeStill(still: MediaStill): Promise<boolean> {
  working.value = true
  try {
    await fileApi.deleteStill(props.fileId, still.id)
  } catch (failure) {
    console.error('Failed to delete media still:', failure)
    ElMessage.error(uploadErrorText(failure).replace('上传', '删除'))
    return false
  } finally {
    working.value = false
  }
  const index = stills.value.findIndex(item => item.id === still.id)
  stills.value = stills.value.filter(item => item.id !== still.id)
  if (!stills.value.length) {
    viewerOpen.value = false
    viewerIndex.value = 0
  } else if (viewerOpen.value) {
    viewerIndex.value = Math.min(index < 0 ? viewerIndex.value : index, stills.value.length - 1)
    viewerKey.value++
  }
  return true
}

onMounted(() => {
  void loadStills()
  // 读入工作区里的标签数据，可能给正在看的文件补上照片
  window.addEventListener('taghive:pack-loaded', loadStills)
})
</script>

<style scoped>
.still-row {
  margin-top: 12px;
  padding: 6px;
  margin-inline: -6px;
  border-radius: var(--radius-md);
  outline: none;
  transition: background-color var(--motion-fast) ease;
}

/* 这一行有焦点（可以 Ctrl+V 粘贴）时轻轻标出来 */
.still-row:focus-visible,
.still-row:focus-within {
  background: color-mix(in srgb, var(--color-accent) 5%, transparent);
}

.still-row:focus-visible {
  outline: 2px solid color-mix(in srgb, var(--color-accent) 55%, transparent);
  outline-offset: -2px;
}

.still-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 8px;
  font-size: 13px;
  color: var(--color-text-secondary);
}

.still-count,
.still-hint {
  font-size: 12px;
  color: var(--color-text-tertiary);
}

.still-hint {
  margin: 8px 0 0;
}

/* 「添加」靠右 */
.still-head .still-add {
  margin-left: auto;
}

/* 照片网格：按详情栏宽度自动排列，4:3 填满裁剪 */
.still-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(76px, 1fr));
  gap: 6px;
}

.still-item {
  position: relative;
  aspect-ratio: 4 / 3;
  border-radius: 6px;
  overflow: hidden;
}

.still-thumb {
  display: grid;
  place-items: center;
  width: 100%;
  height: 100%;
  border: 1px solid var(--color-border);
  border-radius: 6px;
  background: var(--color-bg-tertiary);
  color: var(--color-text-tertiary);
  overflow: hidden;
  cursor: zoom-in;
  transition: border-color var(--motion-fast) ease;
}

.still-thumb:hover {
  border-color: var(--color-accent);
}

/* 正在当封面的那一张 */
.still-item.cover .still-thumb {
  border-color: var(--color-accent);
  box-shadow: inset 0 0 0 1px var(--color-accent);
}

.still-thumb img {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
}

/* 左下角的「封面」标记 */
.still-badge {
  position: absolute;
  left: 4px;
  bottom: 4px;
  padding: 0 5px;
  border-radius: 4px;
  background: var(--color-accent);
  color: #fff;
  font-size: 11px;
  line-height: 18px;
  pointer-events: none;
}

/* 悬停或键盘聚焦时，底部出现「设为封面」 */
.still-set-cover {
  position: absolute;
  inset: auto 0 0;
  height: 22px;
  background: rgb(0 0 0 / 55%);
  color: #fff;
  font-size: 11px;
  opacity: 0;
  transition: opacity var(--motion-fast) ease;
}

.still-item:hover .still-set-cover,
.still-item:focus-within .still-set-cover {
  opacity: 1;
}

.still-set-cover:hover:not(:disabled) {
  background: var(--color-accent);
}

.still-set-cover:disabled {
  cursor: default;
}

.still-add {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  height: 26px;
  padding: 0 10px;
  border: 1px dashed color-mix(in srgb, var(--color-text-tertiary) 45%, transparent);
  border-radius: 13px;
  font-size: 12px;
  color: var(--color-text-secondary);
  white-space: nowrap;
  transition: background-color var(--motion-fast) ease;
}

.still-add:hover:not(:disabled) {
  border-style: solid;
  background: var(--color-bg-hover);
}

.still-add:disabled {
  opacity: 0.5;
}

.still-input {
  display: none;
}

.still-empty {
  margin: 6px 0 0;
  font-size: 12px;
  color: var(--color-text-tertiary);
}

.still-error {
  margin: 6px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--color-danger);
}

.still-retry {
  margin-left: 8px;
  color: var(--color-accent);
  text-decoration: underline;
  text-underline-offset: 3px;
}

/* ── 添加照片弹窗 ── */
.add-choices {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 12px;
}

.add-choice {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  height: 128px;
  border: 1px dashed var(--color-border);
  border-radius: var(--radius-md);
  color: var(--color-text-secondary);
  transition:
    border-color var(--motion-fast) ease,
    background-color var(--motion-fast) ease,
    color var(--motion-fast) ease;
}

.add-choice:hover:not(:disabled) {
  border-color: var(--color-accent);
  background: var(--color-accent-light);
  color: var(--color-accent);
}

.add-choice:disabled {
  opacity: 0.5;
}

.add-choice-title {
  margin-top: 4px;
  font-size: 13px;
  color: var(--color-text-primary);
}

.add-choice-sub {
  font-size: 12px;
  color: var(--color-text-tertiary);
}

/* 弹窗里的粘贴预览 */
.still-paste-preview {
  display: flex;
  gap: 12px;
  outline: none;
}

.still-preview-stage {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  height: 240px;
  padding: 4px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background: var(--color-bg-tertiary);
  overflow: hidden;
}

.still-preview-stage img {
  display: block;
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
}

.still-preview-broken {
  font-size: 12px;
  color: var(--color-text-tertiary);
}

.still-preview-side {
  flex: 0 0 120px;
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
  gap: 6px;
}

.still-preview-meta {
  margin: 0;
  font-size: 12px;
  color: var(--color-text-tertiary);
}

.still-preview-actions {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.still-preview-actions .el-button + .el-button {
  margin-left: 0;
}

/* 照片格裁掉了溢出部分：焦点描边画在格子内侧 */
.still-thumb:focus-visible,
.still-set-cover:focus-visible {
  outline: 2px solid var(--color-accent);
  outline-offset: -2px;
}

.add-choice:focus-visible,
.still-add:focus-visible,
.still-retry:focus-visible {
  outline: 2px solid var(--color-accent);
  outline-offset: 1px;
}

/* ── 大图查看器工具栏里追加的按钮（查看器挂在 body 上，scoped 样式照样作用于这里的节点） ── */
.viewer-action {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  margin: 0;
  padding: 0 4px;
  border: 0;
  background: none;
  color: inherit;
  font: inherit;
  font-size: 13px;
  white-space: nowrap;
  cursor: pointer;
}

.viewer-action .el-icon {
  font-size: 18px;
}

.viewer-action:hover:not(:disabled) {
  opacity: 0.8;
}

.viewer-action:disabled {
  opacity: 0.4;
  cursor: default;
}

.viewer-action.danger:hover:not(:disabled) {
  color: var(--el-color-danger-light-5, #f89898);
}
</style>
