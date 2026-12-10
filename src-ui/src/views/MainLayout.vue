<template>
  <div class="app-shell" :class="{ 'is-resizing': resizing }" :style="{ '--sidebar-width': appStore.sidebarWidth + 'px', '--detail-panel-width': appStore.detailWidth + 'px', '--toolbar-height': toolbarHeight + 'px' }">
    <AppMenuBar @command="handleMenuCommand" />
    <div class="main-layout" @dragover="handleLayoutDragOver">
    <!-- 侧边栏 -->
    <aside class="sidebar" :class="{ collapsed: appStore.sidebarCollapsed }">
      <div class="sidebar-header" :class="{ collapsed: appStore.sidebarCollapsed }">
        <h1 class="logo">
          <el-icon class="logo-icon"><CollectionTag /></el-icon>
          <span class="logo-text">TagHive</span>
        </h1>
      </div>

      <!-- 工作区管理面板 -->
      <Transition name="th-fade">
      <div class="workspace-panel" v-show="!appStore.sidebarCollapsed">
        <!-- 全局视图按钮 -->
        <div
          class="workspace-item workspace-global"
          :class="{ active: appStore.isGlobalView && !inLibrary }"
          @click="handleSetGlobalView()"
          :title="'全局视图（跨所有工作区）'"
          v-if="appStore.workspaces.length > 1"
        >
          <el-icon class="workspace-icon"><Grid /></el-icon>
          <span class="workspace-name">全局视图</span>
        </div>

        <!-- 工作区列表：增删时条目展开/收起，其余条目随高度变化自然让位 -->
        <TransitionGroup name="ws-item" tag="div" class="workspace-list">
        <div
          v-for="ws in appStore.workspaces"
          :key="ws"
          class="workspace-item"
          :class="{ active: !inLibrary && !appStore.isGlobalView && appStore.activeWorkspace === ws, 'drop-active': dropActiveWs === ws }"
          @click="handleSwitchWorkspace(ws)"
          :title="ws"
          @dragover="onWorkspaceDragOver(ws, $event)"
          @dragleave="onWorkspaceDragLeave(ws)"
          @drop="onWorkspaceDrop(ws, $event)"
        >
          <el-icon class="workspace-icon"><Folder /></el-icon>
          <span class="workspace-name">{{ getWorkspaceName(ws) }}</span>
          <!-- 与该工作区标签页同色的圆点，便于在标签栏中对应 -->
          <span class="workspace-dot" :style="{ background: workspaceDot(ws) }" />
          <el-button
            class="workspace-remove-btn"
            :icon="Close"
            circle
            size="small"
            @click.stop="handleRemoveWorkspace(ws)"
            :title="'移除工作区'"
          />
        </div>
        </TransitionGroup>

        <!-- 添加工作区按钮 -->
        <div class="workspace-add" @click="handleAddWorkspace" :title="'添加工作区'">
          <el-icon><Plus /></el-icon>
          <span>添加工作区</span>
        </div>
      </div>
      </Transition>

      <!-- 媒体库列表：媒体库不属于任何工作区，切换工作区时不变；点一个库就切到媒体库视角。
           侧栏折叠或窗口很窄时收成一组图标，仍是进出媒体库的入口 -->
      <Transition name="th-fade">
        <LibrarySidebarPanel v-show="appStore.workspaces.length > 0" :collapsed="appStore.sidebarCollapsed || isMobile" />
      </Transition>

      <!-- 标签区：展开时是标签面板，折叠时是叠在同一块地方的标签图标列；媒体库图标在它上面，不被盖住 -->
      <div class="sidebar-body">
      <div class="sidebar-content">
        <TagPanel />
      </div>

      <!-- 折叠状态下的标签图标列表 -->
      <div class="sidebar-collapsed-tags">
        <el-tooltip
          v-for="node in collapsedTagFlatList"
          :key="node.tag.id"
          :content="collapsedTagTitle(node)"
          placement="right"
          :show-after="200"
        >
          <div
            class="collapsed-tag-item"
            :class="{ selected: isCollapsedTagLit(node.tag.id), 'is-child': node.depth > 0, 'has-lit-inside': collapsedHiddenLit(node) > 0 }"
            :style="{
              borderColor: node.tag.color,
              backgroundColor: node.tag.color + '25',
              '--tag-color': node.tag.color,
            }"
            @click="handleCollapsedTagClick(node.tag.id)"
          >
            <!-- 维度与标签树（UI-02-06）一样用统一的维度图标，不看标签自己设的图标 -->
            <FacetIcon v-if="isFacetTag(node.tag)" :color="node.tag.color" :size="18" />
            <span v-else-if="node.tag.icon" class="collapsed-tag-emoji">{{ node.tag.icon }}</span>
            <span v-else class="collapsed-tag-dot" :style="{ backgroundColor: node.tag.color }"></span>
          </div>
        </el-tooltip>
      </div>
      </div>
    </aside>

    <div v-if="!appStore.sidebarCollapsed" class="panel-resizer" role="separator" tabindex="0" aria-label="调整侧栏宽度" aria-orientation="vertical" :aria-valuenow="appStore.sidebarWidth" :aria-valuemin="200" :aria-valuemax="360" @pointerdown="startResize('sidebar', $event)" @keydown="resizeKey('sidebar', $event)" @dblclick="appStore.sidebarWidth = 240" />
    <!-- 主内容区 -->
    <main class="main-content">
      <!-- 顶部工具栏 -->
      <header ref="toolbarRef" class="toolbar" :class="{ compact: !toolbarWide }">
        <div class="toolbar-left">
          <el-button
            v-if="!isMobile"
            :icon="appStore.sidebarCollapsed ? Expand : Fold"
            circle
            aria-label="展开或收起侧栏"
            @click="appStore.toggleSidebar()"
          />
          <SearchBar />
        </div>

        <div class="toolbar-right">
          <!-- 重新扫描按钮 -->
          <el-button
            :icon="Refresh"
            circle
            @click="handleRescan"
            :loading="fileStore.isScanning"
            :disabled="appStore.workspaces.length === 0"
            :title="inLibrary ? '重新扫描媒体库所在的工作区' : appStore.isGlobalView ? '重新扫描所有工作区' : '重新扫描工作区'"
          />

          <!-- 排序下拉菜单 -->
          <el-dropdown @command="handleSortCommand" trigger="click">
            <el-button :title="'排序'">
              <el-icon>
                <component :is="getSortIcon()" />
              </el-icon>
              <span v-if="toolbarWide" class="sort-label">{{ getSortLabel() }}</span>
              <el-icon class="el-icon--right"><arrow-down /></el-icon>
            </el-button>
            <template #dropdown>
              <el-dropdown-menu>
                <!-- 媒体库里「名称」按片名排（没有片名的按文件名），另有按年份 -->
                <el-dropdown-item command="name_asc">
                  <el-icon><Sort /></el-icon> {{ nameSortWord }}升序
                </el-dropdown-item>
                <el-dropdown-item command="name_desc">
                  <el-icon><SortDown /></el-icon> {{ nameSortWord }}降序
                </el-dropdown-item>
                <template v-if="fileStore.browseMode === 'library'">
                  <el-dropdown-item divided command="year_desc">
                    <el-icon><SortDown /></el-icon> 年份降序（最新）
                  </el-dropdown-item>
                  <el-dropdown-item command="year_asc">
                    <el-icon><Sort /></el-icon> 年份升序（最早）
                  </el-dropdown-item>
                </template>
                <el-dropdown-item divided command="modified_at_desc">
                  <el-icon><SortDown /></el-icon> 日期降序（最新）
                </el-dropdown-item>
                <el-dropdown-item command="modified_at_asc">
                  <el-icon><Sort /></el-icon> 日期升序（最早）
                </el-dropdown-item>
                <el-dropdown-item divided command="size_desc">
                  <el-icon><SortDown /></el-icon> 大小降序
                </el-dropdown-item>
                <el-dropdown-item command="size_asc">
                  <el-icon><Sort /></el-icon> 大小升序
                </el-dropdown-item>
                <el-dropdown-item divided command="duration_desc">
                  <el-icon><SortDown /></el-icon> 时长降序
                </el-dropdown-item>
                <el-dropdown-item command="duration_asc">
                  <el-icon><Sort /></el-icon> 时长升序
                </el-dropdown-item>
              </el-dropdown-menu>
            </template>
          </el-dropdown>

          <!-- 浏览模式切换：点击展开下拉，横向图标选择。浏览模式只用于工作区，
               媒体库视角下不出现（媒体库从侧栏进，点侧栏的工作区回来） -->
          <el-dropdown
            v-if="!inLibrary"
            ref="browseModeDropdownRef"
            trigger="click"
            popper-class="browse-mode-dropdown"
          >
            <el-button
              :class="['browse-mode-btn', { active: fileStore.browseMode !== 'all' }]"
              :icon="browseModeIcon"
              circle
              :title="`浏览模式：${currentBrowseModeLabel}`"
            />
            <template #dropdown>
              <div class="browse-mode-options">
                <button
                  v-for="opt in browseModeOptions"
                  :key="opt.value"
                  type="button"
                  :class="['browse-mode-option', { active: fileStore.browseMode === opt.value }]"
                  :title="opt.label"
                  @click="handleSelectBrowseMode(opt.value)"
                >
                  <el-icon :size="18"><component :is="opt.icon" /></el-icon>
                  <span class="browse-mode-option-label">{{ opt.label }}</span>
                </button>
              </div>
            </template>
          </el-dropdown>

          <!-- 视图模式切换 -->
          <el-button-group class="view-mode-group">
            <el-button
              :class="['view-mode-btn', { active: fileStore.viewMode === 'grid' }]"
              :icon="Grid"
              @click="fileStore.setViewMode('grid')"
              :title="'网格视图'"
            />
            <el-button
              :class="['view-mode-btn', { active: fileStore.viewMode === 'list' }]"
              :icon="List"
              @click="fileStore.setViewMode('list')"
              :title="'列表视图'"
            />
          </el-button-group>

          <!-- 卡片大小调整（UI-03-08）：点按钮开合、点面板外关闭；网格与列表固定紧凑密度，不再提供密度开关。
               trigger="click" 由 popover 自己切换显隐，参考按钮上不要再写 @click 取反，否则点开即关 -->
          <el-popover
            v-if="fileStore.viewMode === 'grid'"
            v-model:visible="sizeSliderVisible"
            trigger="click"
            placement="bottom-end"
            :width="248"
            popper-class="size-slider-popover"
          >
            <template #reference>
              <el-button
                :class="['size-slider-btn', { active: sizeSliderVisible }]"
                :icon="ScaleToOriginal"
                circle
                title="调整卡片大小"
              />
            </template>
            <div class="size-slider-panel" role="group" aria-label="卡片大小">
              <!-- 标题行：名称、当前尺寸、恢复默认 -->
              <div class="size-slider-head">
                <span class="size-slider-title">卡片大小</span>
                <span class="size-slider-value">{{ fileStore.gridItemSize }}<small>px</small></span>
                <button
                  type="button"
                  class="size-slider-icon-btn"
                  title="恢复默认大小"
                  aria-label="恢复默认大小"
                  :disabled="fileStore.gridItemSize === GRID_SIZE_DEFAULT"
                  @click="fileStore.setGridItemSize(GRID_SIZE_DEFAULT)"
                >
                  <el-icon :size="14"><RefreshLeft /></el-icon>
                </button>
              </div>
              <!-- 尺寸滑块：两端缩小/放大按钮，每次 ±16px -->
              <div class="size-slider-track">
                <button
                  type="button"
                  class="size-slider-icon-btn"
                  title="缩小"
                  aria-label="缩小"
                  :disabled="fileStore.gridItemSize <= GRID_SIZE_MIN"
                  @click="nudgeGridSize(-1)"
                >
                  <el-icon :size="14"><ZoomOut /></el-icon>
                </button>
                <el-slider
                  :model-value="fileStore.gridItemSize"
                  :min="GRID_SIZE_MIN"
                  :max="GRID_SIZE_MAX"
                  :step="GRID_SIZE_STEP"
                  :show-tooltip="false"
                  size="small"
                  aria-label="卡片大小"
                  @update:model-value="fileStore.setGridItemSize($event as number)"
                />
                <button
                  type="button"
                  class="size-slider-icon-btn"
                  title="放大"
                  aria-label="放大"
                  :disabled="fileStore.gridItemSize >= GRID_SIZE_MAX"
                  @click="nudgeGridSize(1)"
                >
                  <el-icon :size="14"><ZoomIn /></el-icon>
                </button>
              </div>
              <!-- 预设档位：当前值恰好落在某档时高亮，否则都不高亮 -->
              <div class="size-presets" role="radiogroup" aria-label="预设大小">
                <button
                  v-for="preset in GRID_SIZE_PRESETS"
                  :key="preset.value"
                  type="button"
                  role="radio"
                  :aria-checked="fileStore.gridItemSize === preset.value"
                  :class="['size-preset', { active: fileStore.gridItemSize === preset.value }]"
                  :title="`${preset.label}（${preset.value}px）`"
                  @click="fileStore.setGridItemSize(preset.value)"
                >{{ preset.label }}</button>
              </div>
            </div>
          </el-popover>

          <!-- 窄屏时折叠到 more 菜单的按钮 -->
          <template v-if="toolbarWide">
            <el-button
              :icon="appStore.detailPanelVisible ? ArrowRight : ArrowLeft"
              circle
              @click="appStore.toggleDetailPanel()"
              :title="appStore.detailPanelVisible ? '隐藏详情' : '显示详情'"
            />
            <el-button
              :icon="appStore.isDark ? Sunny : Moon"
              circle
              @click="appStore.toggleTheme()"
              :title="appStore.isDark ? '切换到浅色模式' : '切换到深色模式'"
            />
          </template>
          <template v-else>
            <el-dropdown trigger="click" placement="bottom-end">
              <el-button :icon="MoreFilled" circle :title="'更多'" />
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item @click="appStore.toggleDetailPanel()">
                    <el-icon><component :is="appStore.detailPanelVisible ? ArrowRight : ArrowLeft" /></el-icon>
                    {{ appStore.detailPanelVisible ? '隐藏详情' : '显示详情' }}
                  </el-dropdown-item>
                  <el-dropdown-item @click="appStore.toggleTheme()">
                    <el-icon><component :is="appStore.isDark ? Sunny : Moon" /></el-icon>
                    {{ appStore.isDark ? '浅色模式' : '深色模式' }}
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </template>
        </div>
      </header>

      <!-- 浏览标签页栏 -->
      <BrowserTabsBar />
      <BrowserContextBar
        @clear-filters="clearFilters"
        @manage-tags="batchOpsRef?.openAddTags()"
        @delete-selected="batchOpsRef?.confirmDelete()"
      />

      <!-- 文件浏览器 -->
      <div class="content-area">
        <BrowserView @delete-selected="batchOpsRef?.confirmDelete($event)" />
      </div>

      <Transition name="bar-expand">
        <div v-if="fileStore.activeTab.queryError" class="query-error" role="alert">
          {{ fileStore.activeTab.queryError }}
          <el-button size="small" @click="fileStore.reloadCurrentView()">重试</el-button>
        </div>
      </Transition>
      <!-- 底部状态栏 -->
      <footer class="status-bar">
        <div class="status-bar-left">
          <BackgroundTasks />
          <Transition name="th-fade">
            <span v-if="fileStore.isLoading && !fileStore.isScanning" class="status-text loading-status">
              <el-icon class="loading-icon"><Loading /></el-icon> 加载中...
            </span>
          </Transition>
        </div>
        <div class="status-bar-right">
          <span class="file-count" :title="`已加载 ${fileStore.files.length} / 共 ${fileStore.totalCount} 个文件`">已加载 {{ fileStore.files.length }} / 共 {{ fileStore.totalCount }} 个文件</span>
        </div>
      </footer>
    </main>

    <!-- 隐藏详情时卸载组件，释放媒体流与播放器资源；清空选择时组件不卸载，播放器由 DetailPanel 自己释放。
         调节条与面板同处一个停靠容器，进出场动画作用在容器上：
         只做位移滑入/滑出，中列宽度在过程中只变化一次（见 .detail-slide-* 样式说明）。 -->
    <Transition name="detail-slide">
      <div v-if="detailShown" class="detail-dock">
        <div class="panel-resizer detail-resizer" role="separator" tabindex="0" aria-label="调整详情宽度" aria-orientation="vertical" :aria-valuenow="appStore.detailWidth" :aria-valuemin="280" :aria-valuemax="480" @pointerdown="startResize('detail', $event)" @keydown="resizeKey('detail', $event)" @dblclick="appStore.detailWidth = 320" />
        <DetailPanel class="visible" />
      </div>
    </Transition>

    <!-- 批量操作对话框 -->
    <BatchOperations ref="batchOpsRef" />

    <!-- 日志查看器（菜单栏 工具 → 查看日志 调起） -->
    <LogViewer ref="logViewerRef" />

    <!-- 设置弹窗（菜单栏 工具 → 设置 调起） -->
    <SettingsDialog ref="settingsDialogRef" />

    <!-- 标签包导入/导出向导（菜单栏 文件 → 导入/导出 调起） -->
    <TagTransferDialog
      v-model="showTagTransfer"
      :workspace="appStore.activeWorkspace || ''"
      :initial-action="tagTransferAction"
      @imported="onTagsImported"
    />

    <!-- 媒体库的新建与设置（侧栏、空状态、取值页头等处经 libraryStore.openDialog 调起） -->
    <LibraryDialog />
    </div>
  </div>
