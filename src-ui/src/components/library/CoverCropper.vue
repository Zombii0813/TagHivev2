<template>
  <!-- 封面裁剪：原图按比例放进裁剪区，上面一个固定封面比例的选框。
       拖动选框移动，拖四角缩放，滚轮缩放；选框有焦点时方向键移动（Shift 移得更多）、+/- 缩放、Enter 确认。
       选框外的部分压暗 -->
  <div ref="stageRef" class="cover-cropper">
    <div class="cropper-frame" :class="{ ready: !!rect && !!frameSize }" :style="frameStyle">
      <img
        ref="imageRef"
        :src="src"
        alt="要裁剪的图片"
        draggable="false"
        @load="handleLoad"
        @error="handleError"
      />
      <div
        v-if="rect"
        class="crop-box"
        :class="{ dragging: !!drag }"
        :style="boxStyle"
        tabindex="0"
        role="group"
        :aria-label="`裁剪选框（${ratioLabel}）：拖动移动，拖四角或滚轮缩放`"
        @pointerdown="startDrag('move', $event)"
        @wheel.prevent="handleWheel"
        @keydown="handleKeydown"
      >
        <span class="crop-grid" aria-hidden="true"></span>
        <span
          v-for="corner in CORNERS"
          :key="corner"
          class="crop-handle"
          :class="corner"
          aria-hidden="true"
          @pointerdown.stop="startDrag(corner, $event)"
        ></span>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import {
  cropImage, initialCrop, moveCrop, ratioText, resizeCrop, zoomCrop,
  type CropCorner, type CropRect,
} from '../../utils/coverCrop'

const props = defineProps<{
  /** 要裁剪的图片地址（本地 blob 地址，画到画布上不会被跨域污染） */
  src: string
  /** 封面比例：宽与高 */
  ratio: readonly [number, number]
}>()

const emit = defineEmits<{
  /** 图片载入完成（原生 load 事件，调用方据此读尺寸） */
  load: [event: Event]
  /** 图片解码失败 */
  error: []
  /** 选框有焦点时按了 Enter */
  confirm: []
}>()

const CORNERS: CropCorner[] = ['nw', 'ne', 'sw', 'se']

const stageRef = ref<HTMLElement | null>(null)
const imageRef = ref<HTMLImageElement | null>(null)
/** 原图尺寸；载入前为空 */
const natural = ref<{ width: number; height: number } | null>(null)
/** 裁剪区的可用尺寸 */
const stage = ref({ width: 0, height: 0 })
/** 当前选框（原图像素坐标） */
const rect = ref<CropRect | null>(null)

const aspect = computed(() => props.ratio[0] / props.ratio[1])
const ratioLabel = computed(() => ratioText(props.ratio))

/** 原图在裁剪区里显示的尺寸：按比例放进裁剪区（小图也放大到填满，方便框选） */
const frameSize = computed(() => {
  const image = natural.value
  const { width, height } = stage.value
  if (!image || !width || !height) return null
  const scale = Math.min(width / image.width, height / image.height)
  return { width: Math.max(1, Math.floor(image.width * scale)), height: Math.max(1, Math.floor(image.height * scale)) }
})

const frameStyle = computed(() => (frameSize.value
  ? { width: `${frameSize.value.width}px`, height: `${frameSize.value.height}px` }
  : undefined))

/** 选框换算成相对原图的百分比，窗口大小变了也不用重算 */
const boxStyle = computed(() => {
  const image = natural.value
  const box = rect.value
  if (!image || !box) return undefined
  return {
    left: `${(box.x / image.width) * 100}%`,
    top: `${(box.y / image.height) * 100}%`,
    width: `${(box.width / image.width) * 100}%`,
    height: `${(box.height / image.height) * 100}%`,
  }
})

function measure() {
  const el = stageRef.value
  if (!el) return
  stage.value = { width: el.clientWidth, height: el.clientHeight }
}

