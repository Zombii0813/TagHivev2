<template>
  <div class="tag-panel">
    <TagDropBadge />
    <div class="panel-header">
      <h3>标签</h3>
      <div class="header-actions">
        <el-button
          :type="isManageMode ? 'warning' : 'default'"
          size="small"
          @click="toggleManageMode"
        >
          {{ isManageMode ? '完成' : '管理' }}
        </el-button>
        <!-- 媒体库视角不提供「新建」：取值从维度的右键菜单「新建取值」创建，维度在媒体库设置里添加 -->
        <el-button
          v-if="!isManageMode && !inLibrary"
          type="primary"
          size="small"
          :icon="Plus"
          @click="openCreateDialog"
        >
          新建
        </el-button>
      </div>
    </div>

    <!-- 标签检索 -->
    <div v-if="!isManageMode" class="tag-search">
      <el-input
        v-model="searchQuery"
        placeholder="搜索标签..."
        size="small"
        clearable
        :prefix-icon="Search"
      />
    </div>

    <!-- 标签层级过滤模式切换：含子标签 vs 仅本标签。
         媒体库视角下按取值筛选只在交叉筛选条里进行，标签树点击不筛选，这一行用不上 -->
    <div v-if="!isManageMode && fileStore.browseMode !== 'library'" class="tag-filter-mode">
      <el-radio-group
        :model-value="tagStore.tagFilterMode"
        size="small"
        @change="handleFilterModeChange"
      >
        <el-radio-button value="with-descendants" title="父标签匹配自身及所有子标签的文件">含子标签</el-radio-button>
        <el-radio-button value="self-only" title="父标签仅匹配直接打在自身的文件">仅本标签</el-radio-button>
      </el-radio-group>
      <el-button
        v-if="tagStore.hasSelection"
        type="primary"
        link
        size="small"
        :icon="Close"
        class="filter-clear-btn"
        @click="clearFilter"
      >
        清除过滤
      </el-button>
    </div>

    <!-- 管理模式提示 -->
    <div v-if="isManageMode" class="manage-hint">
      <div class="manage-hint-row">
        <span class="manage-hint-text">
          {{ manageScopedIds.length > 0
            ? `已选 ${manageScopedIds.length} 项`
            : '请选择标签' }}
        </span>
        <div class="manage-hint-actions">
          <el-button
            size="small"
            link
            type="primary"
            @click="toggleManageSelectAll"
          >
            {{ allManageSelected ? '取消全选' : '全选' }}
          </el-button>
          <el-button
            size="small"
            type="danger"
            :icon="Delete"
            :disabled="manageScopedIds.length === 0"
            @click="confirmBatchDeleteTags"
          >
            批量删除
          </el-button>
        </div>
      </div>
    </div>

    <div
      ref="tagListRef"
      class="tag-list"
      :class="{ 'manage-mode': isManageMode }"
      v-loading="tagStore.isLoading"
    >
      <template v-for="(node, index) in displayTagList" :key="node.tag.id">
        <div
          class="tag-item"
          :class="{
            selected: !isManageMode && isTagLit(node.tag.id),
            'selected-direct': !isManageMode && isTagLitDirect(node.tag.id),
            'manage-dragging': isManageMode && manageDragState.sourceId === node.tag.id,
            'manage-item': isManageMode,
            'can-tag-file': !isManageMode && !isFacetTag(node.tag),
            'manage-checked': isManageMode && manageSelectedIds.has(node.tag.id),
            'library-passive': !isManageMode && inLibrary && !clickTogglesRow(node),
          }"
          :style="{ ...getTagItemStyle(node.tag, index), paddingLeft: `${10 + node.depth * 16}px` }"
          :data-tag-id="node.tag.id"
          :title="rowHint(node)"
          @pointerdown="handleTagPointerDown(node.tag, $event)"
          @click="handleTagItemClick(node, $event)"
          @contextmenu.prevent="!isManageMode && handleContextMenu(node.tag, $event)"
        >
          <span
            v-if="isManageMode"
            class="manage-drag-handle"
            @pointerdown.stop="handleManagePointerDown(node.tag.id, $event)"
            @click.stop
          >⠿</span>
          <el-checkbox
            v-if="isManageMode"
            :model-value="manageSelectedIds.has(node.tag.id)"
            class="manage-checkbox"
            @change="toggleManageSelected(node.tag.id, $event)"
            @click.stop
          />
          <!-- 展开/折叠按钮（有子标签时显示）。管理模式下只有维度保留箭头：
               维度默认折叠，否则取值在管理模式里够不着。
               折叠着的维度里有选中的标签时，箭头用标签色填充，悬停提示写个数 -->
          <span
            v-if="node.children.length > 0 && (!isManageMode || isFacetTag(node.tag))"
            class="tag-expand-btn"
            :class="{ 'has-lit-inside': hiddenLitCounts.has(node.tag.id) }"
            :title="expandHint(node.tag)"
            @click.stop="toggleRowExpand(node.tag)"
          >
            <!-- 单个箭头按展开状态旋转，代替两个图标互相替换 -->
            <el-icon :size="10" class="tag-expand-icon" :class="{ expanded: isRowExpanded(node.tag) }">
              <ArrowRight />
            </el-icon>
          </span>
          <!-- 还没有取值的维度也留出箭头位置，与其他维度对齐（管理模式下维度同样保留箭头列） -->
          <span v-else-if="isFacetTag(node.tag) || (!isManageMode && node.depth > 0)" class="tag-child-indent"></span>
          <!-- 维度一律用统一的维度图标（维度颜色着色），不看标签自己设的图标，也不分人物或分类；
               取值与普通标签照旧显示自己的图标或色点 -->
          <FacetIcon v-if="isFacetTag(node.tag)" class="tag-facet-icon" :color="node.tag.color" :size="15" />
          <span v-else-if="node.tag.icon" class="tag-icon">{{ node.tag.icon }}</span>
          <span v-else class="tag-dot" :style="{ backgroundColor: node.tag.color }"></span>
          <span class="tag-name">{{ node.tag.name }}</span>
          <!-- 维度图标不分取值能否交叉，区别只写在徽标的悬停提示里 -->
          <span
            v-if="node.tag.facet_kind"
            class="facet-badge"
            :title="(node.tag.facet_kind === 'person' ? '人物维度：媒体库里用头像墙浏览' : '分类维度：媒体库里用封面拼图墙浏览')
              + (node.tag.facet_multi === false ? '；取值不可交叉，一个文件只有一个' : '；取值可交叉')"
          >维度</span>
          <span v-if="rowCount(node) !== null" class="tag-count">{{ rowCount(node) }}</span>
        </div>
      </template>
      <!-- 列表为空时的一行说明：检索无命中、媒体库还没有维度、工作区还没有标签 -->
      <div v-if="emptyHint" class="tag-list-empty">{{ emptyHint }}</div>
    </div>

    <!-- 新建标签对话框 -->
    <el-dialog
      v-model="showCreateDialog"
      title="新建标签"
      width="420px"
      append-to-body
      :modal-class="'tag-dialog-modal'"
      @open="emojiPickerVisible = false; removeEmojiPickerCloseHandler()"
    >
      <!-- 图标选择器（顶部居中） -->
      <div class="dialog-icon-section">
        <div
          ref="createIconBtnRef"
          class="dialog-icon-btn"
          :style="newTag.icon ? { borderColor: newTag.color, background: newTag.color + '18' } : { borderColor: newTag.color }"
          @click="toggleEmojiPicker('create')"
        >
          <span v-if="newTag.icon" class="dialog-icon-emoji">{{ newTag.icon }}</span>
          <span v-else class="dialog-icon-dot" :style="{ backgroundColor: newTag.color }"></span>
          <span class="dialog-icon-hint">点击选择图标</span>
        </div>
        <span v-if="newTag.icon" class="dialog-icon-clear" @click.stop="newTag.icon = ''">移除图标</span>
      </div>

      <el-form :model="newTag" label-position="top">
        <el-form-item label="颜色">
          <div class="color-picker-panel">
            <div class="color-preset-grid">
              <div
                v-for="c in PRESET_COLORS"
                :key="c"
                class="color-preset-swatch"
                :class="{ active: newTag.color === c }"
                :style="{ backgroundColor: c }"
                :title="c"
                @click="newTag.color = c"
              />
            </div>
            <div class="color-custom-row">
              <div class="color-custom-preview" :style="{ backgroundColor: newTag.color }" />
              <el-input
                v-model="newTag.color"
                placeholder="#409EFF"
                size="small"
                class="color-custom-input"
                @blur="validateColor(newTag, 'color')"
              />
            </div>
          </div>
        </el-form-item>
        <el-form-item label="名称">
          <el-input v-model="newTag.name" placeholder="输入标签名称" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input
            v-model="newTag.description"
            type="textarea"
            placeholder="可选描述"
          />
        </el-form-item>
        <!-- 媒体库视角下只能在本库的维度下新建取值：不提供「无（顶级标签）」，也不能清空 -->
        <el-form-item :label="inLibrary ? '所属维度' : '父标签'">
          <el-select
            v-model="newTag.parentId"
            :placeholder="inLibrary ? '选择一个维度' : '无（顶级标签）'"
            :clearable="!inLibrary"
            style="width:100%"
          >
            <el-option v-if="!inLibrary" :value="null" label="无（顶级标签）" />
            <el-option
              v-for="t in createParentOptions"
              :key="t.id"
              :value="t.id"
              :label="t.name"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showCreateDialog = false">取消</el-button>
        <el-button type="primary" @click="createTag">确定</el-button>
      </template>
    </el-dialog>

    <!-- 标签右键菜单 -->
    <el-popover
      :visible="contextMenuVisible"
      :virtual-ref="contextMenuTrigger"
      virtual-triggering
      trigger="contextmenu"
      placement="bottom-start"
      :width="156"
      popper-class="context-menu-popover"
      @update:visible="onContextMenuVisibleChange"
    >
      <div class="context-menu">
        <!-- 维度下只有一层取值：取值下面不能再建子标签；维度上「创建子标签」就是新建取值 -->
        <div v-if="!selectedIsValue" class="context-menu-item" @click="createChildTag">
          <el-icon><Plus /></el-icon>
          <span>{{ isFacetTag(selectedTag) ? '新建取值' : '创建子标签' }}</span>
        </div>
        <div class="context-menu-item" @click="editTag">
          <el-icon><Edit /></el-icon>
          <span>编辑标签</span>
        </div>
        <!-- 浏览维度只能是顶级标签：媒体库按它的直接子标签（取值）来逛。
             新设的维度一律建成分类，不再让用户在人物与分类之间选；已有的人物维度照旧保留 -->
        <template v-if="selectedTag && selectedTag.parent_id == null">
          <div class="context-menu-divider" />
          <div v-if="!selectedTag.facet_kind" class="context-menu-item" @click="setFacetKind('category')">
            <el-icon><Files /></el-icon>
            <span>设为浏览维度</span>
          </div>
          <div v-else class="context-menu-item" @click="setFacetKind(null)">
            <el-icon><CircleClose /></el-icon>
            <span>取消浏览维度</span>
          </div>
          <div class="context-menu-divider" />
        </template>
        <div class="context-menu-item delete" @click="confirmDeleteTag">
          <el-icon><Delete /></el-icon>
          <span>删除标签</span>
        </div>
      </div>
    </el-popover>

    <!-- 编辑标签对话框 -->
    <el-dialog
      v-model="showEditDialog"
      title="编辑标签"
      width="420px"
      append-to-body
      :modal-class="'tag-dialog-modal'"
      @open="emojiPickerVisible = false; removeEmojiPickerCloseHandler()"
    >
      <!-- 图标选择器（顶部居中）。浏览维度不选图标：标签树里维度一律显示统一的维度图标，
           选了 emoji 也不会显示，所以这里只展示那个图标，不可点 -->
      <div class="dialog-icon-section">
        <div
          v-if="editingIsFacet"
          class="dialog-icon-btn facet-locked"
          :style="{ borderColor: editingTag.color }"
          title="浏览维度统一使用维度图标，不能单独设置"
        >
          <FacetIcon :color="editingTag.color" :size="28" />
          <span class="dialog-icon-hint">维度统一图标</span>
        </div>
        <template v-else>
          <div
            ref="editIconBtnRef"
            class="dialog-icon-btn"
            :style="editingTag.icon ? { borderColor: editingTag.color, background: editingTag.color + '18' } : { borderColor: editingTag.color }"
            @click="toggleEmojiPicker('edit')"
          >
            <span v-if="editingTag.icon" class="dialog-icon-emoji">{{ editingTag.icon }}</span>
            <span v-else class="dialog-icon-dot" :style="{ backgroundColor: editingTag.color }"></span>
            <span class="dialog-icon-hint">点击选择图标</span>
          </div>
          <span v-if="editingTag.icon" class="dialog-icon-clear" @click.stop="editingTag.icon = ''">移除图标</span>
        </template>
      </div>

      <el-form :model="editingTag" label-position="top">
        <el-form-item label="颜色">
          <div class="color-picker-panel">
            <div class="color-preset-grid">
              <div
                v-for="c in PRESET_COLORS"
                :key="c"
                class="color-preset-swatch"
                :class="{ active: editingTag.color === c }"
                :style="{ backgroundColor: c }"
                :title="c"
                @click="editingTag.color = c"
              />
            </div>
            <div class="color-custom-row">
              <div class="color-custom-preview" :style="{ backgroundColor: editingTag.color }" />
              <el-input
                v-model="editingTag.color"
                placeholder="#409EFF"
                size="small"
                class="color-custom-input"
                @blur="validateColor(editingTag, 'color')"
              />
            </div>
          </div>
        </el-form-item>
        <el-form-item label="名称">
          <el-input v-model="editingTag.name" placeholder="输入标签名称" />
        </el-form-item>
        <el-form-item label="描述">
          <el-input
            v-model="editingTag.description"
            type="textarea"
            placeholder="可选描述"
          />
        </el-form-item>
        <el-form-item label="父标签">
          <el-select v-model="editingTag.parent_id" placeholder="无（顶级标签）" clearable style="width:100%">
            <el-option :value="null" label="无（顶级标签）" />
            <el-option
              v-for="t in editParentOptions"
              :key="t.id"
              :value="t.id"
              :label="t.name"
            />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="showEditDialog = false">取消</el-button>
        <el-button type="primary" @click="saveTagEdit">确定</el-button>
      </template>
    </el-dialog>

    <!-- Emoji 选择器弹出层 -->
    <teleport to="body">
      <div
        v-if="emojiPickerVisible"
        class="emoji-picker-popup"
        :style="emojiPickerStyle"
        @click.stop
      >
          <div class="emoji-picker-tabs">
            <span
              v-for="cat in emojiCategories"
              :key="cat.name"
              class="emoji-picker-tab"
              :class="{ active: activeEmojiCategory === cat.name }"
              :title="cat.label"
              @click="activeEmojiCategory = cat.name"
            >{{ cat.icon }}</span>
          </div>
          <div class="emoji-picker-grid">
            <span
              v-for="e in currentCategoryEmojis"
              :key="e"
              class="emoji-picker-item"
              :class="{ active: currentIcon === e }"
              @click="selectEmoji(e)"
            >{{ e }}</span>
          </div>
      </div>
    </teleport>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted, watch, nextTick } from 'vue'
