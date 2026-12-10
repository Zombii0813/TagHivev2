<template>
  <!-- 外观与 UI-08-03 文件卡片统一（共用样式见 styles/cards.css 的 .th-card）：卡片透明，
       圆角与阴影画在封面上，封面图按比例缩放后填满封面框（海报 2:3、画面 16:9）、居中裁剪 -->
  <div
    class="media-card"
    :class="['th-card', variant, { selected, active, 'multi-select': multiSelect, 'drop-on': dropActive, 'pick-pulse': pulsing }]"
    :title="file.name"
    :style="cardStyle"
  >
    <div class="cover" :style="coverStyle">
      <!-- 换封面时垫在下面的上一张图：新图载入并解码完成、淡入之后才撤掉，中间不退回占位 -->
      <img
        v-if="staleCoverUrl"
        class="cover-stale"
        :src="staleCoverUrl"
        alt=""
        aria-hidden="true"
        draggable="false"
      />
      <!-- 不用 loading="lazy"：文件区已按行虚拟化，只挂载可见行与缓冲区，懒加载只会推迟已缓存的图出图 -->
      <img
        v-if="coverUrl"
        :src="coverUrl"
        :alt="title"
        draggable="false"
        :class="{ ready: coverShown, instant: coverInstant }"
        @load="handleCoverLoad"
        @error="handleCoverError"
      />
      <!-- 时长角标贴着封面右下角，压在占位内容之上 -->
      <span v-if="layout === 'frame' && durationText" class="cover-time">{{ durationText }}</span>
      <!-- 封面还没出来、出不来、或者这类文件本来就没有画面时的占位；换图期间有旧图垫着时不出现 -->
      <div v-if="!coverShown && !staleCoverUrl" class="cover-placeholder">
        <el-icon :size="22">
          <Picture v-if="file.type === 'image'" />
          <Headset v-else-if="file.type === 'audio'" />
          <VideoCamera v-else-if="file.type === 'video'" />
          <Document v-else />
        </el-icon>
        <span class="cover-name">{{ file.name }}</span>
        <button v-if="coverFailed" type="button" class="cover-retry" @click.stop="retryCover">预览失败，重试</button>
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
    <div class="card-title">{{ title }}</div>
    <div class="card-meta">
      <span v-for="text in metaTexts" :key="text">{{ text }}</span>
    </div>
    <div v-if="note" class="media-note" :class="{ done: note.done }">{{ note.text }}</div>
  </div>
</template>

<script setup lang="ts">
import { computed, inject, ref, watch } from 'vue'
import { Document, Headset, Picture, VideoCamera } from '@element-plus/icons-vue'
import { thumbnailApi } from '../../api/thumbnails'
import { isCurrentSource, useCoverSwap, type CoverStatus } from '../../composables/useCoverSwap'
import { useThumbnail } from '../../composables/useThumbnail'
import { useFileStore } from '../../stores/files'
import { useLibraryStore } from '../../stores/library'
import type { CardStyle, FileSummary } from '../../types'
import { CARD_GAP, CARD_PADDING, GRID_COVER_SIZE } from '../../utils/cardLayout'
import { coverMemory, customCoverKey } from '../../utils/coverMemory'
import {
  cardStyleSpec,
  fileStem,
  formatDuration,
  formatResolution,
  mediaCoverHeight,
} from '../../utils/libraryDisplay'
import { FILE_PULSE_KEY } from '../filePulse'

const props = defineProps<{
  file: FileSummary
  /** 卡片样式：决定封面比例（2:3、16:9、3:4、4:3、1:1）与信息行写法 */
  variant: CardStyle
  selected: boolean
  /** 是否为详情栏正在显示的那一项 */
  active?: boolean
  multiSelect?: boolean
  /** 正有标签拖到这张卡片上 */
  dropActive?: boolean
  /** 卡片宽度（像素） */
  width: number
}>()

const emit = defineEmits<{
  'checkbox-click': [id: number]
}>()

const fileStore = useFileStore()
const libraryStore = useLibraryStore()

