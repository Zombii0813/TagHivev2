<template>
  <!-- 文件区最上面、跟着列表一起滚动的那一段：取值页头、未整理维度芯片、没有维度时的提示、交叉筛选条 -->
  <div v-if="library" class="library-list-head">
    <LibraryValueHead
      v-if="facet && value"
      :key="value.id"
      :library="library"
      :facet="facet"
      :value="value"
    />

    <!-- 未整理清单：按维度看缺了什么；库只有一个维度时芯片条自己不显示 -->
    <LibraryUnsortedFilter v-else-if="view.unsorted" :library="library" :view="view" />

    <div v-else-if="!facets.length" class="list-hint">
      <p>这个媒体库还没有维度。加上导演、演员、类型这样的维度，就能按它们来逛。</p>
      <button type="button" class="hint-action" @click="openSettings">添加维度</button>
    </div>

    <!-- 交叉筛选条：库有维度就显示，没有取值的维度也占一行；未整理清单里不显示 -->
    <LibraryCrossFilter
      v-if="!view.unsorted"
      :library="library"
      :view="view"
    />
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useFileStore } from '../../stores/files'
import { useLibraryStore } from '../../stores/library'
import { useTagStore } from '../../stores/tags'
import LibraryCrossFilter from './LibraryCrossFilter.vue'
import LibraryUnsortedFilter from './LibraryUnsortedFilter.vue'
import LibraryValueHead from './LibraryValueHead.vue'

const fileStore = useFileStore()
const libraryStore = useLibraryStore()
const tagStore = useTagStore()

const library = computed(() => fileStore.currentLibrary)
const view = computed(() => fileStore.activeTab.library)
const facets = computed(() => libraryStore.facetsOf(library.value))

/** 取值页所在的维度；不在取值页时为空 */
const facet = computed(() =>
  view.value.valueId !== null ? facets.value.find(item => item.id === view.value.facetId) : undefined
)
const value = computed(() =>
  view.value.valueId !== null ? tagStore.tagMap.get(view.value.valueId) : undefined
)

function openSettings() {
  if (library.value) libraryStore.openDialog(library.value.id)
}
</script>

<style scoped>
.library-list-head {
  /* 列表按行定宽居中，这一段要占满整行 */
  width: 100%;
}

.list-hint {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 14px;
  margin: 14px 20px 0;
  padding: 10px 14px;
  border-left: 3px solid var(--color-accent);
  border-radius: 0 8px 8px 0;
  background: var(--color-accent-light);
  font-size: 13px;
  line-height: 1.7;
  color: var(--color-text-secondary);
  animation: th-rise-in var(--motion-base) var(--ease-out);
}

.list-hint p {
  flex: 1 1 320px;
  min-width: 0;
  margin: 0;
}

.hint-action {
  flex-shrink: 0;
  height: 28px;
  padding: 0 12px;
  border: 1px solid color-mix(in srgb, var(--color-accent) 45%, transparent);
  border-radius: 14px;
  background: var(--color-bg-primary);
  font-size: 13px;
  color: var(--color-accent);
  transition:
    background-color var(--motion-fast) ease,
    border-color var(--motion-fast) ease;
}

.hint-action:hover {
  border-color: var(--color-accent);
  background: var(--color-accent-light);
}
</style>