</template>

<script setup lang="ts">
import {
  CollectionTag,
  Expand,
  Fold,
  Grid,
  List,
  ArrowRight,
  ArrowLeft,
  ArrowDown,
  Sunny,
  Moon,
  Sort,
  SortUp,
  SortDown,
  Loading,
  Refresh,
  Folder,
  FolderOpened,
  Menu,
  Connection,
  Operation,
  ScaleToOriginal,
  MoreFilled,
  Plus,
  Close,
  RefreshLeft,
  ZoomIn,
  ZoomOut,
} from '@element-plus/icons-vue'

import { useAppStore } from '../stores/app'
import {
  GRID_SIZE_DEFAULT,
  GRID_SIZE_MAX,
  GRID_SIZE_MIN,
  GRID_SIZE_PRESETS,
  GRID_SIZE_STEP,
  useFileStore,
} from '../stores/files'
import { useLibraryStore } from '../stores/library'
import { countDescendants, flattenWithoutFacetValues, isFacetTag, useTagStore } from '../stores/tags'
import { useVisibleTagTree } from '../composables/useVisibleTagTree'
import TagPanel from './TagPanel.vue'
import BackgroundTasks from '../components/BackgroundTasks.vue'
import BrowserContextBar from '../components/BrowserContextBar.vue'
import SearchBar from '../components/SearchBar.vue'
import BrowserTabsBar from '../components/BrowserTabsBar.vue'
import LibrarySidebarPanel from '../components/library/LibrarySidebarPanel.vue'
import LibraryDialog from '../components/library/LibraryDialog.vue'
import FacetIcon from '../components/library/FacetIcon.vue'
import { MAX_TABS, isTabAt, isTagLitInLibrary } from '../stores/browserTabs'
import { workspacePalette } from '../utils/workspaceColor'
import { workspacesOfRoots } from '../utils/libraryDisplay'
const BrowserView = defineAsyncComponent(() => import('./BrowserView.vue'))
const DetailPanel = defineAsyncComponent(() => import('./DetailPanel.vue'))
import BatchOperations from '../components/BatchOperations.vue'
import AppMenuBar from '../components/AppMenuBar.vue'
import LogViewer from '../components/LogViewer.vue'
import SettingsDialog from '../components/SettingsDialog.vue'
import TagTransferDialog from './TagTransferDialog.vue'
import { defineAsyncComponent, h, ref, computed, markRaw, nextTick, onMounted, onUnmounted, watch } from 'vue'
import { wsClient } from '../api/websocket'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { ScanProgressEvent, ScanCompletedEvent } from '../types'
import type { TagTreeNode } from '../stores/tags'
import { isTagDragInProgress } from '../utils/drag'
import { notifyBeforeLayoutShift } from '../utils/layoutFlip'
import { hasItemDrag, getItemDrag, clearItemDragState, itemDropEffect } from '../utils/dragItems'
import { NO_COPY_MESSAGE } from '../utils/itemTransfer'
import { fileApi } from '../api/files'
import { folderApi } from '../api/folders'
import { tagApi } from '../api/tags'
import type { FacetIssues } from '../api/tags'
import { describeFacetIssues, describeFacetTidy, hasFacetIssues } from '../utils/facetTidy'

