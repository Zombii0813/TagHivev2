<template>
  <!-- 取值封面浮窗：贴在光标所在的取值旁边，只用来认人认分类，不接收任何操作。
       人物是方形头像，分类是 3:4 封面；没有设置封面或图片载入失败时是一张灰色封面 -->
  <Teleport to="body">
    <Transition name="th-fade">
      <div
        v-if="tag && anchor"
        ref="popupRef"
        class="value-cover-popup"
        :class="{ square: facet?.facet_kind === 'person' }"
        :style="{ left: `${position.left}px`, top: `${position.top}px` }"
        aria-hidden="true"
      >
        <CoverMosaic :files="[]" :cover-path="tag.cover_path" />
      </div>
    </Transition>
  </Teleport>
</template>

<script setup lang="ts">
import { onUnmounted, reactive, ref, watch } from 'vue'
import type { Tag } from '../../types'
import CoverMosaic from './CoverMosaic.vue'

const props = defineProps<{
  /** 要看封面的取值；为空时不显示 */
  tag: Tag | null
  /** 取值所在的维度，决定按头像还是按封面的比例显示 */
  facet: Tag | null
  /** 贴着哪个元素 */
  anchor: HTMLElement | null
  /** side：在左右两侧（候选列表）；top：在上下（详情栏里的取值） */
  placement: 'side' | 'top'
}>()

/** 与锚点、与窗口边缘的距离（像素） */
const GAP = 10

const popupRef = ref<HTMLElement>()
const position = reactive({ left: 0, top: 0 })

/** 优先放右侧（或上方），放不下就换到对面；另一个方向与锚点居中对齐，不出窗口 */
function place() {
  const popup = popupRef.value
  if (!popup || !props.anchor) return
  const rect = props.anchor.getBoundingClientRect()
  const width = popup.offsetWidth
  const height = popup.offsetHeight
  let left = rect.left + rect.width / 2 - width / 2
  let top = rect.top + rect.height / 2 - height / 2
  if (props.placement === 'side') {
    left = rect.right + GAP + width <= window.innerWidth - GAP ? rect.right + GAP : rect.left - GAP - width
  } else {
    top = rect.top - GAP - height >= GAP ? rect.top - GAP - height : rect.bottom + GAP
  }
  position.left = Math.max(GAP, Math.min(left, window.innerWidth - GAP - width))
  position.top = Math.max(GAP, Math.min(top, window.innerHeight - GAP - height))
}

function stopFollowing() {
  window.removeEventListener('scroll', place, true)
}

watch(() => [props.tag, props.anchor] as const, ([tag, anchor]) => {
  stopFollowing()
  if (!tag || !anchor) return
  place()
  // 用方向键移动光标会让候选列表滚动，浮窗跟着走
  window.addEventListener('scroll', place, true)
}, { flush: 'post' })

onUnmounted(stopFollowing)
</script>

<style scoped>
.value-cover-popup {
  position: fixed;
  /* 盖过 Element Plus 的弹层（候选列表就在弹层里） */
  z-index: 9999;
  width: 132px;
  padding: 4px;
  border: 1px solid var(--color-border);
  border-radius: 10px;
  background: var(--color-bg-primary);
  box-shadow: var(--shadow-lg);
  pointer-events: none;
}

.value-cover-popup .cover-mosaic {
  width: 100%;
}

.value-cover-popup.square .cover-mosaic {
  aspect-ratio: 1;
}
</style>
