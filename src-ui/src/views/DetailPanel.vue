<template>
  <!-- 栏内没有关闭按钮：显隐只由工具栏的详情按钮（UI-03-09）切换；停靠形态下没有活动项时显示空状态；
       按 Esc（焦点在文件区或详情栏里）或点文件区空白处只清空选择，抽屉形态才随之收起。
       tabindex="-1" 让点栏内空白处时焦点留在栏里，Esc 照样生效
       （BrowserView 的 handleGlobalKeyDown 认 .detail-dock）。面板自身滚动时收起完整路径气泡，免得气泡与按钮错位 -->
  <aside class="detail-panel" tabindex="-1" @scroll.passive="handlePanelScroll">
    <!-- UI-09-07 目录详情区：资源管理器模式下活动项是目录时代替下面的文件详情；以路径为 key，换目录时重建 -->
    <FolderDetail v-if="activeFolder" ref="folderDetailRef" :key="`folder-${activeFolder.path}`" />

    <!-- 没有活动项：停靠形态下详情栏常开，只放一个小图标和一行字 -->
    <div v-else-if="!selectedFile" class="empty">
      <el-icon :size="28"><Document /></el-icon>
      <span>未选中文件</span>
    </div>

    <template v-else>
      <!-- UI-09-01 文件预览：横向铺满详情栏，高度随画面比例；过高的画面限高后完整显示、两侧留底色 -->
      <div
        class="preview"
        :class="{ 'icon-only': !hasMediaPreview, 'video-preview': selectedFile.type === 'video' }"
        :style="{ '--preview-ratio': String(previewRatio) }"
      >
        <img
          v-if="selectedFile.type === 'image'"
          :src="previewUrl"
          :alt="selectedFile.name"
          class="preview-media preview-image"
          :class="{ ready: thumb.status.value === 'ready' }"
          @load="onPreviewImageLoad"
          @error="thumb.onError"
        />
        <!-- 原比例大图还在生成：先显示占位图标，不露出空框 -->
        <div v-if="selectedFile.type === 'image' && thumb.status.value === 'pending'" class="preview-placeholder" aria-hidden="true">
          <el-icon :size="40"><Picture /></el-icon>
        </div>
        <button
          v-if="selectedFile.type === 'image' && thumb.status.value === 'error'"
          type="button"
          class="preview-retry"
          @click="thumb.retry"
        >预览失败，重试</button>
        <video
          v-if="previewVideoId !== null"
          ref="videoRef"
          :key="previewUrl"
          :src="previewUrl"
          :poster="videoPoster"
          controls
          preload="metadata"
          crossorigin="anonymous"
          playsinline
          @error="handleVideoError"
          @loadedmetadata="onVideoLoaded"
          class="preview-media video-element"
        />
        <div v-if="!hasMediaPreview" class="icon-preview">
          <el-icon :size="56">
            <Document v-if="selectedFile.type === 'doc'" />
            <Headset v-else-if="selectedFile.type === 'audio'" />
            <Folder v-else />
          </el-icon>
        </div>
      </div>

      <!-- 文件信息：以文件 id 为 key，切换活动文件时重放一次轻量的浮现动画 -->
      <div class="info" :key="`info-${selectedFile.id}`">
        <!-- 文件名即「打开文件」入口：与下方路径点击打开目录形成一组对称操作，
             不占额外纵向空间，也避免与视频播放器控件区域争抢点击 -->
        <h3
          class="name name-link"
          role="button"
          tabindex="0"
          :title="`打开文件：${selectedFile.name}`"
          @click="openFile"
          @keydown.enter.prevent="openFile"
          @keydown.space.prevent="openFile"
        >{{ selectedFile.name }}</h3>

        <!-- 属性表：两列网格，属性名一列、值一列，所有值的左缘对齐 -->
        <div class="meta-list">
          <div class="meta-item">
            <span class="label">类型</span>
            <span class="value">{{ selectedFile.type }}</span>
          </div>
          <div class="meta-item">
            <span class="label">大小</span>
            <span class="value">{{ formatSize(selectedFile.size) }}</span>
          </div>
          <div class="meta-item">
            <span class="label">路径</span>
            <div class="value path-cell">
              <span
                class="value-link path-value"
                role="button"
                tabindex="0"
                title="打开所在文件夹"
                @click="openFolder"
                @keydown.enter.prevent="openFolder"
                @keydown.space.prevent="openFolder"
              >{{ selectedFile.path }}</span>
              <!-- UI-09-04：路径行尾的两个图标按钮。完整路径用气泡展示，不改变详情栏布局；
                   鼠标移出按钮与气泡后稍等片刻收起，留出移进气泡选中文字的时间 -->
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
                  >{{ selectedFile.path }}</div>
                </el-popover>
                <button type="button" class="path-btn" aria-label="复制路径" title="复制路径" @click="copyPath">
                  <el-icon><CopyDocument /></el-icon>
                </button>
              </div>
            </div>
          </div>
          <div class="meta-item">
            <span class="label">修改时间</span>
            <span class="value">{{ formatDate(selectedFile.modified_at) }}</span>
          </div>

          <!-- 视频/音频专属属性：由后端惰性探测，加载中先占位 -->
          <template v-if="showMediaMeta">
            <div class="meta-item">
              <span class="label">时长</span>
              <span class="value">{{ mediaText(formatDuration(mediaInfo?.duration)) }}</span>
            </div>
            <div v-if="selectedFile.type === 'video'" class="meta-item">
              <span class="label">分辨率</span>
              <span class="value">{{ mediaText(formatResolution(mediaInfo?.width, mediaInfo?.height)) }}</span>
            </div>
            <div class="meta-item">
              <span class="label">比特率</span>
              <span class="value">{{ mediaText(formatBitrate(mediaInfo?.bitrate)) }}</span>
            </div>
          </template>
        </div>
      </div>

      <!-- 媒体库模式：标签区换成按维度分行的媒体信息，上方可改片名和年份 -->
      <LibraryMetaSection
        v-if="library"
        :key="`library-meta-${selectedFile.id}`"
        class="tags-section"
        :file="selectedFile"
        :library="library"
        :selected-count="fileStore.selectedCount"
        :busy="submitting"
        @remove-tag="confirmRemoveTag"
        @edit-tags="openTagDialog"
      />

      <!-- 标签管理：标题行右端是添加入口 -->
      <div v-else class="tags-section" :key="`tags-${selectedFile.id}`">
        <div class="section-header">
          <h4 class="section-title">标签</h4>
          <el-button
            type="primary"
            link
            size="small"
            :icon="Plus"
            @click="openTagDialog"
            class="add-tag-btn"
          >
            添加
          </el-button>
        </div>

        <div class="tag-list">
          <el-tag
            v-for="tag in fileTags"
            :key="tag.id"
            :color="tag.color"
            effect="dark"
            closable
            @close="confirmRemoveTag(tag)"
            class="file-tag"
          >
            {{ tag.name }}
          </el-tag>
          <span v-if="!fileTags.length" class="no-tags">无标签</span>
        </div>
      </div>

    </template>

    <!-- 标签编辑对话框 -->
    <el-dialog
      v-model="showTagDialog"
      :title="dialogFilePath === null ? '编辑标签' : '编辑其他标签'"
      :close-on-click-modal="!submitting"
      :close-on-press-escape="!submitting"
      :show-close="!submitting"
      width="min(400px, 92vw)"
      append-to-body
    >
      <el-checkbox-group v-model="selectedTagIds">
        <!-- 工作区视角与媒体库视角都不列维度与取值（维度取值在媒体信息区按维度添加）；
             媒体库视角只列文件所在工作区与全局的普通标签。没列出的关联保存时原样并回 -->
        <el-checkbox
          v-for="tag in dialogTags"
          :key="tag.id"
          :label="tag.id"
        >
          <span
            class="tag-dot"
            :style="{ backgroundColor: tag.color }"
          ></span>
          {{ tag.name }}
        </el-checkbox>
      </el-checkbox-group>
      <template #footer>
        <el-button @click="showTagDialog = false">取消</el-button>
        <el-button type="primary"  :loading="submitting" @click="saveTags">保存</el-button>
      </template>
    </el-dialog>
  </aside>
