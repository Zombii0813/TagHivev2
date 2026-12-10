<template>
  <!-- 外观与 UI-08-15 媒体卡片统一（共用样式见 styles/cards.css 的 .th-card）：卡片透明，
       圆角与阴影画在封面上，封面图按比例缩放后填满方形封面框、居中裁剪 -->
  <div
    class="file-card"
    :class="['th-card', { selected, active, 'multi-select': multiSelect, 'pick-pulse': pulsing }]"
    :title="file.name"
    :style="cardStyle"
  >
    <div class="cover">
      <!-- 换图时垫在下面的上一张图：新图载入并解码完成、淡入之后才撤掉，中间不退回占位 -->
      <img
        v-if="staleUrl"
        class="cover-stale"
        :src="staleUrl"
        alt=""
        aria-hidden="true"
        draggable="false"
      />
      <!-- 保留 loading="lazy"：资源管理器的文件网格不虚拟化，一页文件都挂着，靠它推迟视口外的请求 -->
      <img
        v-if="hasThumbnail && thumbnailUrl"
        :src="thumbnailUrl"
        :alt="file.name"
        loading="lazy"
        draggable="false"
        :class="{ ready: imageLoaded, instant: imageInstant }"
        @load="handleImageLoad"
        @error="handleImageError"
      />
      <!-- 封面还没出来、出不来，或者这类文件本来就没有画面时的占位；换图期间有旧图垫着时不出现 -->
      <div v-if="!imageLoaded && !staleUrl" class="cover-placeholder">
        <el-icon :size="hasThumbnail ? 24 : 40">
          <Picture v-if="file.type === 'image'" />
          <VideoCamera v-else-if="file.type === 'video'" />
          <Headset v-else-if="file.type === 'audio'" />
          <Document v-else-if="file.type === 'doc'" />
          <Folder v-else />
        </el-icon>
        <button v-if="imageError" type="button" class="cover-retry" @click.stop="retry">预览失败，重试</button>
      </div>
      <div
        class="card-check"
        :class="{ checked: selected }"
        @click.stop="emit('checkbox-click', file.id)"
      >
        <svg viewBox="0 0 12 12" class="check-icon" aria-hidden="true">
          <polyline points="2,6 5,9 10,3" stroke="currentColor" stroke-width="1.8" fill="none" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </div>
    </div>
    <div class="card-title">{{ file.name }}</div>
    <div class="card-meta">
      <span class="size">{{ formatSize(file.size) }}</span>
      <span v-if="shownTagIds.length" class="tag-count">
        <span
          v-for="tagId in shownTagIds.slice(0, 3)"
          :key="tagId"
          class="tag-dot"
          :style="{ backgroundColor: getTagColor(tagId) }"
        ></span>{{ shownTagIds.length }} 个标签
      </span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, inject } from 'vue'
import { FILE_PULSE_KEY } from './filePulse'
import { useCoverSwap } from '../composables/useCoverSwap'
import { useThumbnail } from '../composables/useThumbnail'
import { Document, VideoCamera, Headset, Folder, Picture } from '@element-plus/icons-vue'
import { useFileStore } from '../stores/files'
import { useTagStore } from '../stores/tags'
import type { FileSummary } from '../types'
import { CARD_GAP, CARD_PADDING, GRID_COVER_SIZE } from '../utils/cardLayout'

const props = defineProps<{
  // 仅使用 FileSummary 字段（id/name/path/type/size/tag_ids）；
  // 列表与 explorer 网格传入的都是 FileSummary。
  file: FileSummary
  selected: boolean
  /** 是否为详情栏正在显示的那一项：描边加深 */
  active?: boolean
  multiSelect?: boolean
  /** 卡片宽度（像素），即卡片大小滑块的值；高度见 utils/cardLayout.ts 的 fileCardHeight */
  size?: number
}>()

const emit = defineEmits<{
  'checkbox-click': [id: number]
}>()

const tagStore = useTagStore()
const fileStore = useFileStore()

// 刚被定位到的那一项（UI-07 的「定位」）闪一下；动画在 styles/cards.css
const pulseId = inject(FILE_PULSE_KEY, null)
const pulsing = computed(() => pulseId?.value === props.file.id)

// 卡片上计数与色点用到的标签。媒体库与工作区分开浏览：工作区视角（含全局视图）
// 不显示属于媒体库的标签（维度与取值），判定用 store 上缓存的 libraryTagIds，不在卡片里另建集合。
// 媒体库网格用的是媒体卡片，这张卡片只在工作区视角出现；万一出现在媒体库视角就照原样显示。
const shownTagIds = computed(() =>
  fileStore.browseMode === 'library' ? props.file.tag_ids : tagStore.withoutLibraryTags(props.file.tag_ids)
)

// 只有图片和视频有画面；其他类型不登记可见路径，也不拼缩略图地址（登记了后端就会去排队生成）。
// 取原比例规格：后端只等比缩放、不铺深色方形底，前端 object-fit: cover 填满封面框，没有黑边。
// 与媒体卡片一样：已经显示过的缩略图在卡片重建（滚动回收、列数变化）时直接显示，不经过占位、也不淡入；
// 列表刷新换成内容相同的新对象时不重新加载；文件内容变化换图时旧图垫底，新图解码完成后再淡入
const hasThumbnail = computed(() => props.file.type === 'image' || props.file.type === 'video')
const {
  url: thumbnailUrl,
  status,
  onLoad,
  onError: handleImageError,
  retry,
} = useThumbnail(computed(() => (hasThumbnail.value ? props.file : undefined)), GRID_COVER_SIZE)
// 换图双缓冲：必须在 useThumbnail 之后调用，重建的卡片才能第一帧就直接显示
const coverSwap = useCoverSwap(thumbnailUrl, status)
const { staleUrl, instant: imageInstant } = coverSwap
const imageLoaded = computed(() => hasThumbnail.value && coverSwap.shown.value)
const imageError = computed(() => hasThumbnail.value && status.value === 'error')

function handleImageLoad(event: Event) {
  onLoad(event)
  coverSwap.present(event.target as HTMLImageElement)
}

// 卡片样式：宽度跟着卡片大小滑块；内边距与间隔取 cardLayout.ts 的常量，与行高计算同一来源
const cardStyle = computed(() => ({
  ...(props.size ? { width: `${props.size}px`, maxWidth: `${props.size}px` } : {}),
  padding: `${CARD_PADDING}px`,
  gap: `${CARD_GAP}px`,
}))

function formatSize(bytes: number): string {
  if (bytes === 0) return '0 B'
  const k = 1024
  const sizes = ['B', 'KB', 'MB', 'GB']
  const i = Math.floor(Math.log(bytes) / Math.log(k))
  return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i]
}

function getTagColor(tagId: number): string {
  const tag = tagStore.getTagById(tagId)
  return tag?.color || '#ccc'
}
</script>

<style scoped>
/* 通用外观（透明卡片、封面圆角与阴影、悬停上浮、选中底色、勾选角标）见 styles/cards.css，
   这里只留文件卡片自己的排版 */
.file-card {
  width: 100%;
}

/* 方形封面框：边长 = 卡片宽 - 边框 2 - 内边距 * 2 */
.cover {
  width: 100%;
  aspect-ratio: 1;
}

/* 文件名一行，超出省略；高度要与 cardLayout.ts 的 FILE_CARD_INFO_HEIGHT 对得上 */
.card-title {
  white-space: nowrap;
  text-overflow: ellipsis;
}

.card-meta .size {
  flex-shrink: 0;
}

.tag-count {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}

.tag-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex-shrink: 0;
}
</style>