import { Plus, Close, Edit, Delete, ArrowRight, Search, Files, CircleClose } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { countDescendants, flattenTree, isBelowFacet, isFacetTag, useTagStore } from '../stores/tags'
import type { TagTreeNode } from '../stores/tags'
import { useVisibleTagTree } from '../composables/useVisibleTagTree'
import { useFileStore } from '../stores/files'
import { useAppStore } from '../stores/app'
import { useLibraryStore } from '../stores/library'
import { isTagLitInLibrary } from '../stores/browserTabs'
import type { FacetKind, Tag } from '../types'
import { useTagDrag } from '../utils/drag'
import TagDropBadge from '../components/TagDropBadge.vue'
import { pickDistinctColor, PRESET_COLORS } from '../utils/color'
import FacetIcon from '../components/library/FacetIcon.vue'

const tagStore = useTagStore()
const fileStore = useFileStore()
const appStore = useAppStore()
const libraryStore = useLibraryStore()

// 面板列的是「可见标签树」：工作区视角（含全局视图）是去掉浏览维度及其取值的标签树，
// 媒体库视角只有当前库的维度与它们下面的取值。
// 列表、检索、管理模式的全选与拖拽排序、新建与编辑弹窗的父标签选项都以它为准；
// tagStore 里的标签始终是完整的
const { inLibrary, libraryFacets, visibleTree, visibleTagIds } = useVisibleTagTree()

// 标签名在「同一个父标签下」唯一，不同父标签下可以同名（如导演与演员下各有一个周星驰）
const SIBLING_CONFLICT = '同级已存在同名标签'

/**
 * 标签行是否高亮。
 *
 * 媒体库里高亮的是当前标签页在库里的位置：正在看的取值、附加条件、
 * 停在取值墙上时的那个维度（只作指示，点标签树不改变位置）；其余模式下是标签面板的多选过滤。
 *
 * @param tagId 标签 id
 * @returns 是否高亮
 */
function isTagLit(tagId: number): boolean {
  if (fileStore.browseMode !== 'library') return tagStore.isTagActive(tagId)
  return isTagLitInLibrary(fileStore.activeTab.library, tagId)
}

/**
 * 标签行是否为「直接选中」：媒体库里点亮的是标签页当前在库里的位置与附加条件（只作指示），
 * 一律按直接选中画；其余模式下是标签面板里直接点选的
 */
function isTagLitDirect(tagId: number): boolean {
  return fileStore.browseMode === 'library' ? isTagLit(tagId) : tagStore.selectedTagIds.has(tagId)
}

/**
 * 标签行右侧的文件数。
 *
 * 工作区视角是标签自己的关联数。媒体库视角只算这个库里的条目：标签树里的 file_count 是全部工作区、
 * 全部类型的关联数，会把库没有收录的类型与范围外的文件算进去，所以取值行改用整库计数
 * （后端按库的范围与收录类型算，含取值的后代）；维度行与取值下面的深层标签没有对应的库内计数，不显示；
 * 整库计数还没取到时也不显示，不退回全局的数。
 *
 * @param node 这一行的节点
 * @returns 要显示的数；不显示时为 null
 */
function rowCount(node: TagTreeNode): number | null {
  if (!inLibrary.value) return node.tag.file_count
  const facetId = node.tag.parent_id
  const facet = facetId != null ? tagStore.tagMap.get(facetId) : undefined
  if (!facet || !isFacetTag(facet)) return null
  const overview = libraryStore.overviewOf(fileStore.currentLibrary?.id)
  if (!overview) return null
  return overview.facets[facet.id]?.[node.tag.id] ?? 0
}

function validateColor(obj: Record<string, any>, key: string) {
  const val: string = (obj[key] || '').trim()
  if (!val) { obj[key] = '#409EFF'; return }
  // 补全 # 前缀
  const normalized = val.startsWith('#') ? val : '#' + val
  if (/^#([0-9A-Fa-f]{3}|[0-9A-Fa-f]{6})$/.test(normalized)) {
    obj[key] = normalized.toUpperCase()
  } else {
    obj[key] = '#409EFF'
  }
}

const showCreateDialog = ref(false)
const showEditDialog = ref(false)
const newTag = ref({
  name: '',
  color: '#409EFF',
  icon: '',
  description: '',
  parentId: null as number | null,
})

// 媒体库视角下的两句提示：当前库还没有维度时标签树的空状态；
// 新建时没选本库的维度（顶级标签在那里是全局普通标签，建完就不在面板里了）
const LIBRARY_NO_FACETS = '这个媒体库还没有浏览维度，可以在媒体库设置里添加'
const LIBRARY_PARENT_REQUIRED = '媒体库里只能在本库的维度下新建取值；新建维度请到媒体库设置里添加'

/**
 * 点「新建」：打开新建对话框，挑一个与现有标签不撞色的默认颜色，提升区分度。
 *
 * 「新建」按钮只在工作区视角出现，默认建顶级标签；媒体库视角下新建取值走维度的右键菜单
 * （见 createChildTag）。
 */
function openCreateDialog() {
  const used = tagStore.tags.map(t => t.color).filter((c): c is string => !!c)
  newTag.value = {
    name: '',
    color: pickDistinctColor(used, PRESET_COLORS),
    icon: '',
    description: '',
    parentId: null,
  }
  showCreateDialog.value = true
}

const editingTag = ref<Tag & { description?: string }>({
  id: 0,
  name: '',
  color: '#409EFF',
  icon: '',
  description: '',
  parent_id: null,
  created_at: '',
  file_count: 0,
})
/** 正在编辑的是浏览维度：图标区只展示统一的维度图标，不提供 emoji 选择 */
const editingIsFacet = computed(() => isFacetTag(editingTag.value))

// Emoji 选择器状态
const emojiPickerVisible = ref(false)
const emojiPickerTarget = ref<'create' | 'edit'>('create')
const emojiPickerStyle = ref<Record<string, string>>({})
const activeEmojiCategory = ref('smileys')
const createIconBtnRef = ref<HTMLElement | null>(null)
const editIconBtnRef = ref<HTMLElement | null>(null)

const currentIcon = computed(() =>
  emojiPickerTarget.value === 'create' ? newTag.value.icon : editingTag.value.icon
)

// 完整 emoji 数据（按分类）
const emojiCategories = [
  { name: 'smileys', label: '笑脸与情感', icon: '😀' },
  { name: 'people', label: '人物', icon: '👤' },
  { name: 'animals', label: '动物与自然', icon: '🐶' },
  { name: 'food', label: '食物与饮料', icon: '🍎' },
  { name: 'travel', label: '旅行与地点', icon: '✈️' },
  { name: 'activities', label: '活动', icon: '⚽' },
  { name: 'objects', label: '物品', icon: '💡' },
  { name: 'symbols', label: '符号', icon: '❤️' },
  { name: 'flags', label: '旗帜', icon: '🚩' },
]