</template>

<script setup lang="ts">
import { computed, ref, watch, onBeforeUnmount } from 'vue'
import { useThumbnail } from '../composables/useThumbnail'
import { isCurrentSource } from '../composables/useCoverSwap'
import { usePathPopover } from '../composables/usePathPopover'
import { Document, Headset, Folder, Plus, View, CopyDocument, Picture } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { invoke } from '@tauri-apps/api/core'
import { useFileStore } from '../stores/files'
import { useTagStore } from '../stores/tags'
import { fileApi } from '../api/files'
import { thumbnailApi } from '../api/thumbnails'
import LibraryMetaSection from '../components/library/LibraryMetaSection.vue'
import FolderDetail from '../components/FolderDetail.vue'
import type { FileSummary, MediaInfo } from '../types'
import { isOutsideFileWorkspace } from '../utils/libraryDisplay'

const fileStore = useFileStore()
const tagStore = useTagStore()
// 资源管理器模式下选中的目录卡片：有它时整栏显示目录详情（UI-09-07）。与文件选择互斥，这时没有活动文件
const activeFolder = computed(() => fileStore.activeFolder)
// 当前标签页所在的媒体库；不在媒体库模式时为空，标签区照常显示
const library = computed(() => fileStore.currentLibrary)
// 当前标签页是否停在媒体库视角。媒体库与工作区分开浏览：工作区视角（含全局视图）
// 的标签区与标签弹窗都不显示属于媒体库的标签（维度与取值）
const inLibraryView = computed(() => fileStore.browseMode === 'library')
async function copyPath() {
  const path = selectedFile.value?.path
  if (!path) return
  try { await navigator.clipboard.writeText(path); ElMessage.success('路径已复制') }
  catch { ElMessage.error('复制失败，请展开路径后手动复制') }
}