const batchOpsRef = ref<InstanceType<typeof BatchOperations> | null>(null)
const logViewerRef = ref<InstanceType<typeof LogViewer> | null>(null)
const settingsDialogRef = ref<InstanceType<typeof SettingsDialog> | null>(null)
const showTagTransfer = ref(false)
const tagTransferAction = ref<'export' | 'import' | null>(null)

function openTagTransfer(action: 'export' | 'import') {
  if (!appStore.activeWorkspace) {
    ElMessage.warning('请先选择工作区')
    return
  }
  tagTransferAction.value = action
  showTagTransfer.value = true
}

async function onTagsImported() {
  // 导入完成后，主动让 TagPanel 重新拉取当前工作区的标签
  window.dispatchEvent(new CustomEvent('taghive:tags-imported'))

  // 标签包里可能带着媒体库、浏览维度和片名：库清单重新取一遍，
  // 等标签树也到位后，再让停在媒体库里的标签页按新数据重载
  try {
    await Promise.all([
      libraryStore.loadLibraries(true),
      tagStore.ensureLoaded(fileStore.tagRootOf()),
    ])
  } catch (error) {
    console.error('Failed to reload media libraries after import:', error)
  }
  fileStore.queueLibraryRefresh()
}

// 检查、确认、整理是一串异步步骤：进行中再点菜单不重复发起
let facetTidyRunning = false

/**
 * 菜单「工具 → 整理浏览维度数据…」：先检查，有历史违规数据时列出数量并确认，再一次性整理。
 */
async function runFacetTidy() {
  if (facetTidyRunning) return
  facetTidyRunning = true
  try {
    let issues: FacetIssues
    try {
      issues = await tagApi.facetIssues()
    } catch (error) {
      console.error('Failed to check facet data:', error)
      ElMessage.error('检查浏览维度数据失败，请稍后重试')
      return
    }
    if (!hasFacetIssues(issues)) {
      ElMessage.success('没有需要整理的数据')
      return
    }
    try {
      await ElMessageBox.confirm(
        // 每类一段：这是不可撤销的操作，分段才读得清
        h('div', null, describeFacetIssues(issues).map((line, index) =>
          h('p', index ? { style: 'margin-top: 8px' } : null, line))),
        '整理浏览维度数据',
        { confirmButtonText: '整理', cancelButtonText: '取消', type: 'warning' },
      )
    } catch {
      return
    }
    try {
      ElMessage.success(describeFacetTidy(await libraryStore.tidyFacets()))
    } catch (error) {
      // 不说「数据没有改动」：超时或断网时结果未知；整理可以重复执行，再试一次是安全的
      console.error('Failed to tidy facet data:', error)
      ElMessage.error('整理没有完成，请稍后再试一次')
    }
  } finally {
    facetTidyRunning = false
  }
}

const appStore = useAppStore()
const fileStore = useFileStore()
const libraryStore = useLibraryStore()
const tagStore = useTagStore()

/** 当前标签页是否停在媒体库视角 */
const inLibrary = computed(() => fileStore.browseMode === 'library')

// 侧栏列的标签树与标签面板共用：工作区视角（含全局视图）不含浏览维度及其取值，
// 媒体库视角下只有当前库的维度与它们下面的取值
const { visibleTree } = useVisibleTagTree()

// 折叠态标签图标按层级平铺：父→子→孙，忽略 expandedTagIds（窄列里没法展开）；
// 工作区视角下没有维度；媒体库视角下只列当前库的维度，维度只列它自己，取值不进窄列
const collapsedTagFlatList = computed<TagTreeNode[]>(() => flattenWithoutFacetValues(visibleTree.value))

// 全局 dragover 处理：标签拖拽经过中间层时防止显示禁止图标
function handleLayoutDragOver(event: DragEvent) {
  if (isTagDragInProgress()) {
    event.preventDefault()
    if (event.dataTransfer) {
      event.dataTransfer.dropEffect = 'copy'
    }
  }
}

const sizeSliderVisible = ref(false)

/** 卡片大小面板两端按钮：每次调整两档滑块步长（16px），越界由 setGridItemSize 夹住 */
function nudgeGridSize(direction: -1 | 1) {
  fileStore.setGridItemSize(fileStore.gridItemSize + direction * GRID_SIZE_STEP * 2)
}
const toolbarRef = ref<HTMLElement | null>(null)
const toolbarWidth = ref(800)
// 工具栏的实际高度（紧凑工具栏会换成两行）：抽屉形态的详情栏从它下方开始，不遮住工具栏右端的详情显隐按钮
const toolbarHeight = ref(0)

// 工具栏宽度 >= 720px 时显示完整按钮，否则折叠到 more 菜单
const toolbarWide = computed(() => toolbarWidth.value >= 840)

// 检测是否为移动设备
const isMobile = ref(false)

/** 详情栏停靠的最小窗口宽度，与样式里抽屉断点 @media (max-width: 1279px) 保持一致 */
const DOCK_MIN_WIDTH = 1280
/** 详情栏停靠进场、退场的时长，与 .detail-slide-* 的 --motion-slow / --motion-base 同步 */
const DOCK_ENTER_MS = 320
const DOCK_LEAVE_MS = 220

/** 当前窗口宽度下详情栏是停靠形态（参与布局），而不是浮在中列上方的抽屉 */
function isDockLayout(): boolean {
  if (typeof window === 'undefined') return false
  if (typeof window.matchMedia === 'function') return window.matchMedia(`(min-width: ${DOCK_MIN_WIDTH}px)`).matches
  return (window.innerWidth ?? 0) >= DOCK_MIN_WIDTH
}

// 停靠形态的响应式副本：窗口跨过 1280px 时 detailShown 要跟着重算。
// 初值在 setup 里同步取，首屏就按正确形态渲染，不会先隐藏再滑入
const dockLayout = ref(isDockLayout())

// 详情栏是否显示：启用详情且非移动宽度。停靠形态常开（没有活动项时显示空状态）；
// 抽屉形态浮在文件区上方，只在选中了文件（或资源管理器模式下选中了目录卡片）时出现。
// 目录不算 hasSelection：状态栏、UI-07 批量操作栏仍只看文件选择
const detailShown = computed(() =>
  !isMobile.value && appStore.detailPanelVisible && (dockLayout.value || fileStore.hasDetailTarget))

// 停靠形态下详情栏开合会让中列一次性变宽或变窄：在 DOM 更新之前通知文件区记下卡片位置，
// 新布局渲染后由 BrowserView 做 FLIP（utils/layoutFlip.ts）。
// 停靠形态下开合只来自详情显隐按钮（含 BrowserView 里两处自动打开）和窗口跨过断点，选择变化不再开合。
// 用 flush: 'pre' 且必须放在 MainLayout 里：同一组件的 pre watcher 排在它自己的渲染任务之前
// （调度队列按组件实例 uid 排序，同 uid 时 pre 优先），回调时停靠容器还没插进 DOM，量到的正是用户看到的位置；
// 放进 BrowserView 就晚了（MainLayout 的 uid 更小，先渲染）。不用 sync：一轮更新里显隐条件可能先后变几次
// （syncViewport 一次改两个量），sync 会逐次通知，pre 只在一轮更新的最终结果真的变了时回调一次。
// 抽屉形态浮在中列上方、不改布局，不用通知
watch(detailShown, shown => {
  if (!isDockLayout()) return
  notifyBeforeLayoutShift(shown ? DOCK_ENTER_MS : DOCK_LEAVE_MS)
})