const emojiData: Record<string, string[]> = {
  smileys: [
    '😀','😃','😄','😁','😆','😅','🤣','😂','🙂','🙃','🫠','😉','😊','😇','🥰','😍','🤩','😘','😗','☺️',
    '😚','😙','🥲','😋','😛','😜','🤪','😝','🤑','🤗','🤭','🫡','🤫','🤔','🫢','🤐','🥱','😤','😠','😡',
    '🤬','😈','👿','💀','☠️','💩','🤡','👹','👺','👻','👽','👾','🤖','😺','😸','😹','😻','😼','😽','🙀',
    '😿','😾','🙈','🙉','🙊','😱','😨','😰','😥','😢','😭','😓','😪','🥺','🫤','😔','😟','😞','😒','😕',
    '🫥','😣','😖','😩','😫','🤯','😤','😶','😑','😬','🙄','😯','😦','😧','😮','😲','🥸','🤥','🤫','😷',
    '🤒','🤕','🤢','🤮','🤧','🥵','🥶','🥴','😵','😵‍💫','🤠','🥳','🥸','😎','🤓','🧐',
  ],
  people: [
    '👋','🤚','🖐️','✋','🖖','🫱','🫲','🫳','🫴','👌','🤌','🤏','✌️','🤞','🫰','🤟','🤘','🤙','👈','👉',
    '👆','🖕','👇','☝️','🫵','👍','👎','✊','👊','🤛','🤜','👏','🙌','🫶','👐','🤲','🤝','🙏','✍️','💅',
    '🤳','💪','🦾','🦿','🦵','🦶','👂','🦻','👃','🫀','🫁','🧠','🦷','🦴','👀','👁️','👅','👄','🫦','💋',
    '👶','🧒','👦','👧','🧑','👱','👨','🧔','👩','🧓','👴','👵','🙍','🙎','🙅','🙆','💁','🙋','🧏','🙇',
    '🤦','🤷','👮','🕵️','💂','🥷','👷','🫅','🤴','👸','👰','🤵','🦸','🦹','🧙','🧝','🧛','🧟','🧞','🧜',
    '🧚','👼','🤰','🫄','🤱','🧑‍🍼','🎅','🤶','🧑‍🎄','🦊','🐱','🐶','🐺','🦝',
  ],
  animals: [
    '🐶','🐱','🐭','🐹','🐰','🦊','🐻','🐼','🐻‍❄️','🐨','🐯','🦁','🐮','🐷','🐽','🐸','🐵','🙈','🙉','🙊',
    '🐔','🐧','🐦','🐤','🦆','🦅','🦉','🦇','🐺','🐗','🐴','🦄','🐝','🪱','🐛','🦋','🐌','🐞','🐜','🪲',
    '🦟','🦗','🪳','🕷️','🦂','🐢','🐍','🦎','🦖','🦕','🐙','🦑','🦐','🦞','🦀','🐡','🐠','🐟','🐬','🐳',
    '🐋','🦈','🦭','🐊','🐅','🐆','��','🦍','🦧','🦣','🐘','🦛','🦏','🐪','🐫','🦒','🦘','🦬','🐃','🐂',
    '🐄','🫎','🫏','🐎','🐖','🐏','🐑','🦙','🐐','🦌','🐕','🐩','🦮','🐕‍🦺','🐈','🐈‍⬛','🪶','🐓','🦃',
    '🦤','🦚','🦜','🦢','🦩','🕊️','🐇','🦝','🦨','🦡','🦫','🦦','🦥','🐁','🐀','🐿️','🦔','🌵','🎄','🌲',
    '🌳','🌴','🪵','🌱','🌿','☘️','🍀','🎍','🎋','🍃','🍂','🍁','🍄','🐚','🪸','🌾','💐','🌷','🌹','🥀',
    '🌺','🌸','🌼','🌻','🌞','🌝','🌛','🌜','🌚','🌕','🌖','🌗','🌘','🌑','🌒','🌓','🌔','🌙','🌟','⭐',
    '🌠','🌌','☁️','⛅','🌤️','🌈','❄️','☃️','⛄','🌊','💧','🔥','🌪️','🌫️','🌬️',
  ],
  food: [
    '🍎','🍐','🍊','🍋','🍌','🍉','🍇','🍓','🫐','🍈','🍒','🍑','🥭','🍍','🥥','🥝','🍅','🍆','🥑','🫒',
    '🥦','🥬','🥒','🌶️','🫑','🥕','🧄','🧅','🥔','🍠','🫚','🥐','🥯','🍞','🥖','🥨','🧀','🥚','🍳','🧈',
    '🥞','🧇','🥓','🥩','🍗','🍖','🌭','🍔','🍟','🍕','🫓','🥪','🥙','🧆','🌮','🌯','🫔','🥗','🥘','🫕',
    '🥫','🍝','🍜','🍲','🍛','🍣','🍱','🥟','🦪','🍤','🍙','🍚','🍘','🍥','🥮','🍢','🧁','🍰','🎂','🍮',
    '🍭','🍬','🍫','🍿','🍩','🍪','🌰','🥜','🍯','🧃','🥤','🧋','☕','🍵','🫖','🍺','🍻','🥂','🍷','🫗',
    '🥃','🍸','🍹','🧉','🍾','🧊','🥄','🍴','🍽️','🥢','🫙','🧂',
  ],
  travel: [
    '🌍','🌎','🌏','🌐','🗺️','🧭','🏔️','⛰️','🌋','🗻','🏕️','🏖️','🏜️','🏝️','🏞️','🏟️','🏛️','🏗️','🧱','🏘️',
    '🏚️','🏠','🏡','🏢','🏣','🏤','🏥','🏦','🏨','🏩','🏪','🏫','🏬','🏭','🏯','🏰','💒','🗼','🗽','⛪',
    '🕌','🛕','🕍','⛩️','🕋','⛲','⛺','🏕️','🌁','🌃','🏙️','🌄','🌅','🌆','🌇','🌉','♨️','🎠','🎡','🎢',
    '💈','🎪','🚂','🚃','🚄','🚅','🚆','🚇','🚈','🚉','🚊','🚝','🚞','🚋','🚌','🚍','🚎','🚐','🚑','🚒',
    '🚓','🚔','🚕','🚖','🚗','🚘','🚙','🛻','🚚','🚛','🚜','🏎️','🏍️','🛵','🛺','🚲','🛴','🛹','🛼','🚏',
    '🛣️','🛤️','⛽','🚧','⚓','🛟','⛵','🚤','🛥️','🛳️','⛴️','🚢','✈️','🛩️','🛫','🛬','🪂','💺','🚁','🚟',
    '🚠','🚡','🛰️','🚀','🛸','🪐','🌠','🌌','🌙','⭐','🌟','💫','✨','⚡','🌈','☀️','🌤️','⛅','🌥️','☁️',
  ],
  activities: [
    '⚽','🏀','🏈','⚾','🥎','🎾','🏐','🏉','🥏','🎱','🏓','🏸','🏒','🥍','🏑','🏏','🪃','🥅','⛳','🪁',
    '🛝','🏹','🎣','🤿','🥊','🥋','🎽','🛹','🛼','🛷','⛸️','🥌','🎿','⛷️','🏂','🪂','🏋️','🤸','⛹️','🤺',
    '🤾','🏌️','🏇','🧘','🏄','🏊','🤽','🚣','🧗','🚵','🚴','🏆','🥇','🥈','🥉','🏅','🎖️','🏵️','🎗️','🎫',
    '🎟️','🎪','🤹','🎭','🩰','🎨','🎬','🎤','🎧','🎼','🎵','🎶','🥁','🪘','🎷','🎺','🎸','🪕','🎻','🪗',
    '🎹','🪈','🎲','♟️','🎯','🎳','🎮','🕹️','🎰','🧩','🧸','🪆','♠️','♥️','♦️','♣️','🃏','🀄','🎴',
  ],
  objects: [
    '⌚','📱','📲','💻','⌨️','🖥️','🖨️','🖱️','🖲️','💽','💾','💿','📀','📷','📸','📹','🎥','📽️','🎞️','📞',
    '☎️','📟','📠','📺','📻','🎙️','🎚️','🎛️','🧭','⏱️','⏲️','⏰','🕰️','⌛','⏳','📡','🔋','🪫','🔌','💡',
    '🔦','🕯️','🪔','🧯','🛢️','💸','💵','💴','💶','💷','🪙','💰','💳','💎','⚖️','🦯','🔧','🪛','🔨','⚒️',
    '🛠️','⛏️','🪚','🔩','🪤','🧱','⛓️','🧲','🔫','💣','🧨','🪓','🔪','🗡️','⚔️','🛡️','🪬','🔬','🔭','📡',
    '💉','🩸','💊','🩹','🩼','🩺','🩻','🚪','🛗','🪞','🪟','🛏️','🛋️','🪑','🚽','🪠','🚿','🛁','🪤','🧴',
    '🧷','🧹','🧺','🧻','🪣','🧼','🫧','🪥','🧽','🧯','🛒','🚬','⚰️','🪦','⚱️','🧿','🪬','🗺️','🧭','💈',
    '⚗️','🔭','🔬','🪬','🧲','🪝','🧲','💡','🔦','📦','📫','📪','📬','📭','📮','🗳️','✏️','✒️','🖋️','🖊️',
    '📝','📁','📂','🗂️','📅','📆','🗒️','🗓️','📇','📈','📉','📊','📋','📌','📍','🗺️','📎','🖇️','📏','📐',
    '✂️','🗃️','🗄️','🗑️','🔒','🔓','🔏','🔐','🔑','🗝️','🔨','🪓','⛏️','🔧','🪛','🔩','⚙️','🗜️','🔗','⛓️',
    '🧰','🪤','🪜','🧱','🔮','🧿','🪬','🧸','📿','💎','🔮','📚','📖','📰','🗞️','📓','📔','📒','📕','📗',
    '📘','📙','📜','📄','📃','📑','🗒️','📊','📈','📉',
  ],
  symbols: [
    '❤️','🧡','💛','💚','💙','💜','🖤','🤍','🤎','💔','❤️‍🔥','❤️‍🩹','❣️','💕','💞','💓','💗','💖','💘','💝',
    '💟','☮️','✝️','☪️','🕉️','✡️','🔯','🪯','☯️','☦️','🛐','⛎','♈','♉','♊','♋','♌','♍','♎','♏','♐',
    '♑','♒','♓','🆔','⚛️','🉑','☢️','☣️','📴','📳','🈶','🈚','🈸','🈺','🈷️','✴️','🆚','💮','🉐','㊙️','㊗️',
    '🈴','🈵','🈹','🈲','🅰️','🅱️','🆎','🆑','🅾️','🆘','❌','⭕','🛑','⛔','📛','🚫','💯','💢','♨️','🔰',
    '✅','☑️','✔️','❎','🔱','⚜️','🔰','♻️','🈯','💹','❇️','✳️','❎','🌐','💠','Ⓜ️','🌀','💤','🏧','🚾',
    '♿','🅿️','🛗','🈳','🈹','🚰','🚹','🚺','🚻','🚼','🚽','⚠️','🔞','📵','🚯','🚱','🚳','📵','🔕','🔇',
    '🔈','🔉','🔊','📢','📣','🔔','🔕','🎵','🎶','⁉️','🔅','🔆','📶','🛜','📳','📴','♾️','✖️','➕','➖','➗',
    '🟰','♾️','‼️','⁉️','❓','❔','❗','❕','〰️','💱','💲','⚕️','♻️','⚜️','🔱','📛','🔰','⭕','✅','☑️','✔️',
    '🔲','🔳','▪️','▫️','◾','◽','◼️','◻️','⬛','⬜','🟥','🟧','🟨','🟩','🟦','🟪','🟫','🔶','🔷','🔸',
    '🔹','🔺','🔻','💠','🔘','🔲','🔳','🏁','🚩','🎌','🏴','🏳️',
  ],
  flags: [
    '🏁','🚩','🎌','🏴','🏳️','🏳️‍🌈','🏳️‍⚧️','🏴‍☠️','🇦🇨','🇦🇩','🇦🇪','🇦🇫','🇦🇬','🇦🇮','🇦🇱','🇦🇲','🇦🇴','🇦🇶',
    '🇦🇷','🇦🇸','🇦🇹','🇦🇺','🇦🇼','🇦🇽','🇦🇿','🇧🇦','🇧🇧','🇧🇩','🇧🇪','🇧🇫','🇧🇬','🇧🇭','🇧🇮','🇧🇯','🇧🇱','🇧🇲',
    '🇧🇳','🇧🇴','🇧🇶','🇧🇷','🇧🇸','🇧🇹','🇧🇻','🇧🇼','🇧🇾','🇧🇿','🇨🇦','🇨🇨','🇨🇩','🇨🇫','🇨🇬','🇨🇭','🇨🇮','🇨🇰',
    '🇨🇱','🇨🇲','🇨🇳','🇨🇴','🇨🇵','🇨🇷','🇨🇺','🇨🇻','🇨🇼','🇨🇽','🇨🇾','🇨🇿','🇩🇪','🇩🇬','🇩🇯','🇩🇰','🇩🇲','🇩🇴',
    '🇩🇿','🇪🇦','🇪🇨','🇪🇪','🇪🇬','🇪🇭','🇪🇷','🇪🇸','🇪🇹','🇪🇺','🇫🇮','🇫🇯','🇫🇰','🇫🇲','🇫🇴','🇫🇷','🇬🇦','🇬🇧',
    '🇬🇩','🇬🇪','🇬🇫','🇬🇬','🇬🇭','🇬🇮','🇬🇱','🇬🇲','🇬🇳','🇬🇵','🇬🇶','🇬🇷','🇬🇸','🇬🇹','🇬🇺','🇬🇼','🇬🇾','🇭🇰',
    '🇭🇲','🇭🇳','🇭🇷','🇭🇹','🇭🇺','🇮🇨','🇮🇩','🇮🇪','🇮🇱','🇮🇲','🇮🇳','🇮🇴','🇮🇶','🇮🇷','🇮🇸','🇮🇹','🇯🇪','🇯🇲',
    '🇯🇴','🇯🇵','🇰🇪','🇰🇬','🇰🇭','🇰🇮','🇰🇲','🇰🇳','🇰🇵','🇰🇷','🇰🇼','🇰🇾','🇰🇿','🇱🇦','🇱🇧','🇱🇨','🇱🇮','🇱🇰',
    '🇱🇷','🇱🇸','🇱🇹','🇱🇺','🇱🇻','🇱🇾','🇲🇦','🇲🇨','🇲🇩','🇲🇪','🇲🇫','🇲🇬','🇲🇭','🇲🇰','🇲🇱','🇲🇲','🇲🇳','🇲🇴',
    '🇲🇵','🇲🇶','🇲🇷','🇲🇸','🇲🇹','🇲🇺','🇲🇻','🇲🇼','🇲🇽','🇲🇾','🇲🇿','🇳🇦','🇳🇨','🇳🇪','🇳🇫','🇳🇬','🇳🇮','🇳🇱',
    '🇳🇴','🇳🇵','🇳🇷','🇳🇺','🇳🇿','🇴🇲','🇵🇦','🇵🇪','🇵🇫','🇵🇬','🇵🇭','🇵🇰','🇵🇱','🇵🇲','🇵🇳','🇵🇷','🇵🇸','🇵🇹',
    '🇵🇼','🇵🇾','🇶🇦','🇷🇪','🇷🇴','🇷🇸','🇷🇺','🇷🇼','🇸🇦','🇸🇧','🇸🇨','🇸🇩','🇸🇪','🇸🇬','🇸🇭','🇸🇮','🇸🇯','🇸🇰',
    '🇸🇱','🇸🇲','🇸🇳','🇸🇴','🇸🇷','🇸🇸','🇸🇹','🇸🇻','🇸🇽','🇸🇾','🇸🇿','🇹🇦','🇹🇨','🇹🇩','🇹🇫','🇹🇬','🇹🇭','🇹🇯',
    '🇹🇰','🇹🇱','🇹🇲','🇹🇳','🇹🇴','🇹🇷','🇹🇹','🇹🇻','🇹🇼','🇹🇿','🇺🇦','🇺🇬','🇺🇲','🇺🇳','🇺🇸','🇺🇾','🇺🇿','🇻🇦',
    '🇻🇨','🇻🇪','🇻🇬','🇻🇮','🇻🇳','🇻🇺','🇼🇫','🇼🇸','🇽🇰','🇾🇪','🇾🇹','🇿🇦','🇿🇲','🇿🇼',
  ],
}

