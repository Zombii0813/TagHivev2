<template>
  <div class="library-facet-rail">
    <div
      ref="tabsRef"
      class="rail-tabs"
      role="tablist"
      aria-label="浏览维度"
      @keydown="handleKeydown"
    >
      <button
        v-for="item in items"
        :key="item.key"
        type="button"
        class="rail-item"
        :class="{ on: item.key === current, warn: item.key === 'unsorted' }"
        role="tab"
        :aria-selected="item.key === current"
        :tabindex="item.key === current ? 0 : -1"
        :data-key="item.key"
        :style="{ '--fc': item.color }"
        @click="emit('select', item.key)"
      >
        <el-icon v-if="item.key === 'unsorted'" :size="14"><Warning /></el-icon>
        <span>{{ item.label }}</span>
        <span v-if="item.count !== null" class="n">{{ item.count }}</span>
      </button>
    </div>
    <!-- 页签之外的动作（如「随便挑一部」），由外层放进来 -->
    <slot name="actions" />
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { Warning } from '@element-plus/icons-vue'
import type { LibrarySummary, LibraryView, Tag } from '../../types'

/** 维度条上的一项：「全部」、某个维度，或「未整理」 */
type RailKey = 'all' | 'unsorted' | number

const props = defineProps<{
  /** 媒体库的维度，按显示顺序 */
  facets: Tag[]
  /** 标签页在库里的位置 */
  view: LibraryView
  /** 整库计数；还没取到时不显示数字 */
  overview?: LibrarySummary
}>()

const emit = defineEmits<{
  select: [key: RailKey]
}>()

const tabsRef = ref<HTMLElement | null>(null)

const current = computed<RailKey>(() => {
  if (props.view.unsorted) return 'unsorted'
  return props.view.facetId ?? 'all'
})

const items = computed(() => {
  const overview = props.overview
  const list: { key: RailKey; label: string; count: number | null; color: string }[] = [
    { key: 'all', label: '全部', count: overview ? overview.total : null, color: 'var(--color-accent)' },
  ]
  for (const facet of props.facets) {
    list.push({
      key: facet.id,
      label: facet.name,
      // 数字是这个维度下有内容的取值个数，不是文件数
      count: overview ? Object.keys(overview.facets[facet.id] ?? {}).length : null,
      color: facet.color || 'var(--color-accent)',
    })
  }
  // 「未整理」只在有东西可整理、或者正停在这份清单里时出现；没有维度的库谈不上未整理
  if (props.facets.length && ((overview?.unsorted ?? 0) > 0 || props.view.unsorted)) {
    list.push({
      key: 'unsorted',
      label: '未整理',
      count: overview ? overview.unsorted : null,
      color: 'var(--color-warning)',
    })
  }
  return list
})

// 左右方向键在页签之间移动并直接切换，Home / End 跳到两端
function handleKeydown(event: KeyboardEvent) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  const list = items.value
  const index = list.findIndex(item => item.key === current.value)
  const next = event.key === 'Home' ? 0
    : event.key === 'End' ? list.length - 1
      : (index + (event.key === 'ArrowRight' ? 1 : -1) + list.length) % list.length
  const target = list[next]
  if (!target || target.key === current.value) return
  event.preventDefault()
  emit('select', target.key)
  // 焦点跟着走，方向键才能连续按
  requestAnimationFrame(() => {
    tabsRef.value?.querySelector<HTMLElement>(`[data-key="${target.key}"]`)?.focus()
  })
}
</script>

<style scoped>
.library-facet-rail {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 10px 16px;
  background: color-mix(in srgb, var(--color-bg-primary) 82%, transparent);
  backdrop-filter: var(--glass-blur);
  -webkit-backdrop-filter: var(--glass-blur);
  border-bottom: 1px solid var(--color-border);
}

.rail-tabs {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 4px;
  /* 横向可滚动的容器竖向也会裁剪，裁剪框是内边距盒。
     内边距把裁剪框撑到维度条内缘（上下 10、左 16，右 10 到动作按钮左缘），
     等量负外边距抵消占位，选中页签的阴影和焦点框才画得全 */
  padding: 10px 10px 10px 16px;
  margin: -10px -10px -10px -16px;
  /* 键盘把焦点移到视口外的页签时，落点仍在原来的内容区里，不贴边 */
  scroll-padding: 0 10px 0 16px;
  overflow-x: auto;
  overflow-y: hidden;
  scrollbar-width: none;
}

.rail-tabs::-webkit-scrollbar {
  display: none;
}

.rail-item {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
  height: 32px;
  padding: 0 14px;
  border-radius: 16px;
  font-size: 13px;
  font-weight: 500;
  color: var(--color-text-secondary);
  white-space: nowrap;
  transition:
    background-color var(--motion-fast) ease,
    color var(--motion-fast) ease,
    box-shadow var(--motion-base) var(--ease-standard);
}

.rail-item:hover {
  background: color-mix(in srgb, var(--fc) 10%, transparent);
  color: var(--color-text-primary);
}

.rail-item:focus-visible {
  outline: 2px solid var(--fc);
  outline-offset: 1px;
}

.rail-item .n {
  font-size: 12px;
  opacity: 0.6;
  font-variant-numeric: tabular-nums;
}

.rail-item.on {
  background: var(--fc);
  color: #fff;
  /* 向下 2 + 8 = 10px，正好收在维度条的下内边距里，不越过底边线 */
  box-shadow: 0 2px 8px color-mix(in srgb, var(--fc) 40%, transparent);
}

.rail-item.on .n {
  opacity: 0.85;
}

/* 「未整理」靠右，与维度页签拉开距离 */
.rail-item.warn {
  margin-left: auto;
  color: color-mix(in srgb, var(--color-warning) 70%, var(--color-text-primary));
}

.rail-item.warn.on {
  color: #1a1a2e;
}
</style>