// ── UI-09-04 完整路径气泡 ──
// 点「展开路径」出现；鼠标移出按钮和气泡后稍等片刻收起，留出移进气泡选中文字的时间（逻辑见 usePathPopover，
// 目录详情 UI-09-07 共用）。除了组合式函数里的几条路径，切换活动文件、滚动详情栏时也收起
const {
  pathPopoverVisible,
  pathPopoverBodyRef,
  togglePathPopover,
  cancelPathHide,
  schedulePathHide,
  hidePathPopover,
  handlePathFocusOut,
} = usePathPopover()

// 目录详情（UI-09-07）里路径一行的气泡同样在详情栏滚动时收起
const folderDetailRef = ref<InstanceType<typeof FolderDetail> | null>(null)
/** 详情栏自身滚动：收起完整路径气泡（文件详情的与目录详情的），免得气泡与按钮错位 */
function handlePanelScroll() {
  hidePathPopover()
  folderDetailRef.value?.hidePathPopover()
}

const showTagDialog = ref(false)
const selectedTagIds = ref<number[]>([])
const videoRef = ref<HTMLVideoElement | null>(null)
// 预览画面的真实宽高比：图片载入原比例缩略图、视频读到元数据后才知道；切换活动文件时清空
const naturalRatio = ref<number | null>(null)

// 媒体元数据（时长/分辨率/比特率）：后端惰性探测，前端按当前选中文件异步拉取
const mediaInfo = ref<MediaInfo | null>(null)
const mediaLoading = ref(false)
// 请求失败（sidecar 未就绪 / 端点不可用 / 超时）单独标记，
// 与「文件本身探测不出元数据」区分开，避免两种情况都显示 '-' 无从排查
const mediaError = ref(false)
// 记录发起请求时的文件 id，用于丢弃快速切换选中项时的过期响应
let mediaRequestId: number | null = null

function onVideoLoaded(event: Event) {
  const video = event.target as HTMLVideoElement
  if (video.videoWidth && video.videoHeight) {
    naturalRatio.value = video.videoWidth / video.videoHeight
  }
}

const selectedFile = computed(() => {
  return fileStore.activeFile
})

// 预览用原比例的 xl-fit（800px，不铺深色底）：铺满 280–480px 宽的详情栏，高 DPR 下也清晰
const thumb = useThumbnail(selectedFile, 'xl-fit')
const previewVideoId = computed(() => {
  const file = selectedFile.value
  return file?.type === 'video' && file.id !== fileStore.renamingFileId ? file.id : null
})

