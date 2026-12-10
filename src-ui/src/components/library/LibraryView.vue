<template>
  <!-- 媒体库视角的主区：维度条在上，下面是取值墙，或者文件区（由外层通过默认插槽放进来） -->
  <div class="library-view">
    <!-- 库清单或标签树还在路上；或者位置还没收回到一个确实存在的库上 -->
    <div v-if="!ready || (!library && libraries.length > 0)" class="library-blank">
      <p v-if="failed">媒体库没有加载出来。</p>
      <template v-else>
        <el-icon class="blank-loading"><Loading /></el-icon>
        <span>正在加载媒体库…</span>
      </template>
    </div>

    <div v-else-if="!library" class="library-blank">
      <EmptyState
        icon="box"
        title="还没有媒体库"
        description="媒体库把选定目录（可以来自不同的工作区）里的视频按导演、演员、类型这些维度摆成海报墙。它只是一种浏览方式，不移动也不复制文件。"
        action-text="新建媒体库"
        @action="libraryStore.openDialog()"
      />
    </div>

    <!-- 范围目录都被删掉了：维度条、取值墙和文件区都没有内容可列，整块换成重选范围的引导 -->
    <div v-else-if="noScope" class="library-blank">
      <EmptyState
        icon="folder"
        title="这个媒体库没有范围目录了"
        description="它原来的范围目录已经在应用里被删除。媒体库的名称、维度和其他设置都还在，重新选一个范围就能接着用。"
        action-text="选择范围"
        @action="libraryStore.openDialog(library.id)"
      />
    </div>

    <template v-else>
      <LibraryFacetRail
        :facets="facets"
        :view="view"
        :overview="overview"
        @select="handleRailSelect"
      >
        <template #actions><slot name="rail-actions" /></template>
      </LibraryFacetRail>

      <!-- 随「标签页 + 库 + 维度」重建：查找词清空，滚动位置各记各的 -->
      <LibraryValueWall
        v-if="wallFacet"
        :key="`${tab.id}:${library.id}:${wallFacet.id}`"
        :library="library"
        :facet="wallFacet"
        :wall="wall"
      />
      <div v-else class="library-files">
        <slot />
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, watch } from 'vue'
import { Loading } from '@element-plus/icons-vue'
import { useFileStore } from '../../stores/files'
import { useLibraryStore } from '../../stores/library'
import { useTagStore } from '../../stores/tags'
import { isLibraryWall } from '../../stores/browserTabs'
import EmptyState from '../EmptyState.vue'
import LibraryFacetRail from './LibraryFacetRail.vue'
import LibraryValueWall from './LibraryValueWall.vue'

const fileStore = useFileStore()
const libraryStore = useLibraryStore()
const tagStore = useTagStore()

const tab = computed(() => fileStore.activeTab)
const view = computed(() => tab.value.library)
const library = computed(() => fileStore.currentLibrary)
const libraries = computed(() => libraryStore.allLibraries)
/** 库的范围目录都不在了（在应用里被删除）：库和它的设置都还在，只是范围里没有任何文件 */
const noScope = computed(() => !!library.value && library.value.roots.length === 0)

// 与 store 里组查询的前提一致：库清单与标签树都到位了才谈得上「在哪个库的哪个位置」。
// 媒体库视角用全部工作区的标签树（tagStore.loadedRoot 为空串）
const ready = computed(() => libraryStore.isLoaded() && tagStore.loadedRoot === '')
const failed = computed(() => !tab.value.isLoading && !!tab.value.queryError)

const facets = computed(() => libraryStore.facetsOf(library.value))
const overview = computed(() => libraryStore.overviewOf(library.value?.id))

/** 停在取值墙上时所在的维度；其余位置为空 */
const wallFacet = computed(() =>
  isLibraryWall(view.value) ? facets.value.find(facet => facet.id === view.value.facetId) : undefined
)
const wall = computed(() =>
  library.value && wallFacet.value ? libraryStore.wallOf(library.value.id, wallFacet.value.id) : undefined
)

function handleRailSelect(key: 'all' | 'unsorted' | number) {
  if (key === 'all') {
    void fileStore.setLibraryView({ facetId: null, valueId: null, conds: [], unsorted: false })
  } else if (key === 'unsorted') {
    void fileStore.setLibraryView({ facetId: null, valueId: null, conds: [], unsorted: true })
  } else {
    void fileStore.setLibraryView({ facetId: key, valueId: null, conds: [], unsorted: false })
  }
}

// ── 墙与计数 ──
// 都按缓存代数取：标签或文件有变化时代数加一，这里跟着重新请求；
// 旧数据在新数据到之前照常显示。请求失败只记日志，界面保持原样。
const logFailure = (what: string) => (error: unknown) => console.error(`Failed to load ${what}:`, error)

// 整库计数：维度条上的数字、取值页头的总数
watch(
  () => [library.value?.id, libraryStore.revision] as const,
  ([libraryId]) => {
    if (libraryId != null) libraryStore.loadOverview(libraryId).catch(logFailure('library overview'))
  },
  { immediate: true }
)

// 取值墙
watch(
  () => [library.value?.id, wallFacet.value?.id, libraryStore.revision] as const,
  ([libraryId, facetId]) => {
    if (libraryId != null && facetId != null) {
      libraryStore.loadWall(libraryId, facetId).catch(logFailure('facet wall'))
    }
  },
  { immediate: true }
)

// 交叉筛选条的收窄：条件（取值页取值、附加条件）或缓存代数变了就重取；没有条件时不请求。
// 只取当前标签页的；结果由 LibraryCrossFilter 从 store 里读
const crossScopes = computed(() =>
  library.value && ready.value && !noScope.value ? libraryStore.crossScopesOf(library.value, view.value) : []
)
watch(
  () => [library.value?.id, JSON.stringify(crossScopes.value), libraryStore.revision] as const,
  ([libraryId]) => {
    if (libraryId != null && crossScopes.value.length) {
      libraryStore.loadFacetCounts(libraryId, crossScopes.value).catch(logFailure('cross filter counts'))
    }
  },
  { immediate: true }
)
</script>

<style scoped>
.library-view {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  min-height: 0;
}

.library-files {
  flex: 1;
  min-height: 0;
  position: relative;
}

.library-blank {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  overflow-y: auto;
  font-size: 14px;
  color: var(--color-text-secondary);
}

.library-blank p {
  margin: 0;
}

.blank-loading {
  font-size: 22px;
  color: var(--color-text-tertiary);
  animation: spin 1s linear infinite;
}
</style>