// 是否正在拖动面板调节条：期间关闭面板宽度过渡，保证宽度紧跟指针
const resizing = ref(false)

/** 按窗口宽度同步移动宽度与详情栏形态 */
const syncViewport = () => {
  isMobile.value = window.innerWidth < 768
  dockLayout.value = isDockLayout()
}

let toolbarObserver: ResizeObserver | null = null

onMounted(() => {
  syncViewport()
  window.addEventListener('resize', syncViewport)

  // 监听工具栏宽度
  if (toolbarRef.value) {
    toolbarObserver = new ResizeObserver((entries) => {
      toolbarWidth.value = entries[0].contentRect.width
      toolbarHeight.value = (entries[0].target as HTMLElement).offsetHeight
    })
    toolbarObserver.observe(toolbarRef.value)
    toolbarWidth.value = toolbarRef.value.clientWidth
    toolbarHeight.value = toolbarRef.value.offsetHeight
  }
})

onUnmounted(() => {
  window.removeEventListener('resize', syncViewport)
  toolbarObserver?.disconnect()
})

// 排序选项映射
const sortOptions: Record<string, { field: string; desc: boolean; label: string }> = {
  name_asc: { field: 'name', desc: false, label: '名称升序' },
  name_desc: { field: 'name', desc: true, label: '名称降序' },
  modified_at_asc: { field: 'modified_at', desc: false, label: '日期升序' },
  modified_at_desc: { field: 'modified_at', desc: true, label: '日期降序' },
  size_asc: { field: 'size', desc: false, label: '大小升序' },
  size_desc: { field: 'size', desc: true, label: '大小降序' },
  duration_asc: { field: 'duration', desc: false, label: '时长升序' },
  duration_desc: { field: 'duration', desc: true, label: '时长降序' },
  // 只在媒体库里出现：其他模式下按年份排序会退回按名称
  year_asc: { field: 'year', desc: false, label: '年份升序' },
  year_desc: { field: 'year', desc: true, label: '年份降序' },
}

/** 排序菜单里「名称」的叫法：媒体库里按片名排 */
const nameSortWord = computed(() => (fileStore.browseMode === 'library' ? '片名' : '名称'))

function clearFilters() {
  // 媒体库里清的是附加条件、搜索词与类型，所在的库、维度、取值不动
  if (fileStore.browseMode === 'library') {
    void fileStore.clearLibraryFilters()
    return
  }
  fileStore.activeTab.searchText = ''
  fileStore.activeTab.searchType = ''
  tagStore.clearSelection()
  void fileStore.reloadCurrentView()
}
function changePanelWidth(panel: 'sidebar' | 'detail', value: number) {
  if (panel === 'sidebar') appStore.sidebarWidth = Math.max(200, Math.min(360, value))
  else appStore.detailWidth = Math.max(280, Math.min(480, value))
}
function resizeKey(panel: 'sidebar' | 'detail', event: KeyboardEvent) {
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  const current = panel === 'sidebar' ? appStore.sidebarWidth : appStore.detailWidth
  const direction = (event.key === 'ArrowRight' ? 1 : -1) * (panel === 'detail' ? -1 : 1)
  changePanelWidth(panel, event.key === 'Home' ? 0 : event.key === 'End' ? 999 : current + direction * 16)
}
function startResize(panel: 'sidebar' | 'detail', event: PointerEvent) {
  event.preventDefault()
  const start = event.clientX
  const width = panel === 'sidebar' ? appStore.sidebarWidth : appStore.detailWidth
  const target = event.currentTarget as HTMLElement
  target.setPointerCapture(event.pointerId)
  resizing.value = true
  const move = (e: PointerEvent) => changePanelWidth(panel, width + (e.clientX - start) * (panel === 'detail' ? -1 : 1))
  const stop = () => { resizing.value = false; target.removeEventListener('pointermove', move); target.removeEventListener('lostpointercapture', stop) }
  target.addEventListener('pointermove', move)
  target.addEventListener('lostpointercapture', stop)
}

// 处理排序命令
const handleSortCommand = (command: string) => {
  const option = sortOptions[command]
  if (option) {
    // 明确指定字段与方向，由 store 按当前浏览上下文（蜂巢/树窗层级、
    // 标签过滤或全部文件）重载，避免跳回全部文件视图
    fileStore.setSort(option.field, option.desc)
  }
}

// 获取当前排序图标
const getSortIcon = () => {
  if (fileStore.sortDesc) {
    return SortDown
  }
  return SortUp
}

// 获取当前排序标签
const getSortLabel = () => {
  const inLibrary = fileStore.browseMode === 'library'
  // 年份只在媒体库里有意义，其他模式下实际按名称排（见 files store 的 plainSortBy）
  const currentField = !inLibrary && fileStore.sortBy === 'year' ? 'name' : fileStore.sortBy
  const currentDesc = fileStore.sortDesc

  // 媒体库里的「名称」是片名
  if (currentField === 'name') return `${nameSortWord.value}${currentDesc ? '降序' : '升序'}`

  for (const [, option] of Object.entries(sortOptions)) {
    if (option.field === currentField && option.desc === currentDesc) {
      return option.label
    }
  }

  // 默认显示
  const fieldLabels: Record<string, string> = {
    name: '名称',
    modified_at: '日期',
    size: '大小',
    duration: '时长',
    year: '年份',
  }
  const fieldLabel = fieldLabels[currentField] || currentField
  return currentDesc ? `${fieldLabel}降序` : `${fieldLabel}升序`
}

/** 当前媒体库的范围目录落在哪些工作区里（按侧栏顺序） */
function libraryWorkspaces(): string[] {
  const library = fileStore.currentLibrary
  return library ? workspacesOfRoots(library.roots, appStore.workspaces) : []
}

// 处理重新扫描
const handleRescan = () => {
  if (inLibrary.value) {
    // 媒体库视角：扫库的范围目录所在的工作区
    const targets = libraryWorkspaces()
    if (!targets.length) {
      // 范围目录在应用里被删光的库：原因不是工作区没添加，而是库已经没有范围
      ElMessage.warning(
        fileStore.currentLibrary?.roots.length === 0
          ? '这个媒体库没有范围目录了，请先重新选择范围'
          : '这个媒体库的范围不在已添加的工作区里'
      )
      return
    }
    wsClient.connect()
    fileStore.startScanning()
    for (const ws of targets) wsClient.startScan(ws)
    ElMessage.success(targets.length > 1 ? `开始扫描媒体库所在的 ${targets.length} 个工作区...` : '开始扫描媒体库所在的工作区...')
    return
  }
  if (appStore.isGlobalView) {
    // 全局视图：扫描所有工作区
    if (appStore.workspaces.length === 0) {
      ElMessage.warning('请先添加工作区')
      return
    }
    wsClient.connect()
    fileStore.startScanning()
    for (const ws of appStore.workspaces) {
      wsClient.startScan(ws)
    }
    ElMessage.success('开始扫描所有工作区...')
  } else {
    if (!appStore.activeWorkspace) {
      ElMessage.warning('请先选择工作区')
      return
    }
    wsClient.connect()
    fileStore.startScanning()
    wsClient.startScan(appStore.activeWorkspace)
    ElMessage.success('开始扫描工作区...')
  }
}

// 顶部菜单栏命令分发
function handleMenuCommand(command: string) {
  switch (command) {
    case 'file:add-workspace':
      handleAddWorkspace()
      break
    case 'file:rescan':
      handleRescan()
      break
    case 'file:exit':
      window.close()
      break
    case 'edit:select-all':
      fileStore.selectAll()
      break
    case 'edit:clear-selection':
      fileStore.clearSelection()
      break
    case 'edit:focus-search': {
      const el = document.querySelector<HTMLInputElement>('.search-bar input')
      el?.focus()
      el?.select()
      break
    }
    case 'edit:manage-tags': {
      if (appStore.sidebarCollapsed) appStore.toggleSidebar()
      const btn = document.querySelector<HTMLElement>('.tag-panel .panel-header .header-actions .el-button')
      btn?.click()
      break
    }
    case 'tools:view-logs':
      logViewerRef.value?.open()
      break
    case 'tools:settings':
      settingsDialogRef.value?.open()
      break
    case 'tools:tidy-facets':
      void runFacetTidy()
      break
    case 'file:export-tags':
      openTagTransfer('export')
      break
    case 'file:import-tags':
      openTagTransfer('import')
      break
    case 'help:about':
      ElMessage.info('TagHive · 基于标签的文件管理工具')
      break
    default:
      ElMessage.info('该功能尚未实现')
  }
}

// ===== 工作区管理 =====
function getWorkspaceName(ws: string): string {
  // 取路径最后一段作为显示名
  return ws.replace(/\\/g, '/').split('/').filter(Boolean).pop() || ws
}

/** 工作区圆点记号颜色，与该工作区标签页底色同色相 */
function workspaceDot(ws: string): string {
  return workspacePalette(ws, appStore.isDark).dot
}

