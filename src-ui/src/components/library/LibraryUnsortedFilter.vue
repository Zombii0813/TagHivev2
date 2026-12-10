<template>
  <!-- 未整理维度芯片条：「全部缺失」与库的每个维度各一枚，数字是缺这个维度的条目数（整库计数，不随当前条件变化）。
       点一个维度只列在这个维度下没有任何取值的条目，再点它或点「全部缺失」回到整份清单。
       库只有一个维度时按维度看与全部缺失等价，整排不显示 -->
  <div
    v-if="facets.length > 1"
    class="library-unsorted-filter"
    role="group"
    aria-label="按维度看未整理"
  >
    <button
      type="button"
      class="unsorted-chip"
      :class="{ on: view.facetId === null }"
      :style="{ '--fc': 'var(--color-warning)' }"
      :aria-pressed="view.facetId === null"
      :title="`还缺任一维度的${wording.noun}`"
      @click="pick(null)"
    >
      <span class="chip-name">全部缺失</span>
      <span v-if="totalCount !== null" class="n">{{ totalCount }}</span>
    </button>
    <button
      v-for="facet in facets"
      :key="facet.id"
      type="button"
      class="unsorted-chip"
      :class="{ on: view.facetId === facet.id, empty: countOf(facet.id) === 0 }"
      :style="{ '--fc': facet.color || 'var(--color-accent)' }"
      :aria-pressed="view.facetId === facet.id"
      :title="`还缺${facet.name}的${wording.noun}`"
      @click="pick(facet.id)"
    >
      <span class="chip-name">{{ facet.name }}</span>
      <!-- 没有缺这个维度的条目时显示 0、画虚线边，仍然可以点 -->
      <span v-if="countOf(facet.id) !== null" class="n">{{ countOf(facet.id) }}</span>
    </button>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { LibraryView, MediaLibrary } from '../../types'
import { useFileStore } from '../../stores/files'
import { useLibraryStore } from '../../stores/library'
import { libraryWording } from '../../utils/libraryDisplay'

const props = defineProps<{
  /** 所在的媒体库 */
  library: MediaLibrary
  /** 标签页在库里的位置（停在未整理清单里） */
  view: LibraryView
}>()

const fileStore = useFileStore()
const libraryStore = useLibraryStore()

const wording = computed(() => libraryWording(props.library.card_style, props.library.media_types))
/** 库的维度，按维度条上的顺序 */
const facets = computed(() => libraryStore.facetsOf(props.library))
// 整库计数由外层的 LibraryView 按库与缓存代数加载，这里只读；还没取到时不显示数字
const overview = computed(() => libraryStore.overviewOf(props.library.id))
/** 至少缺一个维度的条目数；计数还没到时为空 */
const totalCount = computed(() => overview.value?.unsorted ?? null)

/**
 * 缺某个维度的条目数。
 *
 * @param facetId 维度标签 id
 * @returns 条目数；计数还没到、或后端没给分维度的数时为空（不显示数字）
 */
function countOf(facetId: number): number | null {
  const counts = overview.value?.unsorted_facets
  if (!counts) return null
  return counts[facetId] ?? 0
}

/**
 * 切换要看的维度：点已选中的维度回到全部缺失。
 *
 * 必须带上 unsorted: true，否则给了维度会被当成离开未整理、进到这个维度的墙。
 *
 * @param facetId 维度标签 id；为空表示全部缺失
 */
function pick(facetId: number | null) {
  const next = facetId !== null && props.view.facetId === facetId ? null : facetId
  if (next === props.view.facetId) return
  void fileStore.setLibraryView({ unsorted: true, facetId: next, valueId: null, conds: [] })
}
</script>

<style scoped>
.library-unsorted-filter {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 12px 20px;
  border-bottom: 1px solid var(--color-border);
  animation: th-rise-in var(--motion-base) var(--ease-out);
}

/* 选中与否只换颜色，不改边框宽度、字重与内容，芯片的大小和位置因此始终不变（与交叉筛选条的芯片一致） */
.unsorted-chip {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  max-width: 100%;
  height: 26px;
  padding: 0 10px;
  border: 1px solid color-mix(in srgb, var(--fc) 28%, transparent);
  border-radius: 13px;
  background: color-mix(in srgb, var(--fc) 8%, transparent);
  color: color-mix(in srgb, var(--fc) 72%, var(--color-text-primary));
  font-size: 12px;
  white-space: nowrap;
  transition:
    background-color var(--motion-fast) ease,
    border-color var(--motion-fast) ease,
    color var(--motion-fast) ease,
    translate var(--motion-fast) ease;
}

.unsorted-chip:hover {
  background: color-mix(in srgb, var(--fc) 18%, transparent);
  border-color: color-mix(in srgb, var(--fc) 55%, transparent);
  translate: 0 -1px;
}

.unsorted-chip:focus-visible {
  outline: 2px solid var(--fc);
  outline-offset: 1px;
}

.chip-name {
  max-width: 16em;
  overflow: hidden;
  text-overflow: ellipsis;
}

.unsorted-chip .n {
  opacity: 0.6;
  font-variant-numeric: tabular-nums;
}

/* 没有缺这个维度的条目：虚线边、淡一些，仍然可以点 */
.unsorted-chip.empty {
  border-style: dashed;
  background: transparent;
  color: var(--color-text-tertiary);
}

.unsorted-chip.empty:not(.on):hover {
  background: color-mix(in srgb, var(--fc) 8%, transparent);
  color: color-mix(in srgb, var(--fc) 72%, var(--color-text-primary));
}

.unsorted-chip.on {
  border-style: solid;
  background: var(--fc);
  border-color: var(--fc);
  color: #fff;
}

.unsorted-chip.on:hover {
  background: color-mix(in srgb, var(--fc) 86%, #000);
  color: #fff;
}

.unsorted-chip.on .n {
  opacity: 0.8;
}
</style>