/** 图片载入：记下原图尺寸，选框回到最大、居中 */
function handleLoad(event: Event) {
  const image = event.target as HTMLImageElement
  // 没有尺寸的图（例如没写宽高的 SVG）没法框选，按解码失败处理
  if (!(image.naturalWidth > 0 && image.naturalHeight > 0)) {
    handleError()
    return
  }
  natural.value = { width: image.naturalWidth, height: image.naturalHeight }
  rect.value = initialCrop(image.naturalWidth, image.naturalHeight, aspect.value)
  measure()
  emit('load', event)
}

function handleError() {
  natural.value = null
  rect.value = null
  emit('error')
}

// 换了一张图：等新图载入后再出选框
watch(() => props.src, () => {
  natural.value = null
  rect.value = null
})

// ── 拖动 ──

interface DragState {
  mode: 'move' | CropCorner
  pointerId: number
  startX: number
  startY: number
  startRect: CropRect
  /** 屏幕上 1 像素对应原图多少像素 */
  scale: number
}

const drag = ref<DragState | null>(null)

/**
 * 开始拖动选框或它的一个角。
 *
 * @param mode move 移动；角名表示拖这个角缩放
 * @param event pointerdown 事件
 */
function startDrag(mode: DragState['mode'], event: PointerEvent) {
  const image = natural.value
  const box = rect.value
  if (!image || !box || !frameSize.value || event.button !== 0) return
  event.preventDefault()
  // 拖之前先把焦点给选框：之后可以直接用方向键微调
  ;(event.currentTarget as HTMLElement).closest<HTMLElement>('.crop-box')?.focus({ preventScroll: true })
  drag.value = {
    mode,
    pointerId: event.pointerId,
    startX: event.clientX,
    startY: event.clientY,
    startRect: { ...box },
    scale: image.width / frameSize.value.width,
  }
  window.addEventListener('pointermove', handlePointerMove)
  window.addEventListener('pointerup', stopDrag)
  window.addEventListener('pointercancel', stopDrag)
}

function handlePointerMove(event: PointerEvent) {
  const state = drag.value
  const image = natural.value
  if (!state || !image || event.pointerId !== state.pointerId) return
  const dx = (event.clientX - state.startX) * state.scale
  const dy = (event.clientY - state.startY) * state.scale
  rect.value = state.mode === 'move'
    ? moveCrop(state.startRect, dx, dy, image.width, image.height)
    : resizeCrop(state.startRect, state.mode, dx, dy, image.width, image.height, aspect.value)
}

function stopDrag(event?: PointerEvent) {
  if (event && drag.value && event.pointerId !== drag.value.pointerId) return
  drag.value = null
  window.removeEventListener('pointermove', handlePointerMove)
  window.removeEventListener('pointerup', stopDrag)
  window.removeEventListener('pointercancel', stopDrag)
}

/**
 * 以选框中心缩放。
 *
 * @param factor 宽度乘以的倍数；小于 1 是框得更小
 */
function zoom(factor: number) {
  const image = natural.value
  if (!image || !rect.value) return
  rect.value = zoomCrop(rect.value, factor, image.width, image.height, aspect.value)
}

/** 滚轮：向上滚框得更小（放大画面），向下滚框得更大 */
function handleWheel(event: WheelEvent) {
  if (drag.value || !event.deltaY) return
  zoom(event.deltaY < 0 ? 1 / 1.1 : 1.1)
}

/** 选框有焦点时的键盘操作：方向键移动、+/- 缩放、Enter 确认 */
function handleKeydown(event: KeyboardEvent) {
  const image = natural.value
  const box = rect.value
  if (!image || !box) return
  if (event.key === 'Enter') {
    event.preventDefault()
    emit('confirm')
    return
  }
  if (event.key === '+' || event.key === '=') {
    event.preventDefault()
    zoom(1 / 1.1)
    return
  }
  if (event.key === '-' || event.key === '_') {
    event.preventDefault()
    zoom(1.1)
    return
  }
  const steps: Record<string, [number, number]> = {
    ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1],
  }
  const step = steps[event.key]
  if (!step) return
  event.preventDefault()
  const distance = Math.max(image.width, image.height) * (event.shiftKey ? 0.1 : 0.01)
  rect.value = moveCrop(box, step[0] * distance, step[1] * distance, image.width, image.height)
}

