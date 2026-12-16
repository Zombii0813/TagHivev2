<template>
  <Teleport to="body">
    <Transition name="tag-flight" @before-leave="setLandingPoint">
      <div
        v-if="dragTagMeta"
        class="tag-drop-badge"
        :class="{ 'near-top': tagPointer.y < 32 }"
        :style="{
          '--tag-color': dragTagMeta.color || 'var(--color-accent)',
          '--x': tagPointer.x + 'px',
          '--y': tagPointer.y + 'px',
        }"
        aria-hidden="true"
      >
        <span class="tag-mark">
          <template v-if="dragTagMeta.icon">{{ dragTagMeta.icon }}</template>
          <svg v-else viewBox="0 0 16 16" width="14" height="14" fill="none">
            <path d="M2 3.5A1.5 1.5 0 0 1 3.5 2H8l6 6a1 1 0 0 1 0 1.4L9.4 14A1 1 0 0 1 8 14L2 8Z" fill="currentColor"/>
            <circle cx="5.4" cy="5.4" r="1.3" fill="var(--color-bg-primary)"/>
          </svg>
        </span>
        <span class="tag-name">{{ dragTagMeta.name }}</span>
        <span v-if="count > 1" class="tag-count">× {{ count }}</span>
      </div>
    </Transition>
  </Teleport>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useFileStore } from '../stores/files'
import { activeDropFileId, dragTagMeta, tagPointer } from '../utils/drag'

const files = useFileStore()
const count = computed(() => {
  const id = activeDropFileId.value
  return id !== null && files.selectedIds.has(id) ? files.selectedIds.size : 1
})

// 离场节点沿用上一次渲染的位置，终点取松手坐标，快速划过卡片时也能准确收拢。
function setLandingPoint(el: Element) {
  const { x, y, dropped } = tagPointer.value
  if (!dropped) return
  const badge = el as HTMLElement
  badge.style.setProperty('--drop-x', x + 'px')
  badge.style.setProperty('--drop-y', y + 'px')
  badge.classList.add('landing')
}
</script>

<style scoped>
.tag-drop-badge {
  /* 坐标只控制 translate，起落动效单独用 transform，快速移动时不插值。 */
  --left: clamp(0px, var(--x), 100vw - 100%);
  --top: calc(var(--y) - 100%);
  position: fixed;
  left: 0;
  top: 0;
  translate: var(--left) var(--top);
  transform-origin: left bottom;
  z-index: 99999;
  pointer-events: none;
  display: flex;
  align-items: center;
  gap: 6px;
  width: max-content;
  max-width: min(216px, 100vw - 12px);
  height: 32px;
  box-sizing: border-box;
  padding: 4px 10px 4px 5px;
  border-radius: 11px 11px 11px 0;
  border: 1px solid color-mix(in srgb, var(--tag-color) 42%, var(--color-bg-primary));
  background: color-mix(in srgb, var(--tag-color) 7%, var(--color-bg-primary));
  color: var(--color-text-primary);
  box-shadow: 0 2px 4px #0001, 0 6px 18px #0f172a24;
  font-size: 13px;
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
}

.tag-drop-badge.near-top {
  --top: calc(var(--y) + 20px);
  border-radius: 11px;
}

.tag-mark {
  display: grid;
  place-items: center;
  flex: none;
  width: 22px;
  height: 22px;
  border-radius: 7px;
  color: color-mix(in srgb, var(--tag-color) 80%, var(--color-text-primary));
  background: color-mix(in srgb, var(--tag-color) 16%, var(--color-bg-primary));
}

.tag-name {
  overflow: hidden;
  text-overflow: ellipsis;
  line-height: 20px;
}

.tag-count {
  padding: 4px 6px;
  border-radius: 6px;
  background: color-mix(in srgb, var(--tag-color) 16%, var(--color-bg-primary));
  font-size: 11px;
  font-variant-numeric: tabular-nums;
}

.tag-flight-enter-active {
  transition: transform var(--motion-base) var(--ease-spring), opacity var(--motion-fast) var(--ease-out);
}
.tag-flight-enter-from {
  transform: scale(.78);
  opacity: 0;
}
.tag-flight-leave-active {
  transition: transform var(--motion-fast) var(--ease-standard), opacity var(--motion-fast) var(--ease-in);
}
.tag-flight-leave-to {
  transform: scale(.92);
  opacity: 0;
}
.landing.tag-flight-leave-to {
  transform: translate(calc(var(--drop-x) - var(--left)), calc(var(--drop-y) - var(--top) - 100%)) scale(.22);
}
</style>