const currentCategoryEmojis = computed(() => emojiData[activeEmojiCategory.value] || [])

let emojiPickerCloseHandler: ((e: MouseEvent) => void) | null = null

function removeEmojiPickerCloseHandler() {
  if (emojiPickerCloseHandler) {
    document.removeEventListener('click', emojiPickerCloseHandler, false)
    emojiPickerCloseHandler = null
  }
}

function toggleEmojiPicker(target: 'create' | 'edit') {
  if (emojiPickerVisible.value && emojiPickerTarget.value === target) {
    emojiPickerVisible.value = false
    removeEmojiPickerCloseHandler()
    return
  }
  emojiPickerTarget.value = target
  emojiPickerVisible.value = true

  nextTick(() => {
    const btnRef = target === 'create' ? createIconBtnRef.value : editIconBtnRef.value
    if (!btnRef) return
    const rect = btnRef.getBoundingClientRect()
    const pickerWidth = 320
    const pickerHeight = 280
    let left = rect.left + rect.width / 2 - pickerWidth / 2
    let top = rect.bottom + 8

    if (left < 8) left = 8
    if (left + pickerWidth > window.innerWidth - 8) left = window.innerWidth - pickerWidth - 8
    if (top + pickerHeight > window.innerHeight - 8) top = rect.top - pickerHeight - 8

    emojiPickerStyle.value = {
      position: 'fixed',
      left: `${left}px`,
      top: `${top}px`,
      width: `${pickerWidth}px`,
      zIndex: '9999',
    }

    // 注册 document click 以点击外部关闭（setTimeout 跳过当前触发的 click 事件）
    removeEmojiPickerCloseHandler()
    emojiPickerCloseHandler = () => {
      emojiPickerVisible.value = false
      removeEmojiPickerCloseHandler()
    }
    setTimeout(() => {
      document.addEventListener('click', emojiPickerCloseHandler!, false)
    }, 0)
  })
}

function selectEmoji(emoji: string) {
  if (emojiPickerTarget.value === 'create') {
    newTag.value.icon = newTag.value.icon === emoji ? '' : emoji
  } else {
    editingTag.value.icon = editingTag.value.icon === emoji ? '' : emoji
  }
  emojiPickerVisible.value = false
  removeEmojiPickerCloseHandler()
}

const contextMenuVisible = ref(false)
const contextMenuTrigger = ref<HTMLElement>()
const selectedTag = ref<Tag | null>(null)

/** 右键的标签在不在维度下面（取值，或历史数据里更深的标签）：这些标签下面不能再建子标签 */
const selectedIsValue = computed(() => isBelowFacet(selectedTag.value, tagStore.tagMap))

/**
 * 新建标签时可选的父标签。
 *
 * 媒体库视角下只有当前库的维度（新建的是取值），按库里的维度顺序；
 * 工作区视角下是工作区看得到的标签，浏览维度及其取值都不在其中
 */
const createParentOptions = computed(() =>
  inLibrary.value
    ? libraryFacets.value
    : tagStore.workspaceTags.filter(t => t.id !== 0)
)

/**
 * 编辑标签时可选的父标签：不能是自己或自己的后代；维度下面的标签不能当父标签
 * （当前选中的除外：历史数据里挂在取值下面的标签，编辑时照样要显示原来的父标签）；
 * 带着子标签的标签不能挪到维度下面（那样维度下就不止一层了）；
 * 候选只在面板可见范围里找（当前的父标签照样保留）：工作区视角不含浏览维度及其取值，
 * 媒体库视角只有当前库的维度与取值
 */
const editParentOptions = computed(() => {
  const id = editingTag.value.id
  const descendants = new Set(tagStore.getDescendantIds(id))
  const hasChildren = descendants.size > 0
  return tagStore.tags.filter(t =>
    t.id !== id
    && !descendants.has(t.id)
    && (t.id === editingTag.value.parent_id || !isBelowFacet(t, tagStore.tagMap))
    && !(hasChildren && isFacetTag(t))
    && (t.id === editingTag.value.parent_id || visibleTagIds.value.has(t.id))
  )
})
const tagListRef = ref<HTMLElement | null>(null)

// 管理模式
const isManageMode = ref(false)
// 管理模式下批量选中的标签 id（与过滤态 selectedTagIds 完全独立，避免互相污染）
const manageSelectedIds = ref<Set<number>>(new Set())

/**
 * 管理模式下实际生效的选择：勾选的标签里仍在面板可见范围内的那些。
 * 计数、全选状态与批量删除都只认它，范围之外的标签不会被牵连删除
 * （工作区视角下浏览维度及其取值不在范围内，媒体库视角下别的库与各工作区的标签不在范围内）
 */
const manageScopedIds = computed(() =>
  [...manageSelectedIds.value].filter(id => visibleTagIds.value.has(id))
)

/** 可见范围内的标签是否已全部勾选（含收起的标签下面没有列出的那些） */
const allManageSelected = computed(() => {
  const total = visibleTagIds.value.size
  return total > 0 && manageScopedIds.value.length === total
})

// 视角或当前媒体库变了，面板列的是另一批标签：勾选的是上一个范围里的，不带过去。
// 同步执行，切换后立刻读到的就是清空后的选择
watch(
  () => (inLibrary.value ? `library:${fileStore.currentLibrary?.id ?? ''}` : 'workspace'),
  () => { manageSelectedIds.value = new Set() },
  { flush: 'sync' }
)

function toggleManageSelected(tagId: number, val: boolean | string | number) {
  const next = new Set(manageSelectedIds.value)
  if (val) next.add(tagId)
  else next.delete(tagId)
  manageSelectedIds.value = next
}

/**
 * 全选 / 取消全选：只针对面板可见范围内的标签，收起的标签下面没有列出的也算在内。
 * 工作区视角下不含浏览维度及其取值；媒体库视角下是当前库的维度与取值
 */
function toggleManageSelectAll() {
  if (allManageSelected.value) {
    manageSelectedIds.value = new Set()
  } else {
    manageSelectedIds.value = new Set(visibleTagIds.value)
  }
}

/**
 * 点一行：管理模式下（除拖拽柄）切换勾选；非管理模式交给 handleTagClick。
 *
 * @param node 这一行的节点
 * @param event 点击事件
 */