async function handleAddWorkspace() {
  // 记录调用前的工作区列表，用于判断本次是否新增
  const existingBefore = new Set(appStore.workspaces)
  const selected = await appStore.selectFolder()
  if (selected) {
    // 当前标签页未固定时，监听工作区的 watcher 已把它原地换成新工作区；固定时另开标签页。
    // 这里再走一遍点击工作区的流程：停在媒体库里的标签页由它带回工作区
    await handleSwitchWorkspace(selected)
    // 仅对“新添加的工作区”自动扫描；已存在的工作区只切换不重复扫描
    if (!existingBefore.has(selected)) {
      wsClient.connect()
      fileStore.startScanning()
      wsClient.startScan(selected)
      ElMessage.success('已添加工作区，开始扫描...')
    }
  }
}

/**
 * 点击侧栏工作区：新建一个该工作区的标签页，已有标签页不受影响。
 *
 * 标签页与工作区解绑后，工作区不再是全局状态，而是标签页的属性；
 * 若已存在该工作区的标签页则直接切过去，避免重复点击堆积标签页。
 *
 * 当前标签页停在媒体库里时：点工作区就是离开媒体库，这个标签页原地回到该工作区，
 * 浏览模式恢复成进入媒体库之前的那一种（与点侧栏的媒体库进来对称）。
 * 标签页已固定时不原地回去，切到或新建该工作区的标签页（见 fileStore.divertPinnedTab）。
 */
async function handleSwitchWorkspace(ws: string) {
  if (inLibrary.value) {
    await fileStore.leaveLibrary(ws, false)
    return
  }
  // 当前标签页已经在这个工作区：不动（同工作区开了几个标签页时，不跳到最前面那个）
  if (isTabAt(fileStore.activeTab, { workspace: ws, isGlobalView: false })) return
  const existing = fileStore.tabList.find(
    t => t.browseMode !== 'library' && !t.isGlobalView && t.workspace === ws
  )
  if (existing) {
    await fileStore.switchTab(existing.id)
    return
  }
  await openWorkspaceTab(ws, false)
}

/**
 * 新建指定工作区的标签页并切换过去。
 *
 * @param ws 工作区根路径；全局视图时传空串
 * @param isGlobalView 是否为跨工作区全局视图
 */
async function openWorkspaceTab(ws: string, isGlobalView: boolean) {
  // appStore 同步、标签树重载与数据加载都由 addTab → switchTab 统一完成，
  // 这里只负责建标签页，避免两处各做一遍引发重复加载
  const created = await fileStore.addTab({
    workspace: ws,
    isGlobalView,
    currentFolderPath: isGlobalView ? '' : ws,
  })
  if (!created) {
    // grouping：与标签栏的同文案提示合并成一条（添加工作区撞上限时两处都会提示）
    ElMessage.warning({ message: `标签页数量已达上限（${MAX_TABS} 个），请先关闭部分标签页`, grouping: true })
  }
}

// ─── 拖拽文件/文件夹到侧栏工作区：移动/复制到该工作区的记忆层级 ───
const dropActiveWs = ref('')

// 解析目标目录：优先该工作区上次浏览层级（须仍位于该工作区下），否则工作区根
function resolveWsTargetDir(ws: string): string {
  const remembered = fileStore.getRememberedFolder(ws)
  if (remembered) {
    const r = remembered.replace(/\\/g, '/')
    const root = ws.replace(/\\/g, '/')
    if (r === root || r.startsWith(root + '/')) return remembered
  }
  return ws
}

function onWorkspaceDragOver(ws: string, event: DragEvent) {
  const drag = getItemDrag()
  if (!hasItemDrag(event) && !drag) return
  // 文件夹拖到自身工作区根不允许（无意义/防自包含由后端兜底）
  event.preventDefault()
  dropActiveWs.value = ws
  if (event.dataTransfer) {
    event.dataTransfer.dropEffect = itemDropEffect(event)
  }
}

function onWorkspaceDragLeave(ws: string) {
  if (dropActiveWs.value === ws) dropActiveWs.value = ''
}

async function onWorkspaceDrop(ws: string, event: DragEvent) {
  if (!hasItemDrag(event) && !getItemDrag()) return
  event.preventDefault()
  dropActiveWs.value = ''
  const drag = getItemDrag()
  clearItemDragState()
  if (!drag) return
  const copy = event.ctrlKey || event.metaKey
  if (copy && drag.noCopy) {
    ElMessage.warning(NO_COPY_MESSAGE)
    return
  }
  const targetDir = resolveWsTargetDir(ws)
  try {
    if (drag.kind === 'file' && drag.fileIds?.length) {
      if (copy) {
        const r = await fileApi.copy(drag.fileIds, targetDir, ws)
        ElMessage.success(`已复制 ${r.files.length} 个文件到「${getWorkspaceName(ws)}」`)
      } else {
        const r = await fileApi.move(drag.fileIds, targetDir, ws)
        ElMessage.success(`已移动 ${r.files.length} 个文件到「${getWorkspaceName(ws)}」`)
      }
    } else if (drag.kind === 'folder' && drag.folderPath) {
      const src = drag.folderPath.replace(/\\/g, '/')
      const dst = targetDir.replace(/\\/g, '/')
      if (dst === src || dst.startsWith(src + '/')) {
        ElMessage.warning('不能移动到文件夹自身或其子目录')
        return
      }
      if (copy) {
        await folderApi.copyFolder(drag.folderPath, targetDir)
        ElMessage.success(`已复制文件夹到「${getWorkspaceName(ws)}」`)
      } else {
        await folderApi.moveFolder(drag.folderPath, targetDir, ws)
        ElMessage.success(`已移动文件夹到「${getWorkspaceName(ws)}」`)
      }
    }
    // 移动会从源（通常是当前工作区）移走文件，复制也可能落入当前工作区，
    // 统一刷新当前工作区列表，确保卡片及时更新。
    reloadCurrentFiles()
  } catch (error: any) {
    ElMessage.error(error?.response?.data?.detail || (copy ? '复制失败' : '移动失败'))
  }
}

// 点击「全部工作区」：同样新建标签页，已有标签页不受影响；
// 停在媒体库里时与点工作区一样，当前标签页原地回到全局视图；
// 标签页已固定时不原地回去，切到或新建全局视图的标签页
async function handleSetGlobalView() {
  if (appStore.workspaces.length === 0) return
  if (inLibrary.value) {
    await fileStore.leaveLibrary('', true)
    return
  }
  // 当前标签页已经在全局视图：不动
  if (isTabAt(fileStore.activeTab, { workspace: '', isGlobalView: true })) return
  const existing = fileStore.tabList.find(t => t.browseMode !== 'library' && t.isGlobalView)
  if (existing) {
    await fileStore.switchTab(existing.id)
    return
  }
  await openWorkspaceTab('', true)
}

async function handleRemoveWorkspace(ws: string) {
  appStore.removeWorkspace(ws)
  fileStore.forgetWorkspaceFolder(ws)
  // 关闭该工作区的标签页：其内容已随工作区移除而失效。
  // closeTab 恒保留最后一个标签页，若全部标签页都属于该工作区，
  // 留下的那个由 refreshForWorkspace 重置到新的活动工作区。
  await fileStore.closeWorkspaceTabs(ws)
  refreshForWorkspace()
}

function refreshForWorkspace() {
  // 媒体库与工作区无关：停在媒体库里时按库重载，工作区少了一个，标签树也重取一遍
  if (inLibrary.value) {
    void tagStore.loadTags(fileStore.tagRootOf())
    void fileStore.reloadCurrentView()
    return
  }
  const root = appStore.currentWorkspace || undefined
  tagStore.loadTags(root)
  tagStore.clearSelection()
  // 切换工作区时清空文件选择，避免带着上个工作区的选中项进入新工作区
  fileStore.clearSelection()
  if (fileStore.browseMode !== 'all' && !root && !appStore.isGlobalView) {
    fileStore.setBrowseMode('all')
  }
  // 文件夹浏览/树窗模式下，文件列表由导航组件或工作区监听按记忆层级恢复，
  // 此处不再 search 覆盖，避免回到根目录或与目录加载竞争。
  if (fileStore.browseMode !== 'all' && root) return
  fileStore.search({ root })
}

// 重新加载当前文件列表（不改变浏览模式/层级），用于移动、复制等操作后刷新。
// 与 refreshForWorkspace 不同：folder/tree 模式下也会真正重载当前目录内容。
function reloadCurrentFiles() {
  const root = appStore.currentWorkspace || undefined
  // 媒体库按标签页在库里的位置重载，不是按目录
  if (fileStore.browseMode === 'library') {
    void fileStore.reloadCurrentView()
    return
  }
  if (fileStore.browseMode !== 'all' && fileStore.currentFolderPath) {
    fileStore.loadFolderContents(fileStore.currentFolderPath)
  } else {
    fileStore.search({ root })
  }
}

// 每个完成事件都携带队列剩余数，所有工作区处理完才结束全局进度。
const wsUnsubscribers: Array<() => void> = []
onMounted(() => {
  wsClient.connect()
  wsUnsubscribers.push(wsClient.on('scan_started', () => fileStore.startScanning()))
  wsUnsubscribers.push(wsClient.on<ScanProgressEvent>('scan_progress', data => {
    fileStore.updateScanProgress(data.count, data.total, data.percentage, `${data.path} · ${data.current_file ?? ''}`)
  }))
  wsUnsubscribers.push(wsClient.on<ScanCompletedEvent>('scan_completed', data => {
    if (!data.remaining) fileStore.completeScanning()
    ElMessage.success(`${data.cancelled ? '扫描已取消' : '扫描完成'}，处理 ${data.total} 个文件${data.remaining ? `，剩余 ${data.remaining} 个工作区` : ''}`)
    void fileStore.refreshChangedPaths([data.path])
  }))
  wsUnsubscribers.push(wsClient.on<{ message: string; remaining?: number }>('scan_error', error => {
    if (!error.remaining) fileStore.resetScanning()
    ElMessage.error(`扫描失败: ${error.message}`)
  }))
})