// ── 封面 ──
// 优先用手动指定的封面（或同目录里按约定找到的封面图），否则用文件自己的缩略图。
// 有封面图时不登记文件缩略图：登记了后端就会去排队生成一张用不上的图。
// 两种来源都取原比例规格（GRID_COVER_SIZE，与文件卡片同一份）：后端只等比缩放、不铺深色方形底，
// 前端 object-fit: cover 让画面填满封面框、居中裁剪，不留空白，也没有黑边。
//
// 界面稳定：卡片在滚动回收、列数变化时会卸载重建，列表刷新会把文件换成内容相同的新对象。
// 封面状态有跨实例记忆（文件缩略图在 useThumbnail 里，封面图在 utils/coverMemory.ts），
// 已经显示过的封面在卡片重新出现时直接显示，不经过占位、也不淡入；
// 换封面或文件内容变化时，旧图垫在下面，新图载入并解码完成后再淡入替换（useCoverSwap）。
const customCover = computed(() => props.file.cover_path || '')
const hasOwnThumbnail = computed(() => props.file.type === 'image' || props.file.type === 'video')
const thumbnail = useThumbnail(
  computed(() => (customCover.value || !hasOwnThumbnail.value ? undefined : props.file)),
  GRID_COVER_SIZE
)

// 封面图的加载状态；重试时换一个地址绕开浏览器对失败请求的缓存
const customKey = computed(() => (customCover.value ? customCoverKey(customCover.value, GRID_COVER_SIZE) : ''))
const customState = ref<CoverStatus>('pending')
const customRetry = ref(0)
// 记忆里这张封面图载入过：沿用当时的地址并直接就绪，否则从等待开始
function restoreCustomCover() {
  const known = customKey.value ? coverMemory.get(customKey.value) : undefined
  customRetry.value = known ?? 0
  customState.value = known !== undefined ? 'ready' : 'pending'
}
restoreCustomCover()
watch(customCover, restoreCustomCover)

const coverUrl = computed(() => {
  if (customCover.value) {
    const url = thumbnailApi.getThumbnailUrlByPath(customCover.value, GRID_COVER_SIZE)
    return customRetry.value ? `${url}&retry=${customRetry.value}` : url
  }
  return hasOwnThumbnail.value ? thumbnail.url.value : ''
})
const coverState = computed<CoverStatus>(() => (customCover.value ? customState.value : thumbnail.status.value))
const coverFailed = computed(() => !!coverUrl.value && coverState.value === 'error')

// 换图双缓冲：必须在封面状态建好之后调用，重建的卡片才能第一帧就直接显示
const coverSwap = useCoverSwap(coverUrl, coverState)
const { shown: coverShown, staleUrl: staleCoverUrl, instant: coverInstant } = coverSwap

// 封面载入：封面图直接就绪；文件自己的缩略图交给 useThumbnail 判断（1×1 透明占位仍算等待）。
// 就绪后等解码完成再换上（命中缓存时不淡入）。封面框尺寸固定、图片铺满，
// 就绪前后封面框的几何、底色与阴影都不变，只有图片淡入
function handleCoverLoad(event: Event) {
  const image = event.target as HTMLImageElement
  if (customCover.value) {
    // 旧地址迟到的 load 直接忽略
    if (!isCurrentSource(image, coverUrl.value)) return
    customState.value = 'ready'
    coverMemory.remember(customKey.value, customRetry.value)
  } else {
    thumbnail.onLoad(event)
  }
  coverSwap.present(image)
}

function handleCoverError() {
  if (customCover.value) {
    customState.value = 'error'
    coverMemory.forget(customKey.value)
  } else {
    thumbnail.onError()
  }
}

function retryCover() {
  if (customCover.value) {
    customState.value = 'pending'
    customRetry.value += 1
  } else {
    thumbnail.retry()
  }
}

// ── 文字 ──
const title = computed(() => props.file.title || fileStem(props.file.name))
const durationText = computed(() => formatDuration(props.file.duration))
/** 信息行写法：竖的封面（2:3、3:4）按海报写，其余按画面写，见 CARD_STYLE_SPECS */
const layout = computed(() => cardStyleSpec(props.variant).layout)