function handleTagItemClick(node: TagTreeNode, event: MouseEvent) {
  const tagId = node.tag.id
  if (isManageMode.value) {
    // 拖拽柄自身上的 click 已 stop，但拖拽抬手时浏览器派发的 click 仍会命中行——
    // 通过 didDragInManage 标志屏蔽，避免拖拽完成后误切勾选。
    if (didDragInManage) {
      didDragInManage = false
      return
    }
    const target = event.target as HTMLElement | null
    if (target?.closest('.manage-drag-handle')) return
    toggleManageSelected(tagId, !manageSelectedIds.value.has(tagId))
    return
  }
  if (!tagDrag.didDrag(tagId)) handleTagClick(node, event)
}

async function confirmBatchDeleteTags() {
  // 只删可见范围内的勾选项：工作区视角下浏览维度及其取值不在其中，
  // 媒体库视角下别的库与各工作区的标签不在其中
  const ids = [...manageScopedIds.value]
  if (!ids.length) return

  // 仅删除勾选项；未勾选的子标签 parent_id 升级到"最近的未被勾选祖先"，
  // 没有则升为顶级（null）。这样未勾选的标签不会被牵连删除。
  const toDelete = new Set<number>(ids)

  // 找最近的未被删除祖先：沿 parent 链向上，跳过所有在 toDelete 中的节点
  const findNearestSurvivingAncestor = (tagId: number): number | null => {
    let cur = tagStore.tags.find(t => t.id === tagId)
    while (cur?.parent_id) {
      if (!toDelete.has(cur.parent_id)) return cur.parent_id
      cur = tagStore.tags.find(t => t.id === cur!.parent_id)
    }
    return null
  }

  // 收集所有"父节点被删除但自身未被勾选"的标签 → 需升级 parent_id
  const reparentMap = new Map<number, number | null>()
  for (const tag of tagStore.tags) {
    if (toDelete.has(tag.id)) continue
    if (tag.parent_id != null && toDelete.has(tag.parent_id)) {
      reparentMap.set(tag.id, findNearestSurvivingAncestor(tag.id))
    }
  }

  // 全选会选中收起的标签（如媒体库里收起的维度）下面看不见的标签，删除前写明有多少个当前没有列出
  const shown = new Set(displayTagList.value.map(node => node.tag.id))
  const hidden = ids.filter(id => !shown.has(id)).length

  try {
    await ElMessageBox.confirm(
      (reparentMap.size > 0
        ? `将删除选中的 ${ids.length} 个标签。其下未勾选的 ${reparentMap.size} 个子标签将层级提升一层（不被删除）。`
        : `将删除选中的 ${ids.length} 个标签。`)
        + (hidden > 0 ? `选中的标签里有 ${hidden} 个在收起的标签下面，当前没有列出。` : ''),
      '批量删除标签',
      {
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        type: 'warning',
      }
    )
  } catch {
    return
  }

  let failed = 0
  try { notifyRenamed(await tagStore.deleteMany(ids, 'promote')) }
  catch (error) {
    failed = ids.length
    console.error(error)
    const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
    if (typeof detail === 'string') ElMessage.error(detail)
  }

  // 清理过滤态中残留的引用
  for (const id of ids) {
    if (tagStore.selectedTagIds.has(id)) tagStore.clearSelection()
  }
  manageSelectedIds.value = new Set()

  if (failed > 0) {
    ElMessage.warning(`已删除 ${ids.length - failed} 个，${failed} 个失败`)
  } else {
    ElMessage.success(`已删除 ${ids.length} 个标签`)
  }
}

// 标签检索
const searchQuery = ref('')
/** 是否正在按关键字检索（管理模式下没有检索） */
const isSearching = computed(() => !isManageMode.value && !!searchQuery.value.trim())

/**
 * 面板实际列出的行。以可见标签树（visibleTree）为准：
 * - 无关键字或管理模式：按折叠状态平铺可见树（工作区视角里没有浏览维度及其取值）
 * - 有关键字：保留命中节点 + 其祖先链 + 其整棵后代子树，强制展开（不修改 store 折叠状态），
 *   命中后用户能看到层级位置，并继续向下查看子分类；可见树之外的标签搜不出来
 */
const displayTagList = computed<TagTreeNode[]>(() => {
  const keyword = searchQuery.value.trim().toLowerCase()
  if (!keyword || isManageMode.value) {
    return flattenTree(visibleTree.value, tagStore.expandedTagIds)
  }

  const tree = visibleTree.value
  const visibleIds = new Set<number>()

  // 一次 DFS：直接命中的节点连同祖先链与整棵子树加入可见集
  const collectSubtree = (node: TagTreeNode) => {
    visibleIds.add(node.tag.id)
    for (const child of node.children) collectSubtree(child)
  }

  const walk = (nodes: TagTreeNode[], ancestors: number[]) => {
    for (const node of nodes) {
      if (node.tag.name.toLowerCase().includes(keyword)) {
        ancestors.forEach(id => visibleIds.add(id))
        collectSubtree(node)
      }
      walk(node.children, [...ancestors, node.tag.id])
    }
  }
  walk(tree, [])

  // 第二次按树的顺序产出扁平列表，仅保留 visibleIds 中的节点
  const result: TagTreeNode[] = []
  const flatten = (nodes: TagTreeNode[]) => {
    for (const node of nodes) {
      if (visibleIds.has(node.tag.id)) {
        result.push(node)
        flatten(node.children)
      }
    }
  }
  flatten(tree)
  return result
})

/**
 * 列表为空时的一行说明；不需要说明时为空串。
 *
 * 媒体库视角下当前库没有维度时指向媒体库设置（那里没有「新建」按钮，维度在设置里添加）；
 * 当前库未知（库清单还没到、库刚被删）时不写，等它就位。
 * 工作区视角下列表为空就是工作区看得到的标签一个都没有（浏览维度及其取值不算）。
 */
const emptyHint = computed(() => {
  if (tagStore.isLoading || displayTagList.value.length) return ''
  if (isSearching.value) return '没有匹配的标签'
  if (inLibrary.value) return fileStore.currentLibrary ? LIBRARY_NO_FACETS : ''
  return isManageMode.value ? '' : '还没有标签'
})

/**
 * 这一行的箭头是否画成展开。
 *
 * 检索时列表不看折叠状态，列出来的维度下面一定带着取值（自己命中带整棵子树，
 * 否则是命中取值的祖先），箭头跟着画成展开。
 *
 * @param tag 这一行的标签
 * @returns 画成展开时为真
 */
function isRowExpanded(tag: Tag): boolean {
  return tagStore.expandedTagIds.has(tag.id) || (isSearching.value && isFacetTag(tag))
}

/**
 * 点这一行的展开箭头。检索时维度是被强制展开的，点箭头不改记住的折叠状态。
 *
 * @param tag 这一行的标签
 */
function toggleRowExpand(tag: Tag) {
  if (isSearching.value && isFacetTag(tag)) return
  tagStore.toggleExpand(tag.id)
}

/**
 * 维度 id → 它下面亮着但当前没有列出来的标签数，用来给维度行的箭头上色；管理模式下不提示。
 *
 * 只在媒体库视角下有：工作区视角不列浏览维度。亮着的是标签页在库里的位置与附加条件。
 */
const hiddenLitCounts = computed(() => {
  const counts = new Map<number, number>()
  if (isManageMode.value || !inLibrary.value) return counts
  const shown = new Set(displayTagList.value.map(node => node.tag.id))
  for (const node of visibleTree.value) {
    if (!isFacetTag(node.tag) || !shown.has(node.tag.id)) continue
    const count = countDescendants(node, id => !shown.has(id) && isTagLit(id))
    if (count > 0) counts.set(node.tag.id, count)
  }
  return counts
})

/**
 * 媒体库视角下点这一行能否展开或收起它：只有带取值的维度行可以。
 *
 * 检索时维度是被强制展开的（点击不改变任何状态），这时也按不能点处理，
 * 光标、悬停提示与实际行为保持一致。
 *
 * @param node 这一行的节点
 * @returns 点击会展开或收起这一行时为真
 */
function clickTogglesRow(node: TagTreeNode): boolean {
  return inLibrary.value
    && !isSearching.value
    && isFacetTag(node.tag)
    && node.children.length > 0
}

/**
 * 标签行的悬停提示，只在媒体库视角下给：那里点标签树不改变文件浏览区，写明能做什么。
 *
 * 维度行点击展开或收起（检索时不行）、右键新建取值；取值行可以拖到媒体卡片上加给文件。
 * 按取值筛选文件在文件区里的交叉筛选条里进行。
 *
 * @param node 这一行的节点
 * @returns 提示文字；不需要提示时为 undefined
 */
function rowHint(node: TagTreeNode): string | undefined {
  if (isManageMode.value || !inLibrary.value) return undefined
  if (isFacetTag(node.tag)) {
    return clickTogglesRow(node)
      ? '点击展开或收起；右键可新建取值。按取值筛选文件请用文件区里的交叉筛选条'
      : '右键可新建取值'
  }
  return '可拖到媒体卡片上加给文件；右键编辑或删除'
}

/**
 * 维度行箭头的悬停提示：下面有亮着但没列出来的标签时写个数。
 *
 * 只有点箭头真能把它们展开时才写「点击展开查看」：检索时维度是被强制展开的（点箭头不生效），
 * 维度已经展开时没列出来的标签在某个收起的取值下面（点箭头是收起维度）。
 *
 * @param tag 这一行的标签
 * @returns 提示文字；没有要提示的为 undefined
 */
function expandHint(tag: Tag): string | undefined {
  const count = hiddenLitCounts.value.get(tag.id)
  if (!count) return undefined
  return isRowExpanded(tag)
    ? `里面有 ${count} 个已选中的标签没有列出`
    : `里面有 ${count} 个已选中的标签，点击展开查看`
}

// 管理模式下的拖拽状态（pointer events 驱动）
interface ManageDragState {
  sourceId: number | null
  insertIndex: number | null        // 当前插入点索引（在 orderedTags 中）
  itemMidYs: number[]               // 拖拽开始时各 item 中点 Y 的快照
  itemHeight: number                // item 高度快照
  ghostEl: HTMLElement | null       // 跟随鼠标的 clone 元素
  startY: number                    // 指针起始 Y
  sourceIndex: number               // 被拖项的原始索引
}
// 拖拽实际发生时（pointermove 触发过且越过阈值）置为 true，
// pointerup 后浏览器派发的 click 命中行时，handleTagItemClick 检查该标志屏蔽切换。
let didDragInManage = false
const manageDragState = ref<ManageDragState>({
  sourceId: null,
  insertIndex: null,
  itemMidYs: [],
  itemHeight: 36,
  ghostEl: null,
  startY: 0,
  sourceIndex: -1,
})

function toggleManageMode() {
  if (isManageMode.value) {
    isManageMode.value = false
    endManageDrag(false)
    manageSelectedIds.value = new Set()
  } else {
    // 退出过滤状态再进入管理模式
    tagStore.clearSelection()
    searchQuery.value = ''
    manageSelectedIds.value = new Set()
    isManageMode.value = true
  }
}

