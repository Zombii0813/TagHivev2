<template>
  <!-- 侧栏里的媒体库列表：媒体库不属于任何工作区，切换工作区时不变；
       点一下就在当前标签页里切到这个库（媒体库视角），点侧栏的工作区回去。
       标签页已固定时不改写它，切到或新建对应的标签页。
       侧栏折叠或窗口很窄时收成一组图标：最前面是工作区图标（停在媒体库里时点它回去），后面是各个库 -->
  <div class="library-panel" :class="{ collapsed: collapsed || railShown, 'is-empty': railEmpty }">
    <Transition name="th-fade" mode="out-in" @after-leave="railShown = !!collapsed">
      <div v-if="collapsed" key="rail" class="library-rail">
        <!-- 工作区图标常驻、且在库图标的滚动区之外：进出媒体库时任何图标都不移位，库再多也够得着。
             trigger-keys 置空：el-tooltip 默认会拦下回车和空格去开关提示，按钮就没法用键盘触发了 -->
        <el-tooltip :content="homeLabel" placement="right" :show-after="200" :trigger-keys="[]">
          <button
            type="button"
            class="library-rail-item library-rail-home"
            :class="{ active: !inLibrary }"
            :aria-label="homeLabel"
            :aria-current="!inLibrary ? 'page' : undefined"
            @click="backToWorkspace"
          >
            <el-icon class="library-icon">
              <Grid v-if="home.isGlobalView" />
              <Folder v-else />
            </el-icon>
          </button>
        </el-tooltip>

        <div v-if="libraries.length" class="library-rail-list" role="group" aria-label="媒体库">
          <el-tooltip
            v-for="library in libraries"
            :key="library.id"
            :content="`媒体库 · ${library.name}`"
            placement="right"
            :show-after="200"
            :trigger-keys="[]"
          >
            <button
              type="button"
              class="library-rail-item"
              :class="{ active: activeId === library.id }"
              :aria-label="`媒体库 · ${library.name}`"
              :aria-current="activeId === library.id ? 'page' : undefined"
              @click="fileStore.openLibrary(library.id)"
            >
              <span v-if="library.icon" class="library-emoji">{{ library.icon }}</span>
              <el-icon v-else class="library-icon">
                <Film v-if="library.card_style === 'poster'" />
                <VideoCamera v-else-if="library.card_style === 'frame'" />
                <Picture v-else />
              </el-icon>
            </button>
          </el-tooltip>
        </div>
      </div>

      <div v-else key="list" class="library-list">
        <div class="library-panel-title">媒体库</div>

        <div
          v-for="library in libraries"
          :key="library.id"
          class="library-row"
          :class="{ active: activeId === library.id }"
        >
          <button
            type="button"
            class="library-item"
            :title="rootsHint(library)"
            :aria-current="activeId === library.id ? 'page' : undefined"
            @click="fileStore.openLibrary(library.id)"
          >
            <span v-if="library.icon" class="library-emoji">{{ library.icon }}</span>
            <el-icon v-else class="library-icon">
              <Film v-if="library.card_style === 'poster'" />
              <VideoCamera v-else-if="library.card_style === 'frame'" />
              <Picture v-else />
            </el-icon>
            <span class="library-name">{{ library.name }}</span>
            <span v-if="countOf(library.id) !== null" class="library-count">{{ countOf(library.id) }}</span>
          </button>
          <button
            type="button"
            class="library-edit"
            title="媒体库设置"
            :aria-label="`${library.name}的设置`"
            @click="libraryStore.openDialog(library.id)"
          >
            <el-icon :size="13"><Setting /></el-icon>
          </button>
        </div>

        <button type="button" class="library-add" @click="libraryStore.openDialog()">
          <el-icon><Plus /></el-icon>
          <span>新建媒体库</span>
        </button>
      </div>
    </Transition>
  </div>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { Film, Folder, Grid, Picture, Plus, Setting, VideoCamera } from '@element-plus/icons-vue'
import { useAppStore } from '../../stores/app'
import { useFileStore } from '../../stores/files'
import { useLibraryStore } from '../../stores/library'
import type { MediaLibrary } from '../../types'
import { describeRoot } from '../../utils/libraryDisplay'

const appStore = useAppStore()
const fileStore = useFileStore()
const libraryStore = useLibraryStore()

// 图标形态：侧栏折叠或窗口很窄时，清单收成一组图标
const props = defineProps<{ collapsed?: boolean }>()

const libraries = computed(() => libraryStore.allLibraries)

