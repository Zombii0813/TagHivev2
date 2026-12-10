<template>
  <!-- 会自己等缩略图就绪的图片格子：目录卡片拼图（FolderCover）、DLG-09 目录封面选择弹窗与工作区选图（WorkspaceFilePicker）共用。
       后端缓存未命中时先回 1×1 透明占位，这里保持等待，收到 thumbnail_ready 或退避重试后换地址重新加载，
       不必进出目录刷新。图片按比例缩放后填满格子、居中裁剪 -->
  <span class="thumb-image" :class="{ ready: shown }">
    <!-- 换图时垫在下面的上一张图：新图载入并解码完成、淡入之后才撤掉 -->
    <img
      v-if="staleUrl"
      class="thumb-stale"
      :src="staleUrl"
      alt=""
      aria-hidden="true"
      draggable="false"
    />
    <!-- 等待中的图片不能用 display:none 藏起来：懒加载的图片不显示就不会发请求，onLoad 永远等不到；
         所以只用透明度控制。保留 loading="lazy"：资源管理器的目录网格不虚拟化，靠它推迟视口外的请求 -->
    <img
      v-if="url && status !== 'error'"
      :src="url"
      alt=""
      loading="lazy"
      draggable="false"
      :class="{ ready: shown, instant }"
      @load="handleLoad"
      @error="onError"
    />
  </span>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useCoverSwap } from '../composables/useCoverSwap'
import { useThumbnail } from '../composables/useThumbnail'
import type { ThumbnailSize } from '../api/thumbnails'
import type { ThumbnailSource } from '../types'

const props = defineProps<{
  /** 取缩略图的文件：按 id 取图，按 path 对应 thumbnail_ready 事件 */
  file: ThumbnailSource
  /** 取图规格；目录卡片用原比例规格，填满格子时没有深色边 */
  size: ThumbnailSize
}>()

// 缩略图状态：透明占位保持等待；已经显示过的图在格子重建时直接就绪（跨实例记忆在 useThumbnail 里）
const { url, status, onLoad, onError } = useThumbnail(computed(() => props.file), props.size)
// 换图双缓冲：必须在 useThumbnail 之后调用，重建的格子才能第一帧就直接显示
const swap = useCoverSwap(url, status)
const { shown, staleUrl, instant } = swap

/** 图片载入：交给缩略图状态判断（1×1 占位仍算等待），就绪后等解码完成再换上 */
function handleLoad(event: Event) {
  onLoad(event)
  swap.present(event.target as HTMLImageElement)
}
</script>

<style scoped>
.thumb-image {
  position: relative;
  display: block;
  overflow: hidden;
  /* 还没出图时露出的底色：与卡片封面框同一套渐变 */
  background: linear-gradient(160deg, var(--color-bg-tertiary), var(--color-bg-secondary));
}

.thumb-image img {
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

.thumb-image img.ready {
  opacity: 1;
}

/* 缓存命中时不淡入：重新出现的格子（进出目录、列表刷新）直接显示 */
.thumb-image img.instant {
  transition: none;
}

/* 换图时垫在下面的旧图：一直不透明，新图淡入完成后撤掉 */
.thumb-image img.thumb-stale {
  opacity: 1;
  transition: none;
  pointer-events: none;
}
</style>