// 计算 tag-item 的内联样式（管理模式下加入 transform）
function getTagItemStyle(tag: Tag, index: number): Record<string, string> {
  const color = tag.color ?? '#409EFF'
  const base: Record<string, string> = {
    backgroundColor: color + '20',
    borderColor: color,
    // 用 CSS 变量把标签色透传给 .selected 状态使用（inset box-shadow 模拟加粗边框）
    '--tag-color': color,
  }
  if (!isManageMode.value) return base

  const ds = manageDragState.value
  if (ds.sourceId === null || ds.insertIndex === null) return base

  const si = ds.sourceIndex
  const ii = ds.insertIndex
  const itemH = ds.itemHeight

  if (index === si) {
    // 被拖项本身：透明占位
    return { ...base, opacity: '0', pointerEvents: 'none' }
  }

  // 其他项根据插入点计算偏移
  let shift = 0
  if (si < ii) {
    // 向下拖：si+1 ~ ii-1 的项向上移
    if (index > si && index < ii) shift = -(itemH + 4)
  } else {
    // 向上拖：ii ~ si-1 的项向下移
    if (index >= ii && index < si) shift = itemH + 4
  }

  if (shift !== 0) {
    return { ...base, transform: `translateY(${shift}px)`, transition: 'transform 0.18s cubic-bezier(0.25,0.46,0.45,0.94)' }
  }
  return { ...base, transition: 'transform 0.18s cubic-bezier(0.25,0.46,0.45,0.94)' }
}

function handleManagePointerDown(tagId: number, event: PointerEvent) {
  if (!isManageMode.value) return
  event.preventDefault()

  // 下标必须与实际渲染的 .tag-item 一一对应：用面板列出的行，不用 store 的整棵树
  const tags = displayTagList.value
  const sourceIndex = tags.findIndex(n => n.tag.id === tagId)
  if (sourceIndex === -1) return

  // 快照所有 item 的中点 Y（此时 DOM 尚未变化）
  const items = Array.from(tagListRef.value?.querySelectorAll<HTMLElement>('.tag-item') ?? [])
  const itemHeight = items.length > 0 ? items[0].getBoundingClientRect().height : 36
  const midYs = items.map(el => {
    const r = el.getBoundingClientRect()
    return r.top + r.height / 2
  })

  // 创建 ghost clone
  const srcEl = items[sourceIndex]
  const ghost = srcEl.cloneNode(true) as HTMLElement
  const srcRect = srcEl.getBoundingClientRect()
  ghost.style.cssText = `
    position: fixed;
    left: ${srcRect.left}px;
    top: ${srcRect.top}px;
    width: ${srcRect.width}px;
    height: ${srcRect.height}px;
    pointer-events: none;
    z-index: 9999;
    opacity: 0.92;
    border-radius: 6px;
    box-shadow: 0 8px 24px rgba(0,0,0,0.22);
    transition: none;
    animation: none;
    transform: scale(1.03);
  `
  document.body.appendChild(ghost)

  manageDragState.value = {
    sourceId: tagId,
    insertIndex: sourceIndex,
    itemMidYs: midYs,
    itemHeight,
    ghostEl: ghost,
    startY: event.clientY,
    sourceIndex,
  }

  // 捕获指针
  const target = event.currentTarget as HTMLElement
  target.setPointerCapture(event.pointerId)
  target.addEventListener('pointermove', handleManagePointerMove)
  target.addEventListener('pointerup', handleManagePointerUp)
  target.addEventListener('pointercancel', handleManagePointerCancel)
}

function handleManagePointerMove(event: PointerEvent) {
  const ds = manageDragState.value
  if (ds.sourceId === null || !ds.ghostEl) return
  event.preventDefault()

  const deltaY = event.clientY - ds.startY
  // 越过 4px 阈值视为真实拖拽（避免轻微抖动也屏蔽 click）
  if (!didDragInManage && Math.abs(deltaY) > 4) {
    didDragInManage = true
  }

  // 移动 ghost：以初始 item 顶部位置 + 偏移
  const origTop = ds.itemMidYs[ds.sourceIndex] - ds.itemHeight / 2
  ds.ghostEl.style.top = `${origTop + deltaY}px`

  // 用初始 midY 快照计算插入点，跳过 source 自身行
  const midYs = ds.itemMidYs
  const cursorY = event.clientY
  let insertIdx = midYs.length // 默认末尾
  for (let i = 0; i < midYs.length; i++) {
    if (i === ds.sourceIndex) continue
    if (cursorY < midYs[i]) {
      insertIdx = i
      break
    }
  }
  ds.insertIndex = insertIdx
}

function handleManagePointerUp(event: PointerEvent) {
  endManageDrag(true)
  cleanupManagePointerListeners(event.currentTarget as HTMLElement, event.pointerId)
}

function handleManagePointerCancel(event: PointerEvent) {
  endManageDrag(false)
  cleanupManagePointerListeners(event.currentTarget as HTMLElement, event.pointerId)
}

function cleanupManagePointerListeners(target: HTMLElement, pointerId: number) {
  target.releasePointerCapture(pointerId)
  target.removeEventListener('pointermove', handleManagePointerMove)
  target.removeEventListener('pointerup', handleManagePointerUp)
  target.removeEventListener('pointercancel', handleManagePointerCancel)
}

function endManageDrag(commit: boolean) {
  const ds = manageDragState.value
  if (ds.ghostEl) {
    ds.ghostEl.remove()
  }
  if (commit && ds.sourceId !== null && ds.insertIndex !== null) {
    const nodes = displayTagList.value
    // 将 insertIndex 转换为目标 tag id
    let targetId: number | null = null
    const ii = ds.insertIndex
    const si = ds.sourceIndex
    // 有效移动判断
    if (ii !== si && ii !== si + 1) {
      // insertIndex 是在原始数组中的位置
      // 注意：insertIndex 可能等于 sourceIndex（不动）或 sourceIndex+1（相当于不动）
      if (ii < nodes.length) {
        targetId = nodes[ii].tag.id
      } else {
        targetId = null // 移到末尾
      }
      tagStore.reorderTags(ds.sourceId, targetId)
    }
  }
  manageDragState.value = {
    sourceId: null,
    insertIndex: null,
    itemMidYs: [],
    itemHeight: 36,
    ghostEl: null,
    startY: 0,
    sourceIndex: -1,
  }
}

const contextMenuAnchor = (() => {
  const el = document.createElement('div')
  el.style.cssText = 'position:fixed;left:-9999px;top:-9999px;width:1px;height:1px;pointer-events:none'
  document.body.appendChild(el)
  return el
})()

// 加载标签：工作区视角只取这个工作区的；全局视图与媒体库视角取全部工作区的
// （媒体库可以跨工作区，维度与取值是全局标签）
function loadTagsForWorkspace() {
  tagStore.loadTags(fileStore.tagRootOf())
}

onMounted(() => {
  loadTagsForWorkspace()
  window.addEventListener('close-context-menus', closeContextMenu)
  window.addEventListener('taghive:tags-imported', loadTagsForWorkspace)
})

onUnmounted(() => {
  window.removeEventListener('close-context-menus', closeContextMenu)
  window.removeEventListener('taghive:tags-imported', loadTagsForWorkspace)
  removeEmojiPickerCloseHandler()
  endManageDrag(false)
})

// 监听工作目录变化，重新加载标签
watch(() => appStore.currentWorkspace, (newWorkspace, oldWorkspace) => {
  if (fileStore.isSwitchingTab) return
  // 固定的标签页不跟着换工作区：BrowserView 里监听工作区的 watcher 会另开或切到对应标签页，
  // 标签树与标签选择由 switchTab 按目标标签页换。本 watcher 先触发，这里清选择清掉的是固定页的过滤条件
  if (fileStore.pinnedTabStays(appStore.activeWorkspace || '', appStore.isGlobalView)) return
  if (newWorkspace !== oldWorkspace) {
    console.log('[TagPanel] Workspace changed from', oldWorkspace, 'to', newWorkspace)
    // 清除标签选择
    tagStore.clearSelection()
    // 重新加载标签
    loadTagsForWorkspace()
    // 如果当前有标签过滤，清除过滤并重新搜索
    if (tagStore.hasSelection) {
      fileStore.search({ root: newWorkspace || undefined })
    }
  }
})

function restoreCurrentView() {
  // 取消标签过滤后恢复当前视图：委托 store 按浏览模式/层级统一恢复
  // （folder/tree 模式回到当前子目录层级，全部文件模式搜索工作区全部文件）
  fileStore.reloadCurrentView()
}

/**
 * 非管理模式下点一行标签。
 *
 * 媒体库视角下标签树只用于管理与新建标签，点击不改变文件浏览区（不定位、不筛选）：
 * 点带取值的维度行等同点它的展开箭头（检索时维度被强制展开，点了不变），
 * 点取值或更深的标签什么都不做；按取值筛选文件在交叉筛选条里进行。
 * 工作区视角下是标签面板的多选过滤。
 *
 * @param node 这一行的节点
 * @param event 点击事件，Ctrl / Cmd 表示多选
 */
function handleTagClick(node: TagTreeNode, event: MouseEvent) {
  if (inLibrary.value) {
    if (clickTogglesRow(node)) toggleRowExpand(node.tag)
    return
  }

  const tagId = node.tag.id
  const multi = event.ctrlKey || event.metaKey

  // 检查是否点击的是已选中的标签
  if (tagStore.selectedTagIds.has(tagId) && !multi) {
    // 如果是已选中的标签且没有按多选键，则取消选择，回到当前目录视图
    tagStore.clearSelection()
    restoreCurrentView()
    return
  }

  tagStore.selectTag(tagId, multi)

  // 更新文件搜索：过滤范围由 store 按当前浏览模式/层级统一决定
  // （全部文件→工作区根；蜂巢/树窗→当前目录层级）
  if (tagStore.selectedTagIds.size > 0) {
    fileStore.filterByTags(Array.from(tagStore.effectiveTagIds))
  } else {
    restoreCurrentView()
  }
}

function handleFilterModeChange(value: string | number | boolean | undefined) {
  if (value !== 'with-descendants' && value !== 'self-only') return
  tagStore.setTagFilterMode(value)
  // 已有选中标签时，按新模式重新触发查询
  if (tagStore.selectedTagIds.size > 0) {
    fileStore.filterByTags(Array.from(tagStore.effectiveTagIds))
  }
}

function clearFilter() {
  tagStore.clearSelection()
  restoreCurrentView()
}

/**
 * 把一批标签从工作区的标签过滤里拿掉，并按剩下的选择刷新当前视图。
 *
 * 标签刚设为浏览维度时用：它连同子标签从工作区视角消失，还留在过滤条件里的话，
 * 文件区会被一个看不见的标签过滤。没有一个在选择里时什么都不做。
 *
 * @param ids 要拿掉的标签 id
 */
function dropFromTagFilter(ids: Iterable<number>) {
  if (inLibrary.value) return
  let changed = false
  for (const id of ids) {
    if (tagStore.selectedTagIds.delete(id)) changed = true
  }
  if (!changed) return
  if (tagStore.selectedTagIds.size > 0) {
    fileStore.filterByTags(Array.from(tagStore.effectiveTagIds))
  } else {
    clearFilter()
  }
}