/** 悬停提示：库名加上它的范围目录（可能分属几个工作区） */
function rootsHint(library: MediaLibrary): string {
  const roots = library.roots.map(root => describeRoot(root, appStore.workspaces))
  return [library.name, ...roots.map(root => `· ${root}`)].join('\n')
}

/** 当前标签页正停在哪个库里；不在媒体库模式时为空 */
const activeId = computed(() =>
  fileStore.browseMode === 'library' ? fileStore.activeTab.library.libraryId : null
)

/** 当前标签页是否停在媒体库视角 */
const inLibrary = computed(() => fileStore.browseMode === 'library')

// 图标形态还在不在 DOM 里：展开侧栏时 out-in 过渡要等图标淡出完才换成清单，
// 这段时间根节点仍按图标形态限高、空的时候仍不占位，免得面板先撑高或闪出一个图标
const railShown = ref(!!props.collapsed)
watch(() => props.collapsed, collapsed => { if (collapsed) railShown.value = true })

// 图标形态下没有库、也不在媒体库视角：整块不占位。
// 没有库但停在媒体库视角时（库被删光了）仍要留着工作区图标，保证能回去
const railEmpty = computed(() =>
  (!!props.collapsed || railShown.value) && !libraries.value.length && !inLibrary.value
)

/**
 * 当前标签页的工作区视角落在哪。
 *
 * openLibrary 不改标签页记着的工作区和全局视图，停在媒体库里时这就是进来之前的地方；
 * 记着的工作区已经不在清单里时，退到当前活动的工作区。
 */
const home = computed<{ workspace: string; isGlobalView: boolean }>(() => {
  const tab = fileStore.activeTab
  if (tab.isGlobalView && appStore.workspaces.length > 0) return { workspace: '', isGlobalView: true }
  const workspace = tab.workspace && appStore.workspaces.includes(tab.workspace)
    ? tab.workspace
    : appStore.activeWorkspace || appStore.workspaces[0] || ''
  return { workspace, isGlobalView: false }
})

/** 工作区图标的悬停提示与读屏名称：工作区视角下说「现在在哪」，媒体库视角下说「点了回哪」 */
const homeLabel = computed(() => {
  const { workspace, isGlobalView } = home.value
  const name = isGlobalView
    ? '全局视图'
    : workspace ? `工作区 · ${describeRoot(workspace, appStore.workspaces)}` : '工作区'
  return inLibrary.value ? `回到${name}` : name
})

/**
 * 点图标形态最前面的工作区图标：停在媒体库里时回到进来之前的工作区或全局视图。
 *
 * 工作区视角下这个图标只表示「现在在这」，点了没有动作。
 * 标签页已固定时不改写它，切到或新建对应的标签页（leaveLibrary 里处理）。
 */
function backToWorkspace() {
  if (!inLibrary.value) return
  const { workspace, isGlobalView } = home.value
  if (!isGlobalView && !workspace) return
  return fileStore.leaveLibrary(workspace, isGlobalView)
}

// 数量只用已经取到过的整库计数：不为了侧栏上的一个数字，给每个库都发一次统计请求
function countOf(libraryId: number): number | null {
  return libraryStore.overviewOf(libraryId)?.total ?? null
}

// 媒体库清单只有一份，取一次就够；启动时本机服务可能还没就绪，失败了隔一会儿再试几次
let retryTimer: ReturnType<typeof setTimeout> | undefined
function load(attempt = 0) {
  libraryStore.loadLibraries().catch(error => {
    console.error('Failed to load media libraries:', error)
    if (attempt < 3) retryTimer = setTimeout(() => load(attempt + 1), 2000 * (attempt + 1))
  })
}
// 工作区清单恢复（或第一次添加工作区）之后再取：在那之前面板不显示
watch(() => appStore.workspaces.length > 0, has => { if (has && !libraryStore.isLoaded()) load() }, { immediate: true })
onUnmounted(() => clearTimeout(retryTimer))
</script>

<style scoped>
.library-panel {
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  padding: 6px 8px;
  border-bottom: 1px solid var(--glass-border);
}

/* 清单形态（侧栏展开时） */
.library-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

/* 图标形态（侧栏折叠或窗口很窄时）：内边距与下方的折叠标签列一致；限高，免得把标签图标全挤出去。
   overflow 另一个用处是折叠过渡期间旧清单还没淡出完时不溢出到标签列上 */
.library-panel.collapsed {
  max-height: 40vh;
  min-height: 0;
  padding: 8px 4px;
  overflow: hidden;
}

/* 图标形态下没有库、也不在媒体库视角：不占位，分隔线也不留 */
.library-panel.is-empty {
  display: none;
}

.library-rail {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  min-height: 0;
}