// poster 只在首次播放前显示，暂停或拖动进度条时保持当前帧。
const videoPoster = computed(() => {
  const file = selectedFile.value
  if (!file || previewVideoId.value === null) return undefined
  if (file.cover_path || inLibraryView.value) {
    return thumbnailApi.getThumbnailUrlByPath(file.cover_path || file.path, 'xl-fit')
  }
  return thumbnailApi.getVideoPosterUrl(file.id)
})

/** 停掉预览视频并断开媒体流 */
function releaseVideo() {
  const video = videoRef.value
  if (video) { video.pause(); video.removeAttribute('src'); video.load() }
}
// 在 Vue 替换或移除旧元素前断开流，避免 Windows 继续锁住刚切走或正在改名的视频。
watch(previewVideoId, (_, previous) => {
  if (previous !== null) releaseVideo()
})
onBeforeUnmount(() => {
  releaseVideo()
  mediaRequestId = null
})

/** 预览框比例的上下限：过高的竖图先夹到 9:16，再由样式里的最大高度限高后完整显示；超宽的横幅不压成一条线 */
const PREVIEW_RATIO_MIN = 9 / 16
const PREVIEW_RATIO_MAX = 21 / 9

/** 有画面可预览（图片、视频）；其他类型只显示类型图标 */
const hasMediaPreview = computed(() => {
  const type = selectedFile.value?.type
  return type === 'image' || type === 'video'
})

// 预览框比例：画面真实比例；未载入时先用列表里探测到的宽高，再不行用 16:9
const previewRatio = computed(() => {
  const file = selectedFile.value
  const known = naturalRatio.value ?? (file?.width && file?.height ? file.width / file.height : null)
  return known ? Math.min(Math.max(known, PREVIEW_RATIO_MIN), PREVIEW_RATIO_MAX) : 16 / 9
})

/** 预览图载入：只认当前地址的真图（迟到的旧图、1×1 占位不改比例），再交给缩略图状态 */
function onPreviewImageLoad(event: Event) {
  const image = event.target as HTMLImageElement
  if (isCurrentSource(image, thumb.url.value) && (image.naturalWidth > 1 || image.naturalHeight > 1)) {
    naturalRatio.value = image.naturalWidth / image.naturalHeight
  }
  thumb.onLoad(event)
}

const submitting = ref(false)
const editFileId = ref<number | null>(null)
// 媒体库视角下打开弹窗时文件的路径：按它只列文件所在工作区与全局的标签；工作区视角为空
const dialogFilePath = ref<string | null>(null)
// 打开弹窗时勾着的标签：保存时只提交与它的差别，没列出的标签（维度与取值、别的工作区的）不受影响
const openedTagIds = ref<number[]>([])

/**
 * 标签在弹窗里是否不列出。
 *
 * 弹窗的规则是「列出的就能改，没列出的原样并回」：媒体库的维度与取值一律不列；
 * 媒体库视角下 tagStore 里装着全部工作区的标签，另外不列文件所在工作区以外的那些。
 * tagStore 里没有的 id 不算隐藏（保持旧语义：勾选后按用户的选择整体替换）。
 *
 * @param id 标签 id
 * @param filePath 媒体库视角下文件的路径；工作区视角为 null（tagStore 里只有本工作区与全局的）
 * @returns 不列出时为 true
 */
function hiddenInDialog(id: number, filePath: string | null): boolean {
  if (tagStore.libraryTagIds.has(id)) return true
  if (filePath === null) return false
  // 与媒体信息区「其他标签」一行共用同一判定，行里列出的就是弹窗里能改的
  return isOutsideFileWorkspace(tagStore.tagMap.get(id), filePath)
}

/** 标签弹窗里可勾选的标签：普通标签；媒体库视角下只限文件所在工作区与全局的 */
const dialogTags = computed(() => tagStore.tags.filter(tag => !hiddenInDialog(tag.id, dialogFilePath.value)))