async function createTag() {
  if (!newTag.value.name.trim()) {
    ElMessage.warning('请输入标签名称')
    return
  }

  // 媒体库视角下新建的顶级标签是全局普通标签，建完就不在面板里了：只允许在本库的维度下新建取值
  if (inLibrary.value && !libraryFacets.value.some(facet => facet.id === newTag.value.parentId)) {
    ElMessage.warning(LIBRARY_PARENT_REQUIRED)
    return
  }
  try {
    // 顶级标签建在当前工作区（全局视图与媒体库视角下建成全局标签）；
    // 子标签由后端放进父标签所在的作用域
    const workspace = fileStore.tagRootOf()
    const created = await tagStore.createTag(
      newTag.value.name,
      newTag.value.color,
      newTag.value.description,
      workspace,
      newTag.value.icon || undefined,
      newTag.value.parentId,
    )
    // 在维度下新建了取值：展开维度并把新取值滚进视野（维度默认折叠，新取值排在最后）
    const parent = newTag.value.parentId != null ? tagStore.tagMap.get(newTag.value.parentId) : undefined
    if (parent && isFacetTag(parent)) {
      if (!tagStore.expandedTagIds.has(parent.id)) tagStore.toggleExpand(parent.id)
      void nextTick(() => {
        tagListRef.value?.querySelector(`[data-tag-id="${created.id}"]`)?.scrollIntoView({ block: 'nearest' })
      })
    }
    ElMessage.success('标签创建成功')
    showCreateDialog.value = false
    newTag.value = { name: '', color: '#409EFF', icon: '', description: '', parentId: null }
  } catch (error: any) {
    // 409：同一个父标签下已有同名标签（不同父标签下可以同名）
    if (error?.response?.status === 409) {
      ElMessage.error(SIBLING_CONFLICT)
    } else {
      ElMessage.error(error?.response?.data?.detail || '标签创建失败')
    }
  }
}

const tagDrag = useTagDrag(handleTagDrop)

function handleTagPointerDown(tag: Tag, event: PointerEvent) {
  if (isManageMode.value || isFacetTag(tag)) return
  if ((event.target as Element).closest('.tag-expand-btn')) return
  tagDrag.start(event, tag)
}

/**
 * 标签所属的浏览维度：沿父链往上找第一个维度（取值，或历史数据里取值下面更深的标签）。
 *
 * @param tagId 标签 id
 * @returns 所属的维度；不在维度下面时为 undefined
 */
function facetAbove(tagId: number) {
  const seen = new Set<number>()
  let current = tagStore.getTagById(tagId)
  while (current?.parent_id != null && !seen.has(current.parent_id)) {
    seen.add(current.parent_id)
    current = tagStore.getTagById(current.parent_id)
    if (isFacetTag(current)) return current
  }
  return undefined
}

async function handleTagDrop(fileId: number, draggedTagId: number) {
  // 浏览维度本身不能加给文件，只能加它下面的取值
  const dragged = tagStore.getTagById(draggedTagId)
  if (isFacetTag(dragged)) {
    ElMessage.warning(`「${dragged!.name}」是浏览维度，不能直接加给文件，请拖它下面的取值`)
    return
  }

  const targetFileIds = fileStore.selectedIds.has(fileId)
    ? Array.from(fileStore.selectedIds)
    : [fileId]

  try {
    const result = await tagStore.assignTagsToFiles(targetFileIds, [draggedTagId])
    const tag = tagStore.getTagById(draggedTagId)
    const replaced = result.replaced_files ?? 0
    // 不可交叉维度的取值：后端替换了文件在该维度下原有的取值，本地 tag_ids 已由 assignTagsToFiles 同步
    const facet = replaced > 0 ? facetAbove(draggedTagId) : undefined
    ElMessage.success(
      facet
        ? `已把「${tag?.name || '未命名标签'}」设为文件的「${facet.name}」，替换了 ${replaced} 个文件原有的取值`
        : targetFileIds.length > 1
          ? `已为 ${targetFileIds.length} 个文件添加标签「${tag?.name || '未命名标签'}」`
          : `已为文件添加标签「${tag?.name || '未命名标签'}」`
    )
  } catch (error: any) {
    console.error('Failed to drop tag onto file:', error)
    ElMessage.error(error?.response?.data?.detail || '拖拽标签到文件失败')
  }
}

function closeContextMenu() {
  contextMenuVisible.value = false
}

function handleContextMenu(tag: Tag, event: MouseEvent) {
  selectedTag.value = tag

  // 关闭其他面板的右键菜单
  window.dispatchEvent(new Event('close-context-menus'))

  contextMenuAnchor.style.left = `${event.clientX}px`
  contextMenuAnchor.style.top = `${event.clientY}px`
  contextMenuTrigger.value = contextMenuAnchor
  contextMenuVisible.value = true
}

function onContextMenuVisibleChange(val: boolean) {
  contextMenuVisible.value = val
}

function editTag() {
  if (!selectedTag.value) return

  editingTag.value = { ...selectedTag.value, icon: selectedTag.value.icon || '' }
  contextMenuVisible.value = false
  showEditDialog.value = true
}

// 右键"创建子标签"：以当前标签为父，复用新建对话框
function createChildTag() {
  if (!selectedTag.value) return
  const parent = selectedTag.value
  contextMenuVisible.value = false

  const used = tagStore.tags.map(t => t.color).filter((c): c is string => !!c)
  newTag.value = {
    name: '',
    color: pickDistinctColor(used, PRESET_COLORS),
    icon: '',
    description: '',
    parentId: parent.id,
  }
  // 普通父标签在打开对话框时展开，便于创建后立即可见；
  // 维度默认折叠，等建成了再展开（见 createTag），取消时不动
  if (!isFacetTag(parent) && !tagStore.expandedTagIds.has(parent.id)) {
    tagStore.toggleExpand(parent.id)
  }
  showCreateDialog.value = true
}

/**
 * 右键「设为 / 取消浏览维度」。
 *
 * 设为维度时一律建成分类维度（界面上不再让用户选人物或分类）；它连同子标签改成全局标签、
 * 移到媒体库一边，工作区视角不再列出，原先在工作区标签过滤里选着的随之去掉。
 * 取消时后端会把这个维度从所有媒体库里拿掉；有库在用它就先确认，
 * 写明会从哪些库里移除。成功后重新取库列表，维度条随之更新。
 *
 * @param kind 新的维度类型（界面只传 'category'）；null 表示取消浏览维度
 */
async function setFacetKind(kind: FacetKind | null) {
  const tag = selectedTag.value
  contextMenuVisible.value = false
  if (!tag || tag.parent_id != null) return

  if (kind === null) {
    // 媒体库不属于任何工作区：在全部媒体库里找用到它的
    const users = libraryStore.librariesUsingFacet(tag.id)
    if (users.length) {
      try {
        await ElMessageBox.confirm(
          `「${tag.name}」正被这些媒体库用作维度：${users.map(library => library.name).join('、')}。`
            + '取消后它会从这些库的维度条上移除；标签本身和文件上的标签都不受影响。',
          '取消浏览维度',
          { confirmButtonText: '取消维度', cancelButtonText: '保留', type: 'warning' }
        )
      } catch {
        return
      }
    }
  }

  try {
    const wasFacet = !!tag.facet_kind
    await tagStore.updateTag(tag.id, { facet_kind: kind })
    await libraryStore.loadLibraries(true)
    if (kind !== null && !wasFacet) {
      // 设为维度时它连同子标签改成了全局标签，各工作区的标签树都要重取
      await tagStore.reloadTags()
      // 重取后再清过滤：重取会按标签页的查询条件恢复选择，先清会被恢复回来
      dropFromTagFilter([tag.id, ...tagStore.getDescendantIds(tag.id)])
    }
    ElMessage.success(
      kind === null ? `「${tag.name}」不再是浏览维度`
        : `「${tag.name}」已设为浏览维度，可以在媒体库设置里选用；它和下面的标签不再在工作区里显示`
    )
  } catch (error: any) {
    ElMessage.error(error?.response?.data?.detail || '设置浏览维度失败')
  }
}

async function saveTagEdit() {
  if (!editingTag.value.name.trim()) {
    ElMessage.warning('请输入标签名称')
    return
  }

  try {
    await tagStore.updateTag(editingTag.value.id, {
      name: editingTag.value.name,
      color: editingTag.value.color,
      icon: editingTag.value.icon || undefined,
      description: editingTag.value.description,
      parent_id: editingTag.value.parent_id === undefined ? null : editingTag.value.parent_id,
    })
    ElMessage.success('标签更新成功')
    showEditDialog.value = false
  } catch (error: any) {
    // 409：改名或换父级后与新的同级标签重名；400 带着原因（如浏览维度不能挪到别的标签下）。
    // 请求失败时本地状态保持原样
    ElMessage.error(
      error?.response?.status === 409 ? SIBLING_CONFLICT : (error?.response?.data?.detail || '标签更新失败')
    )
  }
}

async function confirmDeleteTag() {
  if (!selectedTag.value) return

  const tag = selectedTag.value
  contextMenuVisible.value = false

  // 收集后代信息：子标签存在时，需要询问是同删还是升级保留
  const directChildren = tagStore.tags.filter(t => t.parent_id === tag.id)
  const descendantIds = tagStore.getDescendantIds(tag.id)
  const hasChildren = directChildren.length > 0

  // action 决定删除策略：
  //   'all'          —— 连同所有后代一起删除
  //   'children-up'  —— 仅删父标签，直接子标签的 parent_id 改为父标签自身的 parent_id（即整体上升一层）
  let action: 'all' | 'children-up' | null = null

  try {
    if (hasChildren) {
      try {
        await ElMessageBox.confirm(
          `标签「${tag.name}」下包含 ${descendantIds.length} 个子标签，是否一并删除？\n选择"保留子标签"会将其层级提升一层。`,
          '删除标签',
          {
            confirmButtonText: '全部删除',
            cancelButtonText: '保留子标签',
            type: 'warning',
            distinguishCancelAndClose: true,
            dangerouslyUseHTMLString: false,
          }
        )
        action = 'all'
      } catch (rejection) {
        // 'cancel' = 点击"保留子标签"按钮；'close' = 点 X 或按 Esc 整体取消
        if (rejection === 'cancel') {
          action = 'children-up'
        } else {
          return
        }
      }
    } else {
      await ElMessageBox.confirm(
        `确定要删除标签 "${tag.name}" 吗？${tag.file_count > 0 ? `该标签已关联 ${tag.file_count} 个文件。` : ''}`,
        '删除确认',
        {
          confirmButtonText: '删除',
          cancelButtonText: '取消',
          type: 'warning',
        }
      )
      action = 'all'
    }
  } catch {
    return
  }

  try {
    const result = await tagStore.deleteMany([tag.id], action === 'children-up' ? 'promote' : 'descendants')

    ElMessage.success('标签删除成功')
    notifyRenamed(result)
  } catch (error) {
    console.error('Failed to delete tag:', error)
    const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
    ElMessage.error(typeof detail === 'string' ? `标签删除失败：${detail}` : '标签删除失败')
  }
}

/** 提升的子标签与维度同名、不能并进去时后端改了名：告诉用户改成了什么 */
function notifyRenamed(result: { renamed?: [number, string][] }) {
  const names = (result.renamed ?? []).map(([, name]) => `「${name}」`)
  if (names.length) {
    ElMessage.info(`有子标签与浏览维度同名，不能并进去，已改名为 ${names.join('、')}`)
  }
}
</script>