/**
 * 按当前选框导出裁好的图片。
 *
 * @param type 导出格式
 * @returns 裁好的图片；图片还没载入或浏览器画不出来时为 null
 */
async function exportCrop(type: 'image/png' | 'image/jpeg'): Promise<Blob | null> {
  const image = imageRef.value
  if (!image || !rect.value || !natural.value) return null
  try {
    return await cropImage(image, rect.value, type)
  } catch (error) {
    console.error('Failed to crop cover:', error)
    return null
  }
}

/** 图片已载入、选框已就位：这之后才能导出 */
const ready = computed(() => !!natural.value && !!rect.value)

defineExpose({ exportCrop, rect, ready })

let resizeObserver: ResizeObserver | null = null

onMounted(() => {
  measure()
  if (stageRef.value && typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(measure)
    resizeObserver.observe(stageRef.value)
  }
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  resizeObserver = null
  stopDrag()
})
</script>

<style scoped>
.cover-cropper {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 100%;
  height: 100%;
  min-height: 0;
  overflow: hidden;
  user-select: none;
}

.cropper-frame {
  position: relative;
  flex-shrink: 0;
  overflow: hidden;
  /* 量好尺寸、选框就位之前不显示，免得原尺寸的图一闪 */
  visibility: hidden;
}

.cropper-frame.ready {
  visibility: visible;
}

.cropper-frame img {
  display: block;
  width: 100%;
  height: 100%;
  pointer-events: none;
}

/* 选框：外面一圈大阴影压暗选框之外的部分 */
.crop-box {
  position: absolute;
  box-sizing: border-box;
  border: 1px solid rgb(255 255 255 / 90%);
  box-shadow: 0 0 0 9999px rgb(0 0 0 / 50%);
  cursor: move;
  touch-action: none;
  outline: none;
}

.crop-box:focus-visible {
  border-color: var(--color-accent);
  box-shadow:
    0 0 0 1px var(--color-accent),
    0 0 0 9999px rgb(0 0 0 / 50%);
}

/* 三分线：拖动时显示 */
.crop-grid {
  position: absolute;
  inset: 0;
  opacity: 0;
  pointer-events: none;
  background:
    linear-gradient(to right, transparent calc(33.33% - 0.5px), rgb(255 255 255 / 45%) calc(33.33% - 0.5px), rgb(255 255 255 / 45%) calc(33.33% + 0.5px), transparent calc(33.33% + 0.5px), transparent calc(66.67% - 0.5px), rgb(255 255 255 / 45%) calc(66.67% - 0.5px), rgb(255 255 255 / 45%) calc(66.67% + 0.5px), transparent calc(66.67% + 0.5px)),
    linear-gradient(to bottom, transparent calc(33.33% - 0.5px), rgb(255 255 255 / 45%) calc(33.33% - 0.5px), rgb(255 255 255 / 45%) calc(33.33% + 0.5px), transparent calc(33.33% + 0.5px), transparent calc(66.67% - 0.5px), rgb(255 255 255 / 45%) calc(66.67% - 0.5px), rgb(255 255 255 / 45%) calc(66.67% + 0.5px), transparent calc(66.67% + 0.5px));
  transition: opacity var(--motion-fast) ease;
}

.crop-box.dragging .crop-grid {
  opacity: 1;
}

.crop-handle {
  position: absolute;
  width: 12px;
  height: 12px;
  border: 2px solid #fff;
  background: rgb(0 0 0 / 35%);
  touch-action: none;
}

.crop-handle.nw { left: -2px; top: -2px; cursor: nwse-resize; }
.crop-handle.ne { right: -2px; top: -2px; cursor: nesw-resize; }
.crop-handle.sw { left: -2px; bottom: -2px; cursor: nesw-resize; }
.crop-handle.se { right: -2px; bottom: -2px; cursor: nwse-resize; }
</style>