function openTagDialog() {
  if (!selectedFile.value) return
  const file = selectedFile.value
  const tagIds = file.tag_ids
  editFileId.value = file.id
  dialogFilePath.value = inLibraryView.value ? (file.path ?? '') : null
  // 打开时勾着的另记一份，保存时只提交与它的差别
  selectedTagIds.value = tagIds.filter(id => !hiddenInDialog(id, dialogFilePath.value))
  openedTagIds.value = [...selectedTagIds.value]
  showTagDialog.value = true
}

// 浏览器 <video> 可原生播放的容器；其余走服务端转码流
const NATIVE_PLAYABLE = new Set(['mp4', 'webm', 'ogg', 'ogv', 'mov', 'm4v'])

function isNativePlayable(file: { ext?: string; name?: string }): boolean {
  const ext = (file.ext || file.name?.split('.').pop() || '')
    .toLowerCase()
    .replace(/^\./, '')
  return NATIVE_PLAYABLE.has(ext)
}

const previewUrl = computed(() => {
  if (!selectedFile.value) return ''
  // 图片使用缩略图API
  if (selectedFile.value.type === 'image') {
    return thumb.url.value
  }
  // 视频：原生格式直传原始文件，其余走转码流（ts/rmvb/wmv 等）
  if (selectedFile.value.type === 'video') {
    return isNativePlayable(selectedFile.value)
      ? thumbnailApi.getFileUrl(selectedFile.value.id)
      : thumbnailApi.getTranscodeUrl(selectedFile.value.id)
  }
  return ''
})

// 标签区列出的文件标签：工作区视角去掉属于媒体库的标签（判定用 store 上缓存的 libraryTagIds）
const fileTags = computed(() => {
  if (!selectedFile.value) return []
  const tagIds = selectedFile.value.tag_ids
  return tagStore.getTagsByIds(inLibraryView.value ? tagIds : tagStore.withoutLibraryTags(tagIds))
})

// 仅视频/音频展示媒体属性行（音频无分辨率，模板内单独判断）
const showMediaMeta = computed(() => {
  const type = selectedFile.value?.type
  return type === 'video' || type === 'audio'
})

// 拉取当前文件的媒体元数据；非媒体文件直接清空，不发请求
async function loadMediaInfo(fileId: number | null) {
  mediaInfo.value = null
  mediaError.value = false
  mediaRequestId = fileId

  if (fileId === null || !showMediaMeta.value) {
    mediaLoading.value = false
    return
  }

  // 列表接口已带回媒体字段：后端此前探测过，直接同步渲染，
  // 与文件名/大小等属性同一帧出现，不发请求也无加载态
  const cached = selectedFile.value
  if (cached && cached.id === fileId && hasMediaFields(cached)) {
    mediaInfo.value = {
      file_id: fileId,
      duration: cached.duration,
      width: cached.width,
      height: cached.height,
      bitrate: cached.bitrate,
    }
    mediaLoading.value = false
    return
  }

  mediaLoading.value = true
  try {
    const info = await fileApi.getMediaInfo(fileId)
    // 请求期间用户已切到别的文件：丢弃过期结果
    if (mediaRequestId !== fileId) return
    mediaInfo.value = info
    // 回填到列表数据，使本会话内再次选中该文件时走同步分支（无请求、无加载态）
    fileStore.updateFileMediaInfo(fileId, info)
  } catch (error) {
    if (mediaRequestId !== fileId) return
    console.error('Failed to load media info:', error)
    mediaInfo.value = null
    mediaError.value = true
  } finally {
    if (mediaRequestId === fileId) {
      mediaLoading.value = false
    }
  }
}

// 列表数据里是否已带回媒体元数据（即后端此前已探测过该文件）。
// 视频看分辨率、音频看时长/比特率——音频本身没有分辨率，不能只判 width。
function hasMediaFields(file: FileSummary): boolean {
  if (file.type === 'video') {
    return file.width != null && file.height != null
  }
  return file.duration != null || file.bitrate != null
}

// 媒体属性的三态显示：加载中 / 请求失败 / 已取到值（取不到时为 '-'）
function mediaText(formatted: string): string {
  if (mediaLoading.value) return '读取中…'
  if (mediaError.value) return '读取失败'
  return formatted
}