/* 只有库图标这一段滚动，工作区图标留在外面 */
.library-rail-list {
  align-self: stretch;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  min-height: 0;
  overflow-x: hidden;
  overflow-y: auto;
}

.library-rail-item {
  width: 36px;
  height: 36px;
  flex-shrink: 0;
  display: grid;
  place-items: center;
  border-radius: 8px;
  color: var(--color-text-secondary);
  transition:
    background-color var(--motion-fast) ease,
    color var(--motion-fast) ease;
}

.library-rail-item:hover {
  background: var(--color-bg-secondary);
  color: var(--color-text-primary);
}

.library-rail-item:focus-visible {
  outline: 2px solid var(--color-accent);
  outline-offset: -2px;
}

.library-rail-item.active,
.library-rail-item.active:hover {
  background: linear-gradient(135deg, var(--color-accent) 0%, var(--color-accent-hover) 100%);
  color: #fff;
}

/* 当前项的底就是主色：焦点环换成白色并再往里收，外圈留一圈主色，亮色暗色主题下都看得清 */
.library-rail-item.active:focus-visible {
  outline-color: #fff;
  outline-offset: -4px;
}

/* 工作区视角下工作区图标只表示「现在在这」，点了没有动作 */
.library-rail-home.active {
  cursor: default;
}

/* 与折叠标签列的 emoji 同大 */
.library-rail-item .library-icon,
.library-rail-item .library-emoji {
  font-size: 18px;
  line-height: 1;
}

.library-panel-title {
  padding: 4px 8px 2px;
  font-size: 12px;
  color: var(--color-text-tertiary);
  user-select: none;
}

.library-row {
  position: relative;
  display: flex;
  min-width: 0;
}

.library-item {
  flex: 1;
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  padding: 5px 8px;
  border-radius: var(--radius-md);
  font-size: 13px;
  text-align: left;
  color: var(--color-text-secondary);
  transition:
    background-color var(--motion-fast) ease,
    color var(--motion-fast) ease;
}

.library-item:hover {
  background: var(--color-bg-secondary);
  color: var(--color-text-primary);
}

.library-item:focus-visible {
  outline: 2px solid var(--color-accent);
  outline-offset: -2px;
}

.library-row.active .library-item {
  background: linear-gradient(135deg, var(--color-accent) 0%, var(--color-accent-hover) 100%);
  color: #fff;
}

.library-icon,
.library-emoji {
  flex-shrink: 0;
  font-size: 14px;
}

.library-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.library-count {
  flex-shrink: 0;
  font-size: 12px;
  opacity: 0.7;
  font-variant-numeric: tabular-nums;
  transition: opacity var(--motion-fast) ease;
}

/* 设置入口叠在数量的位置上：平时看数量，指到这一行时换成设置按钮 */
.library-edit {
  position: absolute;
  top: 50%;
  right: 4px;
  width: 24px;
  height: 24px;
  display: grid;
  place-items: center;
  border-radius: 6px;
  translate: 0 -50%;
  background: var(--color-bg-secondary);
  color: var(--color-text-secondary);
  opacity: 0;
  transition:
    opacity var(--motion-fast) ease,
    color var(--motion-fast) ease;
}

.library-row:hover .library-edit,
.library-edit:focus-visible {
  opacity: 1;
}

.library-row:hover .library-count {
  opacity: 0;
}

.library-edit:hover {
  color: var(--color-accent);
}

.library-row.active .library-edit,
.library-row.active .library-edit:hover {
  background: var(--color-accent-hover);
  color: #fff;
}

.library-add {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-top: 2px;
  padding: 5px 8px;
  border: 1px dashed var(--color-border);
  border-radius: var(--radius-md);
  font-size: 13px;
  color: var(--color-text-secondary);
  transition:
    border-color var(--motion-fast) ease,
    color var(--motion-fast) ease,
    background-color var(--motion-fast) ease;
}

.library-add:hover {
  border-color: var(--color-accent);
  color: var(--color-accent);
  background: rgba(99, 102, 241, 0.05);
}

/* 窗口很窄时侧栏是顶部的一条横条（与 MainLayout 的 768px 断点一致）：图标横排，库图标那一段横向滚动 */
@media (max-width: 768px) {
  .library-panel.collapsed {
    max-width: 50%;
    max-height: none;
    padding: 4px 8px;
    justify-content: center;
    border-bottom: none;
    border-right: 1px solid var(--glass-border);
  }

  .library-rail {
    flex-direction: row;
    min-width: 0;
  }

  .library-rail-list {
    align-self: auto;
    flex-direction: row;
    min-width: 0;
    overflow-x: auto;
    overflow-y: hidden;
  }
}
</style>