onUnmounted(() => {
  // 取消所有 WebSocket 事件订阅，避免组件多次挂载导致监听器累积
  for (const off of wsUnsubscribers) off()
  wsUnsubscribers.length = 0
})

// 浏览模式选项：下拉横向图标选择（value 与 store 的 BrowseMode 一致）。
// 只有工作区的四种：媒体库不是浏览模式，从侧栏的媒体库列表进入
const browseModeOptions = [
  { value: 'all', label: '全部文件', icon: markRaw(Menu) },
  { value: 'folder', label: '蜂巢导航', icon: markRaw(Connection) },
  { value: 'tree', label: '文件夹树窗', icon: markRaw(Operation) },
  { value: 'explorer', label: '资源管理器', icon: markRaw(FolderOpened) },
] as const

// 当前模式对应的触发按钮图标
const browseModeIcon = computed(() => {
  const opt = browseModeOptions.find((o) => o.value === fileStore.browseMode)
  return opt ? opt.icon : Menu
})

// 当前模式名称（触发按钮 tooltip 用）
const currentBrowseModeLabel = computed(() => {
  const opt = browseModeOptions.find((o) => o.value === fileStore.browseMode)
  return opt ? opt.label : '全部文件'
})

// 浏览模式下拉引用（选中后手动收起）
const browseModeDropdownRef = ref()

// 选择浏览模式并收起下拉
function handleSelectBrowseMode(mode: typeof browseModeOptions[number]['value']) {
  fileStore.setBrowseMode(mode)
  browseModeDropdownRef.value?.handleClose?.()
}

// 折叠态标签的高亮：媒体库里取自标签页在库里的位置（只作指示），其余模式取自标签面板的多选
function isCollapsedTagLit(tagId: number): boolean {
  if (fileStore.browseMode === 'library') return isTagLitInLibrary(fileStore.activeTab.library, tagId)
  return tagStore.isTagActive(tagId)
}

/**
 * 窄列不列取值，这里数维度下面点亮的标签（当前取值与附加条件）。
 *
 * 只在媒体库视角下有：工作区视角的窄列里没有浏览维度。
 *
 * @param node 窄列里的节点
 * @returns 维度下面点亮的标签数；不是维度或不在媒体库视角时为 0
 */
function collapsedHiddenLit(node: TagTreeNode): number {
  if (!inLibrary.value || !isFacetTag(node.tag)) return 0
  const view = fileStore.activeTab.library
  return countDescendants(node, id => isTagLitInLibrary(view, id))
}

/**
 * 窄列图标的悬停提示：维度下面有点亮的标签时带上个数；
 * 媒体库视角下点维度是展开侧栏去看它的取值，能展开侧栏时写上这一句。
 *
 * @param node 窄列里的节点
 * @returns 提示文字
 */
function collapsedTagTitle(node: TagTreeNode): string {
  const count = collapsedHiddenLit(node)
  const title = count > 0 ? `${node.tag.name}（里面已选 ${count} 个）` : node.tag.name
  return inLibrary.value && !isMobile.value && isFacetTag(node.tag)
    ? `${title}：点击展开侧栏查看取值`
    : title
}

/**
 * 媒体库视角下点窄列里的维度：展开侧栏，并在标签树里展开这个维度、滚到它那一行。
 *
 * 不改变文件浏览区（按取值筛选文件在交叉筛选条里进行）。窗口太窄、侧栏展不开时什么都不做。
 *
 * @param tagId 点的维度
 */
function revealFacetInSidebar(tagId: number) {
  if (isMobile.value || !isFacetTag(tagStore.tagMap.get(tagId))) return
  if (appStore.sidebarCollapsed) appStore.toggleSidebar()
  // 还没有取值的维度没有可展开的，不去改记住的折叠状态
  if (!tagStore.expandedTagIds.has(tagId) && tagStore.getDescendantIds(tagId).length > 0) {
    tagStore.toggleExpand(tagId)
  }
  void nextTick(() => {
    document
      .querySelector(`.tag-panel .tag-list [data-tag-id="${tagId}"]`)
      ?.scrollIntoView({ block: 'nearest' })
  })
}

// 折叠状态下点击标签图标：工作区视角切换选中并触发搜索；媒体库视角只把维度在侧栏里展开
function handleCollapsedTagClick(tagId: number) {
  if (inLibrary.value) {
    revealFacetInSidebar(tagId)
    return
  }
  const multi = false
  if (tagStore.selectedTagIds.has(tagId) && tagStore.selectedTagIds.size === 1) {
    tagStore.clearSelection()
    fileStore.reloadCurrentView()
    return
  }
  tagStore.selectTag(tagId, multi)
  if (tagStore.selectedTagIds.size > 0) {
    // 过滤范围由 store 按当前浏览模式/层级统一决定
    fileStore.filterByTags(Array.from(tagStore.effectiveTagIds))
  }
}
</script>

<style scoped>
.app-shell {
  display: flex;
  flex-direction: column;
  height: 100vh;
  overflow: hidden;
  background: linear-gradient(135deg, var(--color-bg-primary) 0%, var(--color-bg-secondary) 50%, var(--color-bg-tertiary) 100%);
}

.main-layout {
  display: flex;
  flex: 1 1 0;
  min-height: 0;
  overflow: hidden;
  /* 详情停靠容器（抽屉形态与退场浮层）的定位基准，使其上缘紧贴菜单栏下方 */
  position: relative;
}

/* ===== 工作区管理面板 ===== */
.workspace-panel {
  padding: 6px 8px;
  border-bottom: 1px solid var(--glass-border);
  display: flex;
  flex-direction: column;
  gap: 2px;
  flex-shrink: 0;
}

/* 折叠时立刻退出布局，不等淡出：它下面的媒体库图标和标签图标列排在它之后，
   淡出期间还占着高度的话，它们会先出现在偏低的位置、再整列向上跳 */
.sidebar.collapsed .workspace-panel {
  display: none !important;
}

.workspace-item {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 8px;
  border-radius: var(--radius-md);
  cursor: pointer;
  font-size: 13px;
  color: var(--color-text-secondary);
  transition: all 0.15s ease;
  position: relative;
  min-width: 0;
}

.workspace-item:hover {
  background: var(--color-bg-secondary);
  color: var(--color-text-primary);
}

.workspace-item.active {
  background: linear-gradient(135deg, var(--color-accent) 0%, var(--color-accent-hover) 100%);
  color: white;
}

.workspace-item.active .workspace-remove-btn {
  color: white;
}

.workspace-item.drop-active {
  outline: 2px dashed var(--color-accent);
  outline-offset: -2px;
  background: var(--color-bg-secondary);
}

/* 工作区列表：TransitionGroup 的容器，沿用面板的纵向间距 */
.workspace-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

/* 增删工作区：条目自左滑入并撑开高度 / 收起高度并淡出，相邻条目随之平滑让位 */
.ws-item-enter-active,
.ws-item-leave-active {
  overflow: hidden;
  transition:
    max-height var(--motion-base) var(--ease-out),
    padding var(--motion-base) var(--ease-out),
    opacity var(--motion-base) var(--ease-out),
    transform var(--motion-base) var(--ease-out);
}

.ws-item-enter-from,
.ws-item-leave-to {
  max-height: 0;
  padding-top: 0;
  padding-bottom: 0;
  opacity: 0;
  transform: translateX(-10px);
}

.ws-item-enter-to,
.ws-item-leave-from {
  max-height: 40px;
}

.workspace-global {
  font-weight: 500;
}

.workspace-icon {
  flex-shrink: 0;
  font-size: 14px;
}

.workspace-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/*
 * 工作区配色记号：与标签页底色同色相，用于在标签栏里对应工作区。
 *
 * 绝对定位叠在删除按钮的位置上（该按钮常驻文档流、仅靠 opacity 显隐），
 * 这样圆点不额外占宽，悬停时两者交替淡入淡出且不发生布局跳动。
 */
.workspace-dot {
  position: absolute;
  right: 8px;
  top: 50%;
  width: 8px;
  height: 8px;
  margin-top: -4px;
  border-radius: 50%;
  pointer-events: none;
  transition: opacity 0.15s ease;
}

.workspace-item:hover .workspace-dot {
  opacity: 0;
}

.workspace-remove-btn {
  flex-shrink: 0;
  width: 18px !important;
  height: 18px !important;
  padding: 0 !important;
  border: none !important;
  background: transparent !important;
  color: var(--color-text-secondary) !important;
  opacity: 0;
  transition: opacity 0.15s ease;
  font-size: 10px !important;
}

.workspace-item:hover .workspace-remove-btn {
  opacity: 0.7;
}

.workspace-remove-btn:hover {
  opacity: 1 !important;
  background: rgba(0,0,0,0.1) !important;
}