<style scoped>
.tag-panel {
  flex: 1;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}

.panel-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 12px 16px;
  border-bottom: 1px solid var(--color-border);
}

.header-actions {
  display: flex;
  gap: 6px;
  align-items: center;
}

.panel-header h3 {
  margin: 0;
  font-size: 14px;
  font-weight: 600;
  color: var(--color-text-secondary);
}

.manage-hint {
  padding: 6px 16px;
  background: color-mix(in srgb, var(--color-warning, #e6a23c) 12%, transparent);
  border-bottom: 1px solid color-mix(in srgb, var(--color-warning, #e6a23c) 30%, transparent);
  font-size: 12px;
  color: var(--color-warning, #e6a23c);
}

.manage-hint-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.manage-hint-text {
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.manage-hint-actions {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
}

.manage-checkbox {
  margin-right: 6px;
  flex-shrink: 0;
}

.tag-item.manage-checked {
  outline: 2px solid var(--tag-color, var(--color-accent));
  outline-offset: -2px;
}

.filter-status {
  display: none;
}

.tag-search {
  padding: 8px 16px;
  border-bottom: 1px solid var(--color-border);
  background: var(--color-bg-secondary);
}

.tag-filter-mode {
  padding: 6px 16px 8px;
  border-bottom: 1px solid var(--color-border);
  background: var(--color-bg-secondary);
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
}

.tag-filter-mode :deep(.el-radio-button__inner) {
  padding: 4px 12px;
  font-size: 12px;
}

.filter-clear-btn {
  margin-left: auto;
}

.tag-list-empty {
  padding: 16px 8px;
  color: var(--el-text-color-secondary);
  font-size: 12px;
  line-height: 1.6;
  text-align: center;
}

.tag-list {
  flex: 1;
  overflow-y: auto;
  padding: 8px;
  transition: background-color 0.2s ease, border-color 0.2s ease;
}

.tag-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 6px 10px;
  margin-bottom: 4px;
  border-radius: 6px;
  border: 1px solid transparent;
  cursor: pointer;
  transition: background-color var(--motion-fast) var(--ease-out), scale var(--motion-fast) var(--ease-out);
  /* 条目出现（展开父标签、搜索结果变化、切换工作区）时自左侧滑入。
     关键帧只有 from 且不保留结束态，不会覆盖管理模式拖拽排序写入的内联 transform/opacity。 */
  animation: th-slide-in-left var(--motion-base) var(--ease-out);
}

.tag-item.can-tag-file {
  user-select: none;
  -webkit-user-drag: none;
}

.tag-item.can-tag-file:active {
  scale: .98;
}

.tag-item.manage-item {
  cursor: grab;
  user-select: none;
}

/* 媒体库视角下点击不起作用的行（取值、没有取值的维度）：不显示手形；能拖到媒体卡片上的显示抓手 */
.tag-item.library-passive {
  cursor: default;
}

.tag-item.library-passive.can-tag-file {
  cursor: grab;
}

.tag-item.manage-item:active,
.tag-item.manage-dragging {
  cursor: grabbing;
}

.tag-item:hover {
  opacity: 0.8;
}

.tag-item.selected {
  /* 用 inset box-shadow 在已有 1px 边框内侧再叠 1px，等效"边框加粗到 2px"，
     但不改变盒模型尺寸，避免触发选中态的位置偏移。
     --tag-color 由内联样式 getTagItemStyle 注入，与 border-color 同色。 */
  box-shadow: inset 0 0 0 1px var(--tag-color, currentColor);
}

.manage-drag-handle {
  font-size: 14px;
  color: var(--color-text-tertiary);
  cursor: grab;
  flex-shrink: 0;
  line-height: 1;
  letter-spacing: -1px;
  /* 加大点击/拖拽热区，避免误触整行的勾选切换 */
  padding: 4px 6px;
  margin-right: 2px;
  border-radius: 4px;
  user-select: none;
  touch-action: none;
}

.manage-drag-handle:hover {
  color: var(--color-text-primary);
  background: color-mix(in srgb, var(--color-bg-secondary) 80%, transparent);
}

.manage-drag-handle:active {
  cursor: grabbing;
}

.tag-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  flex-shrink: 0;
}

.tag-icon {
  font-size: 15px;
  line-height: 1;
  flex-shrink: 0;
  width: 18px;
  text-align: center;
}

/* 维度的统一图标：与 .tag-icon 同宽，维度名称和带 emoji 的行起点一致 */
.tag-facet-icon {
  width: 18px;
}

.tag-name {
  flex: 1;
  font-size: 13px;
  color: var(--color-text-primary);
}

.tag-count {
  font-size: 11px;
  color: var(--color-text-tertiary);
  background: var(--color-bg-tertiary);
  padding: 2px 6px;
  border-radius: 10px;
}

.tag-expand-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 14px;
  height: 14px;
  flex-shrink: 0;
  color: var(--color-text-tertiary);
  cursor: pointer;
  border-radius: 3px;
  transition: background-color 0.15s;
}

.tag-expand-btn:hover {
  background-color: var(--color-bg-tertiary);
  color: var(--color-text-primary);
}

/* 折叠着的维度里有选中的标签：箭头垫一层标签色的淡底并描边（悬停时也保持）。
   箭头本身用文字色：标签色可能很浅，白色箭头压在上面看不见。
   --tag-color 由行的内联样式注入（getTagItemStyle） */
.tag-expand-btn.has-lit-inside,
.tag-expand-btn.has-lit-inside:hover {
  background-color: color-mix(in srgb, var(--tag-color, var(--color-accent)) 30%, transparent);
  box-shadow: inset 0 0 0 1px var(--tag-color, var(--color-accent));
  color: var(--color-text-primary);
}

.tag-expand-icon {
  transition: transform var(--motion-base) var(--ease-out);
}

.tag-expand-icon.expanded {
  transform: rotate(90deg);
}

/* 普通模式与管理模式切换时，各自的工具行自上方落入 */
.tag-search,
.tag-filter-mode,
.manage-hint {
  animation: th-drop-in var(--motion-base) var(--ease-out);
}

.tag-child-indent {
  width: 14px;
  flex-shrink: 0;
}

/* 子标签左侧竖线 */
.tag-item[style*="padding-left: 26px"],
.tag-item[style*="padding-left: 42px"] {
  position: relative;
}



/* 对话框图标区域 */
.dialog-icon-section {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  padding: 16px 0 8px;
}

.dialog-icon-btn {
  width: 72px;
  height: 72px;
  border-radius: 16px;
  border: 2px dashed var(--color-border);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  cursor: pointer;
  transition: all 0.2s ease;
  background: var(--color-bg-secondary);
  user-select: none;
}

.dialog-icon-btn:hover {
  border-style: solid;
  background: var(--color-bg-tertiary);
}

/* 浏览维度：只展示统一的维度图标，不可点，悬停也不变样 */
.dialog-icon-btn.facet-locked,
.dialog-icon-btn.facet-locked:hover {
  cursor: default;
  border-style: solid;
  background: var(--color-bg-secondary);
}

.dialog-icon-emoji {
  font-size: 36px;
  line-height: 1;
}

.dialog-icon-dot {
  width: 20px;
  height: 20px;
  border-radius: 50%;
}

.dialog-icon-hint {
  font-size: 10px;
  color: var(--color-text-tertiary);
  white-space: nowrap;
}

.dialog-icon-clear {
  font-size: 12px;
  color: var(--color-text-tertiary);
  cursor: pointer;
  text-decoration: underline;
  user-select: none;
}

.dialog-icon-clear:hover {
  color: var(--color-danger);
}

/* Emoji 选择器弹出层 */
.context-menu {
  padding: 4px 0;
}

.context-menu-item {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 16px;
  cursor: pointer;
  transition: background-color 0.2s;
}

.context-menu-item:hover {
  background-color: var(--color-bg-secondary);
}

.context-menu-item.delete {
  color: var(--color-danger);
}

.context-menu-item.delete:hover {
  background-color: var(--color-danger-light);
}

.context-menu-divider {
  height: 1px;
  margin: 4px 0;
  background-color: var(--color-border);
}

/* 浏览维度徽标：媒体库按这个顶级标签的子标签来逛 */
.facet-badge {
  flex-shrink: 0;
  padding: 0 6px;
  border-radius: 8px;
  font-size: 11px;
  line-height: 18px;
  background: var(--color-accent-light);
  color: var(--color-accent);
}
</style>

<style>
/* Emoji picker — teleported to <body>, must not be scoped */
.emoji-picker-popup {
  background: var(--color-bg-primary, #fff);
  border: 1px solid var(--color-border);
  border-radius: 12px;
  box-shadow: 0 8px 32px rgba(0, 0, 0, 0.18);
  overflow: hidden;
  display: flex;
  flex-direction: column;
}

.emoji-picker-tabs {
  display: flex;
  gap: 2px;
  padding: 8px 8px 0;
  border-bottom: 1px solid var(--color-border);
  flex-wrap: wrap;
}

.emoji-picker-tab {
  font-size: 18px;
  width: 32px;
  height: 32px;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 6px;
  cursor: pointer;
  transition: background 0.15s;
  user-select: none;
  border-bottom: 2px solid transparent;
  margin-bottom: -1px;
}

.emoji-picker-tab:hover {
  background: var(--color-bg-secondary);
}

.emoji-picker-tab.active {
  border-bottom-color: var(--color-accent);
  background: var(--color-accent-light);
}

.emoji-picker-grid {
  display: grid;
  grid-template-columns: repeat(8, 1fr);
  gap: 2px;
  padding: 8px;
  overflow-y: auto;
  max-height: 220px;
}

.emoji-picker-item {
  font-size: 20px;
  width: 34px;
  height: 34px;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 6px;
  cursor: pointer;
  transition: background 0.12s;
  user-select: none;
  border: 1px solid transparent;
}

.emoji-picker-item:hover {
  background: var(--color-bg-secondary);
}

.emoji-picker-item.active {
  background: var(--color-accent-light);
  border-color: var(--color-accent);
}

/* ─── 颜色选择面板 ─────────────────────────────── */
.color-picker-panel {
  display: flex;
  flex-direction: column;
  gap: 10px;
  width: 100%;
}

.color-preset-grid {
  display: grid;
  grid-template-columns: repeat(14, 1fr);
  gap: 5px;
}

.color-preset-swatch {
  width: 100%;
  aspect-ratio: 1;
  border-radius: 4px;
  cursor: pointer;
  border: 2px solid transparent;
  box-sizing: border-box;
  transition: transform 0.12s, border-color 0.12s;
}

.color-preset-swatch:hover {
  transform: scale(1.18);
  border-color: rgba(0,0,0,0.25);
}

.color-preset-swatch.active {
  border-color: var(--color-accent);
  transform: scale(1.1);
  box-shadow: 0 0 0 2px var(--color-accent-light);
}

.color-custom-row {
  display: flex;
  align-items: center;
  gap: 8px;
  padding-top: 6px;
  border-top: 1px solid var(--color-border);
}

.color-custom-preview {
  width: 28px;
  height: 28px;
  border-radius: 6px;
  flex-shrink: 0;
  border: 1px solid var(--color-border);
  transition: background-color 0.15s;
}

.color-custom-input {
  flex: 1;
}
</style>
