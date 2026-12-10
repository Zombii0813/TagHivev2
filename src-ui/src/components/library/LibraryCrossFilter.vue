<template>
  <!-- 交叉筛选条：库的每个维度一行，点一个取值多一个「且」条件；一个芯片都列不出来时只有维度名，右侧空着。
       一行只被别的维度（与普通标签）上的已选条件收窄：只列与它们共同标记过条目的取值，已选的始终保留；
       没有别的条件时列出全部取值。芯片上的数字与先后仍按整库计数。
       不可交叉的维度那一行是单选：点另一个取值替换本行已选的条件 -->
  <div v-if="rows.length" class="library-cross-filter">
    <template v-for="row in rows" :key="row.key">
      <span
        class="refine-label"
        aria-hidden="true"
        :title="row.exclusive ? '取值不可交叉，这一行只能选一个' : undefined"
      >{{ row.label }}</span>
      <div
        class="refine-chips"
        :role="row.exclusive ? 'radiogroup' : 'group'"
        :aria-label="row.label"
        :style="{ '--fc': row.color }"
      >
        <button
          v-for="chip in row.chips"
          :key="chip.tag.id"
          type="button"
          class="refine-chip"
          :class="{ on: chip.on, empty: chip.total === 0, extra: !chip.isValue }"
          :role="row.exclusive && chip.isValue ? 'radio' : undefined"
          :aria-checked="row.exclusive && chip.isValue ? chip.on : undefined"
          :aria-pressed="row.exclusive && chip.isValue ? undefined : chip.on"
          :title="describeCrossFilterChip(chip, wording, row.exclusive)"
          @click="toggle(chip.tag.id)"
        >
          <span class="chip-name">{{ chip.tag.name }}</span>
          <!-- 数字是库里一共有多少（整库计数），不随已选条件变化 -->
          <span v-if="chip.total !== null" class="n">{{ chip.total }}</span>
          <!-- 历史深层标签与普通标签只在已选时出现，只能去掉 -->
          <el-icon v-if="!chip.isValue" :size="11"><Close /></el-icon>
        </button>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { Close } from '@element-plus/icons-vue'
import type { LibraryView, MediaLibrary } from '../../types'
import { useFileStore } from '../../stores/files'
import { useLibraryStore } from '../../stores/library'
import { isExclusiveFacet, useTagStore } from '../../stores/tags'
import {
  buildCrossFilterRows, describeCrossFilterChip, toggleCrossFilterCond,
} from '../../utils/crossFilter'
import { libraryWording } from '../../utils/libraryDisplay'

const props = defineProps<{
  /** 所在的媒体库 */
  library: MediaLibrary
  /** 标签页在库里的位置 */
  view: LibraryView
}>()

const fileStore = useFileStore()
const libraryStore = useLibraryStore()
const tagStore = useTagStore()

// 芯片悬停提示里的量词与称呼
const wording = computed(() => libraryWording(props.library.card_style, props.library.media_types))

// 整库计数与收窄结果都由外层的 LibraryView 加载，这里只读。
// 整库计数还没取到时取值按名字排、不显示数字；收窄结果还没取到时先照同库最近的一份显示，一份都没有就全列
const rows = computed(() => buildCrossFilterRows({
  facets: libraryStore.facetsOf(props.library),
  valuesOf: libraryStore.valuesOf,
  tagMap: tagStore.tagMap,
  places: libraryStore.placesOf(props.library),
  view: props.view,
  overview: libraryStore.overviewOf(props.library.id),
  matches: libraryStore.facetCountsOf(props.library.id, libraryStore.crossScopesOf(props.library, props.view)),
}))

/**
 * 加上或去掉一个条件；不可交叉的维度里点选是替换（同维度原有的条件去掉）。
 *
 * @param tagId 取值（或条件里已有的标签）id
 */
function toggle(tagId: number) {
  const places = libraryStore.placesOf(props.library)
  const conds = toggleCrossFilterCond(
    props.view.conds,
    tagId,
    id => places.get(id)?.facetId,
    facetId => isExclusiveFacet(tagStore.tagMap.get(facetId)),
  )
  void fileStore.setLibraryView({ conds })
}
</script>

<style scoped>
.library-cross-filter {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 8px 14px;
  align-items: start;
  padding: 12px 20px 14px;
  border-bottom: 1px solid var(--color-border);
}

.refine-label {
  padding-top: 4px;
  font-size: 12px;
  line-height: 18px;
  color: var(--color-text-tertiary);
  white-space: nowrap;
}

/* 没有芯片的行也保持与芯片同高，各行间距一致 */
.refine-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
  min-height: 26px;
}

/* 选中与否只换颜色，不改边框宽度、字重与内容：点选不改变芯片自身的大小，
   变的只是别的行里列出哪些取值 */
.refine-chip {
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

.refine-chip:hover {
  background: color-mix(in srgb, var(--fc) 18%, transparent);
  border-color: color-mix(in srgb, var(--fc) 55%, transparent);
  translate: 0 -1px;
}

.refine-chip:focus-visible {
  outline: 2px solid var(--fc);
  outline-offset: 1px;
}

.chip-name {
  max-width: 16em;
  overflow: hidden;
  text-overflow: ellipsis;
}

.refine-chip .n {
  opacity: 0.6;
  font-variant-numeric: tabular-nums;
}

/* 库里还没有文件的取值：虚线边、淡一些；只看整库计数，不受别的芯片选中与否影响 */
.refine-chip.empty {
  border-style: dashed;
  background: transparent;
  color: var(--color-text-tertiary);
}

/* 只管未选中的空芯片：选中后悬停仍按选中态显示白字，不被这里的颜色盖掉 */
.refine-chip.empty:not(.on):hover {
  background: color-mix(in srgb, var(--fc) 8%, transparent);
  color: color-mix(in srgb, var(--fc) 72%, var(--color-text-primary));
}

.refine-chip.on {
  border-style: solid;
  background: var(--fc);
  border-color: var(--fc);
  color: #fff;
}

.refine-chip.on:hover {
  background: color-mix(in srgb, var(--fc) 86%, #000);
  color: #fff;
}

.refine-chip.on .n {
  opacity: 0.8;
}
</style>