.workspace-add {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 8px;
  border-radius: var(--radius-md);
  cursor: pointer;
  font-size: 13px;
  color: var(--color-text-secondary);
  transition: all 0.15s ease;
  border: 1px dashed var(--color-border);
  margin-top: 2px;
}

.workspace-add:hover {
  border-color: var(--color-accent);
  color: var(--color-accent);
  background: rgba(99, 102, 241, 0.05);
}

/* ===== 侧边栏 ===== */
.sidebar {
  width: var(--sidebar-width);
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  /* 停靠面板与中列之间只用一条分隔线，不投影：投影会压在工具栏、标签页栏和状态栏上 */
  border-right: 1px solid var(--color-border);
  background: var(--glass-bg);
  backdrop-filter: var(--glass-blur);
  -webkit-backdrop-filter: var(--glass-blur);
  transition: width 0.3s cubic-bezier(0.4, 0, 0.2, 1);
  overflow: hidden;
  position: relative;
}

.sidebar.collapsed {
  width: 56px;
}

/* 拖动调节条期间关闭宽度过渡：否则面板会滞后于指针 0.3s，拖起来发黏 */
.app-shell.is-resizing .sidebar,
.app-shell.is-resizing .detail-dock {
  transition: none;
}

.app-shell.is-resizing {
  cursor: col-resize;
  user-select: none;
}

.sidebar-header {
  display: flex;
  align-items: center;
  padding: 0 14px;
  height: var(--header-height);
  border-bottom: 1px solid var(--glass-border);
  flex-shrink: 0;
  overflow: hidden;
}

.sidebar-header.collapsed {
  justify-content: center;
  padding: 0;
}

.logo {
  display: flex;
  align-items: center;
  gap: 10px;
  font-size: 18px;
  font-weight: 700;
  color: var(--color-text-primary);
  margin: 0;
  letter-spacing: -0.5px;
  white-space: nowrap;
  overflow: hidden;
}

.logo-icon {
  font-size: 26px;
  color: var(--color-accent);
  filter: drop-shadow(0 2px 4px rgba(99, 102, 241, 0.3));
  flex-shrink: 0;
}

.logo-text {
  opacity: 1;
  transition: opacity 0.2s ease;
  overflow: hidden;
}

.sidebar.collapsed .logo-text {
  opacity: 0;
  width: 0;
  pointer-events: none;
}

/* 标签区：标签面板与折叠标签图标列叠在这一块里，媒体库面板排在它上面 */
.sidebar-body {
  flex: 1;
  min-width: 0;
  min-height: 0;
  position: relative;
  display: flex;
  flex-direction: column;
}

.sidebar-content {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overflow-x: hidden;
  /* 折叠时内容淡出 */
  transition: opacity 0.2s ease;
}

.sidebar.collapsed .sidebar-content {
  opacity: 0;
  pointer-events: none;
}

/* 折叠标签图标列表：相对 .sidebar-body 定位，只盖标签区 */
.sidebar-collapsed-tags {
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  overflow-y: auto;
  overflow-x: hidden;
  padding: 8px 4px;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 4px;
  opacity: 0;
  pointer-events: none;
  transition: opacity 0.2s ease;
}

.sidebar.collapsed .sidebar-collapsed-tags {
  opacity: 1;
  pointer-events: auto;
}

.collapsed-tag-item {
  width: 36px;
  height: 36px;
  border-radius: 8px;
  /* 预占 2px 边框，避免选中态切换时尺寸变化导致竖向位移 */
  border: 2px solid transparent;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  flex-shrink: 0;
  box-sizing: border-box;
  transition: background-color 0.15s ease, box-shadow 0.15s ease, opacity 0.15s ease;
}

.collapsed-tag-item:hover {
  opacity: 0.85;
}

/* 维度不列取值，下面有选中的标签时只留外圈，比选中态轻一级（两者同时成立时让后面的选中态生效） */
.collapsed-tag-item.has-lit-inside {
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--tag-color, currentColor) 35%, transparent);
}

.collapsed-tag-item.selected {
  /* 在已有 2px 边框内侧叠 1px，等效"加粗"，但不改变盒模型 */
  box-shadow:
    inset 0 0 0 1px var(--tag-color, currentColor),
    0 0 0 2px color-mix(in srgb, var(--tag-color, currentColor) 20%, transparent);
}

/* 子标签视觉降级：透明度略低，仍与父标签同尺寸、同基线 */
.collapsed-tag-item.is-child {
  opacity: 0.78;
}

.collapsed-tag-item.is-child:hover,
.collapsed-tag-item.is-child.selected {
  opacity: 1;
}

.collapsed-tag-emoji {
  font-size: 18px;
  line-height: 1;
}

.collapsed-tag-dot {
  width: 12px;
  height: 12px;
  border-radius: 50%;
}

/* 移动设备适配 */
@media (max-width: 768px) {
  .sidebar {
    flex-direction: row;
    height: 60px;
    width: 100% !important;
    /* 横条形态只留全局样式里的底边线 */
    border-right: none;
  }

  .sidebar-content {
    flex: 1;
    overflow-x: auto;
    overflow-y: hidden;
  }

  /* 横条里折叠标签图标横排 */
  .sidebar-collapsed-tags {
    flex-direction: row;
    overflow-x: auto;
    overflow-y: hidden;
    padding: 4px 8px;
  }
}

/* ===== 主内容区 ===== */
.main-content {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  background: transparent;
}

/* ===== 工具栏 ===== */
.toolbar {
  height: var(--header-height);
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 16px;
  border-bottom: 1px solid var(--glass-border);
  background: var(--glass-bg);
  backdrop-filter: var(--glass-blur);
  -webkit-backdrop-filter: var(--glass-blur);
  flex-shrink: 0;
  overflow: hidden;
  gap: 8px;
  box-shadow: var(--shadow-sm);
}

/* 工具栏按钮样式优化 */
.toolbar :deep(.el-button) {
  border-radius: var(--radius-md);
  transition: all 0.2s cubic-bezier(0.4, 0, 0.2, 1);
}

.toolbar :deep(.el-button:hover) {
  transform: translateY(-1px);
  box-shadow: var(--shadow-md);
}

.toolbar :deep(.el-button--primary) {
  background: linear-gradient(135deg, var(--color-accent) 0%, var(--color-accent-hover) 100%);
  border: none;
  box-shadow: 0 4px 14px rgba(99, 102, 241, 0.4);
}

.toolbar :deep(.el-button--primary:hover) {
  box-shadow: 0 6px 20px rgba(99, 102, 241, 0.5);
  transform: translateY(-2px);
}

.toolbar-left,
.toolbar-right {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}

.toolbar-left {
  flex: 1;
  min-width: 0;
  overflow: hidden;
}

.toolbar-right {
  flex-wrap: nowrap;
  min-width: 0;
}

/* 排序按钮样式 */
.toolbar-right .el-dropdown {
  flex-shrink: 0;
}

.toolbar-right .el-button-group {
  flex-shrink: 0;
}

.sort-label {
  margin-left: 4px;
  font-size: 13px;
  white-space: nowrap;
}

/* 文件夹浏览模式按钮样式 */
.browse-mode-btn {
  background: var(--color-bg-tertiary) !important;
  border: 1px solid var(--color-border) !important;
  color: var(--color-text-secondary) !important;
  transition: all 0.2s ease !important;
}

.browse-mode-btn:hover {
  background: var(--color-bg-secondary) !important;
  border-color: var(--color-accent) !important;
  color: var(--color-accent) !important;
}

.browse-mode-btn.active {
  background: linear-gradient(135deg, var(--color-accent) 0%, var(--color-accent-hover) 100%) !important;
  border-color: var(--color-accent) !important;
  color: white !important;
  box-shadow: 0 4px 14px rgba(99, 102, 241, 0.4);
}

.browse-mode-btn.active:hover {
  box-shadow: 0 6px 20px rgba(99, 102, 241, 0.5);
  transform: translateY(-2px);
}

/* 视图模式按钮组样式 */
.view-mode-group {
  display: flex;
  flex-shrink: 0;
}

.view-mode-group :deep(.el-button) {
  background: var(--color-bg-tertiary);
  border: 1px solid var(--color-border);
  color: var(--color-text-secondary);
  margin: 0 !important;
  border-radius: 0 !important;
  transition: all 0.2s ease;
}

.view-mode-group :deep(.el-button:first-child) {
  border-top-left-radius: var(--radius-md) !important;
  border-bottom-left-radius: var(--radius-md) !important;
}

.view-mode-group :deep(.el-button:last-child) {
  border-top-right-radius: var(--radius-md) !important;
  border-bottom-right-radius: var(--radius-md) !important;
}

.view-mode-group :deep(.el-button:hover) {
  background: var(--color-bg-secondary);
  border-color: var(--color-accent);
  color: var(--color-accent);
  z-index: 1;
}

.view-mode-group :deep(.el-button.active) {
  background: linear-gradient(135deg, var(--color-accent) 0%, var(--color-accent-hover) 100%);
  border-color: var(--color-accent);
  color: white;
  z-index: 2;
  box-shadow: 0 4px 14px rgba(99, 102, 241, 0.4);
}

.view-mode-group :deep(.el-button.active:hover) {
  box-shadow: 0 6px 20px rgba(99, 102, 241, 0.5);
  transform: translateY(-2px);
}

/* 按压反馈：按下瞬间回落并轻微收缩，松开后回到悬停的上浮态 */
.toolbar :deep(.el-button:active),
.view-mode-group :deep(.el-button.active:active) {
  transform: translateY(0) scale(0.96);
  transition-duration: 60ms;
}