// 时长格式化为 HH:MM:SS（不足 1 小时省略小时段）
function formatDuration(seconds?: number | null): string {
  if (!seconds || seconds <= 0 || !Number.isFinite(seconds)) return '-'
  const total = Math.round(seconds)
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = total % 60
  const pad = (n: number) => String(n).padStart(2, '0')
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${m}:${pad(s)}`
}

// 分辨率格式化为「1920 × 1080」
function formatResolution(width?: number | null, height?: number | null): string {
  if (!width || !height) return '-'
  return `${width} × ${height}`
}

// 比特率格式化：≥1 Mbps 用 Mbps，否则用 kbps
function formatBitrate(bitrate?: number | null): string {
  if (!bitrate || bitrate <= 0) return '-'
  if (bitrate >= 1_000_000) return `${(bitrate / 1_000_000).toFixed(2)} Mbps`
  return `${Math.round(bitrate / 1000)} kbps`
}

async function handleVideoError(event: Event) {
  const video = event.target as HTMLVideoElement
  console.error('Video error:', video.error)
  // 转码流也可能因源编码异常/文件损坏失败：提示并提供系统播放器降级入口
  try {
    await ElMessageBox.confirm(
      '该视频无法在线播放，可能是格式不受支持或文件损坏。是否用系统播放器打开？',
      '无法在线播放',
      { confirmButtonText: '用系统播放器打开', cancelButtonText: '取消', type: 'warning' },
    )
    if (selectedFile.value) {
      await openFile()
    }
  } catch {
    // 用户取消，不做处理
  }
}

watch(() => selectedFile.value, (file) => {
  if (file && !showTagDialog.value) {
    selectedTagIds.value = [...file.tag_ids]
  }
})

// 换了活动文件：收起路径气泡，预览比例改用新文件的（列表刷新换成同一文件的新对象时不动）
watch(() => selectedFile.value?.id ?? null, () => {
  hidePathPopover()
  naturalRatio.value = null
})

// 详情始终跟随最后点选的活动文件，多选数量变化不影响预览和媒体信息。
watch(
  () => selectedFile.value?.id ?? null,
  loadMediaInfo,
  { immediate: true }
)

function formatSize(bytes: number): string {
  if (bytes === 0) return '0 B'
  const k = 1024
  const sizes = ['B', 'KB', 'MB', 'GB']
  const i = Math.floor(Math.log(bytes) / Math.log(k))
  return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i]
}

function formatDate(timestamp: number | undefined): string {
  if (!timestamp) return '-'
  return new Date(timestamp * 1000).toLocaleString()
}

async function openFile() {
  if (!selectedFile.value) return
  try {
    // 使用Tauri后端打开文件
    await invoke('open_file', { path: selectedFile.value.path })
  } catch (error) {
    console.error('Failed to open file:', error)
    ElMessage.error(`无法打开文件：${error}`)
  }
}

async function openFolder() {
  if (!selectedFile.value) return
  try {
    // 获取文件夹路径（处理Windows和Unix路径）
    const path = selectedFile.value.path
    const lastSlash = path.lastIndexOf('\\') > path.lastIndexOf('/') ? path.lastIndexOf('\\') : path.lastIndexOf('/')
    const folderPath = lastSlash > 0 ? path.substring(0, lastSlash) : path
    // 使用Tauri后端打开文件夹并选中文件
    await invoke('open_folder', { path: folderPath, filePath: selectedFile.value.path })
  } catch (error) {
    console.error('Failed to open folder:', error)
    ElMessage.error(`无法打开所在目录：${error}`)
  }
}

async function confirmRemoveTag(tag: { id: number; name: string; color?: string }) {
  if (!selectedFile.value || submitting.value) return
  const fileId = selectedFile.value.id
  const kept = selectedFile.value.tag_ids.filter(id => id !== tag.id)
  submitting.value = true
  try {
    try {
      await ElMessageBox.confirm(`确定要移除标签 "${tag.name}" 吗？`, '确认移除', { type: 'warning' })
    } catch { return }
    // 只提交要去掉的这一个：手里的标签清单可能已经过期，整体替换会丢掉后来加的
    const resp = await fileApi.updateTags(fileId, { tag_ids: [tag.id], mode: 'remove' })
    fileStore.updateFileTags(fileId, resp?.tag_ids ?? kept)
    await tagStore.reloadTags()
    ElMessage.success('标签已移除')
  } catch (error: any) { ElMessage.error(error?.response?.data?.detail || '标签移除失败') }
  finally { submitting.value = false }
}

async function saveTags() {
  if (editFileId.value === null || submitting.value) return
  const fileId = editFileId.value
  // 只提交在弹窗里改动的：没列出的标签（维度与取值、别的工作区的）与打开弹窗之后别处加的都不受影响
  const wanted = new Set(selectedTagIds.value), original = new Set(openedTagIds.value)
  const added = [...wanted].filter(id => !original.has(id))
  const removed = [...original].filter(id => !wanted.has(id))
  submitting.value = true
  try {
    if (added.length) {
      const resp = await fileApi.updateTags(fileId, { tag_ids: added, mode: 'add' })
      if (resp?.tag_ids) fileStore.updateFileTags(fileId, resp.tag_ids)
      else fileStore.addTagsToFile(fileId, added)
    }
    if (removed.length) {
      const resp = await fileApi.updateTags(fileId, { tag_ids: removed, mode: 'remove' })
      if (resp?.tag_ids) fileStore.updateFileTags(fileId, resp.tag_ids)
      else fileStore.removeTagsFromFiles([fileId], removed)
    }
    await tagStore.reloadTags()
    showTagDialog.value = false
    ElMessage.success('标签更新成功')
  } catch (error: any) { ElMessage.error(error?.response?.data?.detail || '标签更新失败') }
  finally { submitting.value = false }
}
</script>

<style scoped>
.detail-panel {
  /* 默认折叠（宽度为 0），通过 .visible 展开。
     进出场滑动由 MainLayout 的 .detail-dock 容器负责，这里不再对宽度做过渡：
     宽度过渡会让拖动调节条时面板滞后于指针。 */
  width: 0;
  flex-shrink: 0;
  border-left: 0px solid var(--color-border);
  background: var(--color-bg-secondary);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.detail-panel.visible {
  width: var(--detail-panel-width);
  border-left-width: 1px;
  overflow-y: auto;
}

/* 根节点可聚焦只是为了接住栏内空白处的点击（见模板注释），不画焦点框 */
.detail-panel:focus,
.detail-panel:focus-visible {
  outline: none;
}

/* 内容超出时整栏滚动：各区块都不收缩。
   否则列向 flex 会先压缩 overflow:hidden 的预览区（它的自动最小高度为 0），而不是让整栏滚动 */
.detail-panel > * {
  flex-shrink: 0;
}

.empty {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  color: var(--color-text-tertiary);
  font-size: 13px;
}

/* 内容浮现：面板滑入时属性区、标签区依次跟进；切换活动文件时（两者按文件 id 重建）
   重放同一动画。起点保留部分不透明度，方向键连续切换文件时不至于整块闪烁。 */
@keyframes detail-content-in {
  from { opacity: 0.25; translate: 0 6px; }
}

.info,
.tags-section {
  animation: detail-content-in var(--motion-base) var(--ease-out) backwards;
}

.info { animation-delay: 30ms; }
.tags-section { animation-delay: 80ms; }

/* 图标预览（非图片/视频）出现时轻微弹出 */
.icon-preview {
  animation: th-pop-in var(--motion-base) var(--ease-spring);
}

/* ── UI-09-01 预览区 ──
   宽度铺满详情栏，高度按画面比例（--preview-ratio，未载入时 16:9）；
   过高的画面限高后完整显示，两侧露出底色，不裁切 */
.preview {
  position: relative;
  width: 100%;
  aspect-ratio: var(--preview-ratio, 16 / 9);
  max-height: min(60vh, 560px);
  background: var(--color-bg-tertiary);
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
}

/* 文档、音频等没有画面的类型：矮一些的框，只放类型图标 */
.preview.icon-only {
  aspect-ratio: 2 / 1;
}

.preview-media {
  display: block;
  width: 100%;
  height: 100%;
  object-fit: contain;
}

/* 预览图出了真图再淡入：占位（1×1 透明图）、出错时的破图标都不露出来 */
.preview-image {
  opacity: 0;
  transition: opacity var(--motion-base) var(--ease-out);
}

.preview-image.ready {
  opacity: 1;
}

.preview-placeholder {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  color: var(--color-text-tertiary);
  pointer-events: none;
}

.preview-retry {
  position: absolute;
  left: 50%;
  top: 50%;
  transform: translate(-50%, -50%);
  padding: 6px 12px;
  border: 1px solid var(--color-border);
  border-radius: 8px;
  background: var(--color-bg-secondary);
  color: var(--color-text-secondary);
  font: inherit;
  font-size: 12px;
  cursor: pointer;
}

.preview-retry:hover {
  color: var(--color-accent);
  border-color: var(--color-accent);
}

.icon-preview {
  color: var(--color-text-tertiary);
}

/* ── 区块：属性区与标签区（含媒体库视角的媒体信息区）同一套内边距，之间 1px 分隔线 ── */
.info,
.tags-section {
  padding: 14px 16px;
  border-bottom: 1px solid var(--color-border);
}

.name {
  font-size: 15px;
  font-weight: 600;
  line-height: 1.45;
  color: var(--color-text-primary);
  margin: 0 0 12px 0;
  word-break: break-all;
}

/* 文件名作为「打开文件」入口：与路径字段同一套悬停反馈 */
.name-link {
  position: relative;
  isolation: isolate;
  cursor: pointer;
  width: fit-content;
  max-width: 100%;
  padding: 2px 6px;
  margin: -2px -6px 10px;
  border-radius: 6px;
}

.name-link::before {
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

.name-link:hover::before,
.name-link:focus-visible::before {
  opacity: 1;
}

.name-link:focus-visible {
  outline: none;
}

/* ── UI-09-02 属性表：两列网格，属性名列按最长的那个定宽，所有值左缘对齐 ── */
.meta-list {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  column-gap: 6px;
  row-gap: 4px;
  /* 基线对齐：属性名与字段值的文字底部齐平 */
  align-items: baseline;
  line-height: 1.6;
}

/* 每行的外壳不占格子：属性名与值直接成为网格的两列 */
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
  /* 统一为可换行：长文本整体折行而非截断 */
  overflow-wrap: anywhere;
  word-break: break-word;
  /* 所有字段值共用同一内边距：链接悬停出现背景框时不产生位移，
     且各行文字起始位置保持一致（含非链接字段） */
  padding: 2px 6px;
  border-radius: 6px;
}

/* 可点击字段（文件名 / 路径）：常态与普通文字完全一致——不着色、不加下划线；
   仅在悬停时浮出圆角渐变背景作为可点击提示 */
.value-link {
  position: relative;
  /* 自成层叠上下文，使 z-index:-1 的伪元素停留在本元素内部
     （否则会沉到面板背景之下而不可见） */
  isolation: isolate;
  cursor: pointer;
  /* 收缩到内容宽度，避免短路径出现横贯整行的高亮块 */
  max-width: fit-content;
}

/* 渐变背景由伪元素承载：常态 opacity 0 完全不可见，
   悬停时淡入，避免直接给元素设 background-image 导致常态就有底色 */
.value-link::before {
  content: '';
  position: absolute;
  inset: 0;
  z-index: -1;
  border-radius: 6px;
  /* 沿用全局 .gradient-accent 的 135deg 走向；两端均为主题变量，深浅色自适应 */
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

/* ── UI-09-04 路径一行：单行省略的路径，行尾两个图标按钮 ── */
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

/* ── UI-09-03 标签区 ── */
.section-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  margin-bottom: 10px;
}

/* 区块标题：与媒体信息区（LibraryMetaSection）的标题同一套字号与颜色 */
.section-title {
  margin: 0;
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.02em;
  color: var(--color-text-secondary);
}

.tag-list {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}

.file-tag {
  cursor: default;
}

.add-tag-btn {
  height: 24px;
  padding: 0 4px;
}

.no-tags {
  font-size: 13px;
  color: var(--color-text-tertiary);
}

/* 标签区作为面板末节，补足底部留白 */
.tags-section:last-child {
  border-bottom: none;
  padding-bottom: 20px;
}
</style>
