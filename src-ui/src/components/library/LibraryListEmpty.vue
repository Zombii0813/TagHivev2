<template>
  <!-- 文件区没有东西可列时的说明；放在列表后面，跟着页头一起滚动 -->
  <div v-if="shown" class="library-list-empty">
    <p>{{ text }}</p>
    <button v-if="narrowed" type="button" class="empty-action" @click="fileStore.clearLibraryFilters()">
      清除筛选
    </button>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useFileStore } from '../../stores/files'
import { useTagStore } from '../../stores/tags'
import { libraryWording } from '../../utils/libraryDisplay'

const fileStore = useFileStore()
const tagStore = useTagStore()

const tab = computed(() => fileStore.activeTab)
const wording = computed(() => libraryWording(fileStore.currentLibrary?.card_style, fileStore.currentLibrary?.media_types))

/** 有没有附加条件、搜索词或类型筛选：有的话空是「筛不出来」，没有才是「真的没有」 */
const narrowed = computed(() =>
  tab.value.library.conds.length > 0 || !!tab.value.searchText.trim() || !!tab.value.searchType
)

// 查询还在路上、或者上一次查询失败时不下结论
const shown = computed(() =>
  !!fileStore.currentLibrary
  && !fileStore.files.length
  && !fileStore.isLoading
  && !tab.value.queryError
  && tab.value.queryKey === tab.value.appliedQuery
)

const text = computed(() => {
  const noun = wording.value.noun
  if (narrowed.value) return `没有同时满足这些条件的${noun}。`
  const view = tab.value.library
  if (view.unsorted) {
    // 按维度看未整理时说清楚是哪个维度都补齐了
    const facet = view.facetId !== null ? tagStore.tagMap.get(view.facetId) : undefined
    return facet ? `这个媒体库里的${noun}都有${facet.name}了。` : `这个媒体库里的${noun}都整理好了。`
  }
  return `这里还没有${noun}。`
})
</script>

<style scoped>
.library-list-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 14px;
  padding: 64px 20px;
  text-align: center;
  font-size: 14px;
  color: var(--color-text-secondary);
  animation: th-rise-in var(--motion-slow) var(--ease-out);
}

.library-list-empty p {
  margin: 0;
}

.empty-action {
  height: 30px;
  padding: 0 14px;
  border: 1px solid var(--color-border);
  border-radius: 15px;
  background: var(--color-bg-primary);
  font-size: 13px;
  color: var(--color-text-secondary);
  transition:
    border-color var(--motion-fast) ease,
    color var(--motion-fast) ease;
}

.empty-action:hover {
  border-color: var(--color-accent);
  color: var(--color-accent);
}
</style>