/* 卡片大小面板（UI-03-08）：弹层虽 teleport 到 body，面板元素仍来自本模板、带 scoped 属性；
   el-slider 内部元素需用 :deep */
.size-slider-btn.active {
  border-color: var(--color-accent);
  color: var(--color-accent);
  background: var(--color-accent-light);
}

.size-slider-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.size-slider-head {
  display: flex;
  align-items: center;
  gap: 6px;
  min-height: 24px;
}

.size-slider-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-primary);
}

.size-slider-value {
  margin-left: auto;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  color: var(--color-text-secondary);
  white-space: nowrap;
}

.size-slider-value small {
  margin-left: 2px;
  font-size: 11px;
  color: var(--color-text-tertiary);
}

.size-slider-track {
  display: flex;
  align-items: center;
  gap: 6px;
}

.size-slider-track :deep(.el-slider) {
  flex: 1;
  min-width: 0;
  --el-slider-main-bg-color: var(--color-accent);
  --el-slider-runway-bg-color: var(--color-bg-tertiary);
  --el-slider-height: 4px;
  --el-slider-button-size: 14px;
  --el-slider-button-wrapper-size: 28px;
  --el-slider-button-wrapper-offset: -12px;
}

.size-slider-icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  width: 24px;
  height: 24px;
  padding: 0;
  border: none;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--color-text-tertiary);
  cursor: pointer;
  transition: color var(--motion-fast) var(--ease-standard), background-color var(--motion-fast) var(--ease-standard);
}

.size-slider-icon-btn:hover:not(:disabled) {
  color: var(--color-accent);
  background: var(--color-accent-light);
}

.size-slider-icon-btn:disabled {
  opacity: 0.4;
  cursor: default;
}

.size-presets {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 2px;
  padding: 2px;
  border-radius: var(--radius-sm);
  background: var(--color-bg-tertiary);
}

.size-preset {
  height: 26px;
  padding: 0;
  border: none;
  border-radius: 4px;
  background: transparent;
  font-size: 12px;
  color: var(--color-text-secondary);
  cursor: pointer;
  transition: color var(--motion-fast) var(--ease-standard), background-color var(--motion-fast) var(--ease-standard);
}

.size-preset:hover {
  color: var(--color-text-primary);
  background: var(--color-bg-hover);
}

.size-preset.active {
  background: var(--color-bg-primary);
  color: var(--color-accent);
  font-weight: 600;
  box-shadow: var(--shadow-sm);
}

.size-preset:focus-visible,
.size-slider-icon-btn:focus-visible {
  outline: 2px solid var(--color-accent);
  outline-offset: 1px;
}

/* ===== 内容区 ===== */
.content-area {
  flex: 1;
  min-height: 0;
  overflow: hidden;
  position: relative;
}

/* ===== 底部状态栏 ===== */
.status-bar {
  height: 36px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: nowrap;
  padding: 0 16px;
  gap: 12px;
  border-top: 1px solid var(--color-border);
  background: var(--color-bg-secondary);
  flex-shrink: 0;
  font-size: 12px;
  color: var(--color-text-secondary);
  overflow: hidden;
}

.status-bar-left {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 1 1 0;
  min-width: 0;
  overflow: hidden;
}

.status-bar-right {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 0 1 auto;
  min-width: 0;
  max-width: 65%;
}

.file-count { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.loading-status { flex-shrink: 0; }

.status-text {
  display: flex;
  align-items: center;
  gap: 4px;
  white-space: nowrap;
}

.loading-icon {
  animation: rotate 1s linear infinite;
}

@keyframes rotate {
  from { transform: rotate(0deg); }
  to { transform: rotate(360deg); }
}

@media (max-width: 768px) {
  .status-bar {
    padding: 0 8px;
    font-size: 11px;
  }

}

.toolbar.compact { height: auto; min-height: var(--header-height); flex-wrap: wrap; padding: 8px 12px; }
.toolbar.compact .toolbar-left { flex-basis: 100%; overflow: visible; }
.toolbar.compact .toolbar-right { width: 100%; justify-content: flex-end; }
.query-error { padding: 8px 16px; background: var(--color-bg-tertiary); color: var(--color-text-primary); flex-shrink: 0; }

/* 查询提示栏：出现/消失时纵向展开/收起，文件区随之平滑让位而不是跳变 */
.bar-expand-enter-active,
.bar-expand-leave-active {
  overflow: hidden;
  transition:
    max-height var(--motion-base) var(--ease-out),
    padding var(--motion-base) var(--ease-out),
    opacity var(--motion-base) var(--ease-out);
}
.bar-expand-enter-from,
.bar-expand-leave-to { max-height: 0; padding-top: 0; padding-bottom: 0; opacity: 0; }
.bar-expand-enter-to,
.bar-expand-leave-from { max-height: 72px; }

/* ===== 详情停靠容器（UI-09 文件详情栏 + UI-12-02 详情宽度调节条） =====
 * 宽度写在容器上而不是依赖内部面板：DetailPanel 为异步组件，首次打开时
 * 面板尚未加载完成，容器也要先占好位，滑入过程才不会中途跳宽。 */
.detail-dock {
  display: flex;
  flex-shrink: 0;
  width: calc(var(--detail-panel-width) + 5px);
  min-height: 0;
  background: var(--color-bg-secondary);
  /* 双击调节条恢复默认宽度、键盘步进时平滑过渡；指针拖动期间由 .is-resizing 关闭 */
  transition: width var(--motion-base) var(--ease-standard);
}
.detail-dock :deep(.detail-panel.visible) { flex: 1 1 0; width: auto; min-width: 0; }

/* 进出场只做位移，中列宽度在整个过程中只变化一次：
 * - 进场：容器从第一帧起就占满最终宽度，中列一次性收窄，面板再滑入让出的空位；
 * - 退场：容器脱离布局浮在右缘，中列一次性展开，面板在其上方滑出。
 * 不能让中列宽度随动画逐帧变化：文件网格按列数定宽并整行居中，
 * 连续变宽会让网格每帧重新居中（左右漂移），换列的那一帧整行宽度突变（瞬移）。
 * 那一次换列由 BrowserView 用 FLIP 把卡片从原位置平滑移到新位置（utils/layoutFlip.ts，
 * 开合前由上面脚本里 detailShown 的同步 watch 通知）。 */
.detail-slide-enter-active {
  transition: transform var(--motion-slow) var(--ease-out), opacity var(--motion-base) var(--ease-out);
}
.detail-slide-leave-active {
  position: absolute;
  right: 0;
  top: 0;
  bottom: 0;
  z-index: 30;
  transition: transform var(--motion-base) var(--ease-in), opacity var(--motion-base) var(--ease-in);
}
.detail-slide-enter-from,
.detail-slide-leave-to {
  transform: translateX(100%);
  opacity: 0;
}

/* 抽屉形态：始终浮在中列之上，不参与布局。从工具栏下方开始（--toolbar-height 由工具栏的
 * ResizeObserver 实时更新，紧凑工具栏换成两行时跟着变），露出工具栏右端的详情显隐按钮与更多菜单；
 * 栏内没有关闭按钮，抽屉形态下收起靠这个按钮，或 Esc（焦点在文件区或详情栏里）、点文件区空白处清空选择。
 * 这条规则排在 .detail-slide-leave-active { top: 0 } 之后、同为单类选择器，抽屉形态下以它为准 */
@media (max-width: 1279px) {
  .detail-dock { position: absolute; right: 0; top: var(--toolbar-height, 0px); bottom: 0; z-index: 30; width: min(380px, 80vw); box-shadow: var(--shadow-xl); }
  .detail-slide-enter-from,
  .detail-slide-leave-to {
    /* 多移出 24px，让投影一并离开视口 */
    transform: translateX(calc(100% + 24px));
  }
}

.panel-resizer { width: 5px; flex-shrink: 0; cursor: col-resize; touch-action: none; background: transparent; transition: background-color var(--motion-fast) ease; }
.panel-resizer:hover, .panel-resizer:focus-visible { background: var(--color-accent); outline: none; }
@media (max-width: 1279px) { .detail-resizer { display: none; } }
</style>

<!-- 浏览模式下拉、卡片大小面板：teleport 到 body，需非 scoped 全局样式 -->
<style>
.size-slider-popover.el-popover.el-popper {
  padding: 12px 14px 14px;
}

.browse-mode-dropdown .el-dropdown-menu {
  padding: 6px !important;
}

.browse-mode-options {
  display: flex;
  flex-direction: row;
  gap: 6px;
}

.browse-mode-option {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  width: 72px;
  padding: 10px 6px;
  border: 1px solid transparent;
  border-radius: var(--radius-md, 8px);
  background: transparent;
  color: var(--color-text-secondary);
  cursor: pointer;
  transition: all 0.15s ease;
}

.browse-mode-option:hover {
  background: var(--color-bg-secondary);
  border-color: var(--color-accent);
  color: var(--color-accent);
}

.browse-mode-option.active {
  background: linear-gradient(135deg, var(--color-accent) 0%, var(--color-accent-hover) 100%);
  border-color: var(--color-accent);
  color: #fff;
}

.browse-mode-option-label {
  font-size: 11px;
  line-height: 1.2;
  white-space: nowrap;
}
</style>
