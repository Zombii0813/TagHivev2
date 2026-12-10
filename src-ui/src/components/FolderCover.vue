<template>
  <!-- 目录封面：UI-08-06 目录卡片与 UI-09-07 目录详情区共用。
       自定义封面优先；没有（或封面文件已丢失）时用目录里前四个图片/视频拼 2x2；都没有时显示文件夹图标。
       图片都取原比例缩略图，按比例缩放后填满格子、居中裁剪，没有深色边 -->
  <div class="folder-cover">
    <!-- 自动拼图：缩略图还没生成时格子先露出底色，生成好之后自动换上（ThumbnailImage 等 thumbnail_ready）。
         刚设上自定义封面、新封面还没载入时，拼图垫在下面，不先退回空白 -->
    <div
      v-if="showGrid"
      class="cover-grid"
      :class="`cover-grid--${cells.length}`"
    >
      <ThumbnailImage
        v-for="cell in cells"
        :key="`${cell.id}:${cellSizeOf()}`"
        class="cover-cell"
        :file="cell"
        :size="cellSizeOf()"
      />
    </div>
    <!-- 没有可拼的图片，也没有自定义封面 -->
    <el-icon v-else-if="!customUrl" :size="iconSize ?? 52" class="cover-empty">
      <Folder />
    </el-icon>

    <!-- 自定义封面：单张铺满。换封面时上一张垫在下面，新图载入并解码完成、淡入之后才撤掉 -->
    <template v-if="customUrl || staleCustomUrl">
      <img
        v-if="staleCustomUrl"
        class="cover-custom cover-stale"
        :src="staleCustomUrl"
        alt=""
        aria-hidden="true"
        draggable="false"
      />
      <img
        v-if="customUrl"
        class="cover-custom"
        :class="{ ready: customShown, instant: customInstant }"
        :src="customUrl"
        alt=""
        draggable="false"
        @load="handleCustomLoad"
        @error="handleCustomError"
      />
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, onScopeDispose, ref, watch } from 'vue'
import { Folder } from '@element-plus/icons-vue'
import ThumbnailImage from './ThumbnailImage.vue'
import { thumbnailApi, type ThumbnailSize } from '../api/thumbnails'
import { isCurrentSource, useCoverSwap, STALE_HOLD_MS, type CoverStatus } from '../composables/useCoverSwap'
import type { ChildDir } from '../types'
import { coverMemory, customCoverKey } from '../utils/coverMemory'

const props = defineProps<{
  dir: ChildDir
  /** 拼图里每一格的取图规格（两格及以上时） */
  cellSize: ThumbnailSize
  /** 整个封面框只有一张图时的取图规格（自定义封面、只有一格的拼图）；不传时同 cellSize */
  soloSize?: ThumbnailSize
  /** 没有图片时文件夹图标的大小 */
  iconSize?: number
}>()

// 最多取 4 张拼 2x2；旧后端没有 cover_files 时当作没有拼图
const cells = computed(() => (props.dir.cover_files ?? []).slice(0, 4))
const soloSize = computed(() => props.soloSize ?? props.cellSize)
/** 拼图格子的取图规格：只有一格时它铺满整个封面框，用大一档的规格 */
function cellSizeOf(): ThumbnailSize {
  return cells.value.length === 1 ? soloSize.value : props.cellSize
}

// ── 自定义封面 ──
// 按路径取图（后端未命中时同步生成，不会回透明占位）。载入成功过的封面记在 coverMemory 里，
// 卡片重建（进出目录、列表刷新）时直接就绪、不淡入；载入失败（封面文件被删、不是图片）时退回拼图
const customPath = computed(() => props.dir.cover_path || '')
const customState = ref<CoverStatus>('pending')
const customKey = computed(() => (customPath.value ? customCoverKey(customPath.value, soloSize.value) : ''))
function restoreCustom() {
  customState.value = customKey.value && coverMemory.get(customKey.value) !== undefined ? 'ready' : 'pending'
}
restoreCustom()

const customUrl = computed(() =>
  customPath.value && customState.value !== 'error'
    ? thumbnailApi.getThumbnailUrlByPath(customPath.value, soloSize.value)
    : ''
)
// 换图双缓冲：必须在封面状态建好之后调用，重建的卡片才能第一帧就直接显示
const customSwap = useCoverSwap(customUrl, customState)
const { shown: customShown, staleUrl: staleCustomUrl, instant: customInstant } = customSwap

// 从拼图换成自定义封面（刚在详情栏设上）：新封面载入、淡入完成之前，拼图垫在下面
const gridUnderlay = ref(false)
let underlayTimer: ReturnType<typeof setTimeout> | undefined
watch(customKey, (next, prev) => {
  clearTimeout(underlayTimer)
  gridUnderlay.value = !!next && !prev && cells.value.length > 0
  restoreCustom()
})
watch(customShown, shown => {
  if (!shown || !gridUnderlay.value) return
  clearTimeout(underlayTimer)
  underlayTimer = setTimeout(() => { gridUnderlay.value = false }, customInstant.value ? 0 : STALE_HOLD_MS)
})
onScopeDispose(() => clearTimeout(underlayTimer))

/** 显示拼图：没有自定义封面（或它载入失败），或者刚换成自定义封面、新图还没淡入完成 */
const showGrid = computed(() => cells.value.length > 0 && (!customUrl.value || gridUnderlay.value))

function handleCustomLoad(event: Event) {
  const image = event.target as HTMLImageElement
  // 旧地址迟到的 load 直接忽略
  if (!isCurrentSource(image, customUrl.value)) return
  customState.value = 'ready'
  coverMemory.remember(customKey.value, 0)
  customSwap.present(image)
}

function handleCustomError() {
  customState.value = 'error'
  gridUnderlay.value = false
  if (customKey.value) coverMemory.forget(customKey.value)
}
</script>

<style scoped>
.folder-cover {
  position: relative;
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
}

/* 2x2 拼图：格子之间 2px 缝 */
.cover-grid {
  position: absolute;
  inset: 0;
  display: grid;
  gap: 2px;
  grid-template-columns: 1fr 1fr;
  grid-template-rows: 1fr 1fr;
}

/* 一张铺满，两张横向平分，三张时第一张跨整行 */
.cover-grid--1 {
  grid-template-columns: 1fr;
  grid-template-rows: 1fr;
}

.cover-grid--2 {
  grid-template-rows: 1fr;
}

.cover-grid--3 .cover-cell:first-child {
  grid-column: span 2;
}

.cover-cell {
  min-width: 0;
  min-height: 0;
}

.cover-empty {
  color: var(--color-text-tertiary);
}

/* 自定义封面：单张铺满，按比例缩放后居中裁剪；就绪后淡入 */
.cover-custom {
  position: absolute;
  inset: 0;
  display: block;
  width: 100%;
  height: 100%;
  object-fit: cover;
  object-position: center;
  opacity: 0;
  transition: opacity var(--motion-slow) var(--ease-standard);
}

.cover-custom.ready {
  opacity: 1;
}

/* 缓存命中时不淡入 */
.cover-custom.instant {
  transition: none;
}

/* 换封面时垫在下面的上一张图 */
.cover-custom.cover-stale {
  opacity: 1;
  transition: none;
  pointer-events: none;
}
</style>