const metaTexts = computed(() => {
  const year = props.file.year ? String(props.file.year) : ''
  const resolution = formatResolution(props.file.height)
  if (layout.value === 'poster') return [year, durationText.value, resolution].filter(Boolean)

  // 画面类（16:9、4:3、1:1）卡片的时长已经压在画面右下角，这一行先说「谁拍的」：库里第一个人物类维度的取值
  const library = fileStore.currentLibrary
  const person = library && libraryStore.facetsOf(library).find(facet => facet.facet_kind === 'person')
  const names = library && person
    ? libraryStore.fileValuesOf(library, props.file.tag_ids, person.id).map(tag => tag.name).join(' ')
    : ''
  return [names, year, resolution].filter(Boolean)
})

// 未整理清单里多一行：还缺哪些维度；刚补全、还没离开清单的显示「已补全」。
// 按维度看时补上了所看的维度就算整理好了，哪怕还缺别的，显示「已补上某维度」
const note = computed(() => {
  const library = fileStore.currentLibrary
  const view = fileStore.activeTab.library
  if (!library || !view.unsorted) return null
  const missing = libraryStore.missingFacetsOf(library, props.file.tag_ids)
  if (view.facetId !== null) {
    const focus = libraryStore.facetsOf(library).find(facet => facet.id === view.facetId)
    if (focus && !missing.some(facet => facet.id === focus.id)) {
      return { done: true, text: `已补上${focus.name}` }
    }
  }
  return missing.length
    ? { done: false, text: `还缺${missing.map(facet => facet.name).join('、')}` }
    : { done: true, text: '已补全' }
})

// 刚被定位到的那一项（「随便挑一部」、UI-07 的「定位」）闪一下；动画在 styles/cards.css
const pulseId = inject(FILE_PULSE_KEY, null)
const pulsing = computed(() => pulseId?.value === props.file.id)

// 内边距与间隔取 cardLayout.ts 的常量（与文件卡片同一份），封面高度由 libraryDisplay.ts 定死，
// 与 BrowserView 的行高计算同一来源
const cardStyle = computed(() => ({
  width: `${props.width}px`,
  padding: `${CARD_PADDING}px`,
  gap: `${CARD_GAP}px`,
}))
const coverStyle = computed(() => ({ height: `${mediaCoverHeight(props.variant, props.width)}px` }))
</script>

<style scoped>
/* 通用外观（透明卡片、封面圆角与阴影、悬停上浮、选中与活动底色、占位、勾选角标）见 styles/cards.css，
   这里只留媒体卡片自己的东西 */

.media-card.drop-on {
  border-color: var(--tag-color, var(--color-accent));
  border-style: dashed;
  background: color-mix(in srgb, var(--tag-color, var(--color-accent)) 12%, transparent);
}

.cover-name {
  max-width: 100%;
  font-size: 11px;
  line-height: 1.4;
  overflow: hidden;
  overflow-wrap: anywhere;
  display: -webkit-box;
  -webkit-line-clamp: 3;
  -webkit-box-orient: vertical;
}

/* 时长角标贴着封面右下角；压在占位内容之上 */
.cover-time {
  position: absolute;
  right: 6px;
  bottom: 6px;
  z-index: 1;
  padding: 0 6px;
  border-radius: 4px;
  background: rgba(0, 0, 0, 0.6);
  color: #fff;
  font-size: 11px;
  line-height: 18px;
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.04em;
}

/* 片名最多两行；高度要与 libraryDisplay.ts 里的 MEDIA_CARD_INFO_HEIGHT 对得上 */
.card-title {
  max-height: 36px;
  overflow-wrap: anywhere;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.card-meta span {
  overflow: hidden;
  text-overflow: ellipsis;
}

.card-meta span:first-child {
  flex-shrink: 1;
  min-width: 0;
}

.card-meta span:not(:first-child) {
  flex-shrink: 0;
}

.media-note {
  flex-shrink: 0;
  margin-top: -6px;
  font-size: 12px;
  line-height: 18px;
  color: color-mix(in srgb, var(--color-warning) 72%, var(--color-text-primary));
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.media-note.done {
  color: var(--color-success);
}
</style>
