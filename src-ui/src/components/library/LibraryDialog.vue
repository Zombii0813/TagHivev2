<template>
  <!-- 媒体库的新建与设置共用一个弹窗：名称、范围目录、收录类型、卡片样式、浏览维度 -->
  <el-dialog
    :model-value="libraryStore.dialog.open"
    :title="isNew ? '新建媒体库' : '媒体库设置'"
    width="min(560px, 92vw)"
    append-to-body
    class="library-dialog"
    :close-on-click-modal="!submitting"
    :close-on-press-escape="!submitting"
    :show-close="!submitting"
    @update:model-value="handleVisible"
    @opened="focusName"
  >
    <div class="dialog-body">
      <div class="field">
        <label class="field-label" for="library-dialog-name">名称</label>
        <el-input
          id="library-dialog-name"
          ref="nameInputRef"
          v-model="draft.name"
          placeholder="例如：电影"
          maxlength="60"
          @input="nameTouched = true"
          @keydown.enter="handleNameEnter"
        />
      </div>

      <div class="field">
        <span id="library-dialog-root" class="field-label">范围</span>
        <!-- 多选：顶层是全部工作区，展开后可以选其中的目录（目录树按工作区懒加载）。
             选中的目录含子目录：子目录画成随上级选中，有子目录被选的上级画成半选 -->
        <!-- key 每次打开都变：弹窗内容常驻，不重建的话懒加载的工作区与目录停在第一次打开时 -->
        <el-tree-select
          :key="treeKey"
          v-model="draft.roots"
          multiple
          show-checkbox
          check-strictly
          lazy
          :load="loadFolderNode"
          :props="FOLDER_PROPS"
          :cache-data="rootCache"
          node-key="value"
          placeholder="选择工作区或其中的目录"
          aria-labelledby="library-dialog-root"
          class="root-select"
          popper-class="library-root-popper"
          @change="handleRootsChange"
        >
          <template #default="{ data }">
            <span class="root-option">
              <span class="root-option-name">{{ data.name }}</span>
              <span v-if="data.workspace" class="root-option-note">工作区</span>
              <span v-else-if="data.count" class="root-option-count">{{ data.count }}</span>
            </span>
          </template>
        </el-tree-select>
      </div>

      <div class="field">
        <span id="library-dialog-types" class="field-label">收录类型</span>
        <div class="type-choices" role="group" aria-labelledby="library-dialog-types">
          <button
            v-for="option in TYPE_OPTIONS"
            :key="option.value"
            type="button"
            class="type-choice"
            :class="{ on: draft.types.includes(option.value) }"
            :aria-pressed="draft.types.includes(option.value)"
            @click="toggleType(option.value)"
          >
            <el-icon :size="14"><component :is="option.icon" /></el-icon>
            <span>{{ option.label }}</span>
          </button>
        </div>
      </div>

      <div class="field">
        <span id="library-dialog-card" class="field-label">卡片样式</span>
        <div class="style-choices" role="radiogroup" aria-labelledby="library-dialog-card">
          <!-- 一行排下全部比例：每项只有比例图标与「宽:高」数字，样式名放在悬停提示里 -->
          <button
            v-for="option in CARD_STYLE_SPECS"
            :key="option.value"
            type="button"
            class="style-choice"
            :class="{ on: draft.card === option.value }"
            role="radio"
            :title="`${option.label} ${option.ratioText}`"
            :aria-label="`${option.label} ${option.ratioText}`"
            :aria-checked="draft.card === option.value"
            @click="draft.card = option.value"
          >
            <span class="shape" :style="shapeStyle(option.ratio)" />
            <span class="style-ratio">{{ option.ratioText }}</span>
          </button>
        </div>
      </div>

      <div class="field">
        <span class="field-label">浏览维度</span>
        <!-- 每个维度一枚芯片：点名字选上或取消，点末尾的笔改名、设置取值能否交叉或删除；
             待建的维度用虚线边框，取值不可交叉的维度带「单」标记 -->
        <div v-if="candidates.length" class="facet-choices">
          <span
            v-for="item in candidates"
            :key="item.key"
            class="facet-chip"
            :class="{ on: orderOf(item.key) > 0, pending: item.pending, editing: facetEdit.key === item.key }"
            :style="{ '--fc': item.color }"
            :title="`${item.kind === 'person' ? '人物' : '分类'} · ${item.multi ? '取值可交叉' : '取值不可交叉，一个文件只有一个'}`"
          >
            <button
              type="button"
              class="facet-choice"
              :aria-pressed="orderOf(item.key) > 0"
              @click="toggleFacet(item.key)"
            >
              <span v-if="orderOf(item.key) > 0" class="order">{{ orderOf(item.key) }}</span>
              <span class="facet-name">{{ item.name }}</span>
              <span v-if="!item.multi" class="facet-mode-mark" aria-label="取值不可交叉">单</span>
            </button>
            <button
              type="button"
              class="facet-edit-btn"
              :aria-label="`编辑维度“${item.name}”`"
              :aria-expanded="facetEdit.key === item.key"
              @click="openFacetEdit(item.key, $event)"
            >
              <el-icon :size="12"><EditPen /></el-icon>
            </button>
          </span>
        </div>

        <FacetEditPopover
          :visible="!!editingCandidate"
          :anchor="facetEdit.anchor"
          :facet-key="facetEdit.key"
          :name="editingCandidate?.name ?? ''"
          :multi="editingCandidate?.multi ?? true"
          :pending="editingCandidate?.pending ?? false"
          :value-count="facetEditInfo.values"
          :used-by="facetEditInfo.usedBy"
          :others-using="facetEditInfo.othersUsing"
          :busy="facetEdit.busy"
          :error="facetEdit.error"
          @close="closeFacetEdit"
          @save="saveFacetEdit"
          @remove="deleteEditingFacet"
        />

        <!-- 维度条上的先后：点选的先后就是初始顺序，这里可以再挪 -->
        <div v-if="draft.facets.length > 1" class="facet-order" aria-label="维度条上的顺序">
          <span class="order-label">顺序</span>
          <span v-for="(key, index) in draft.facets" :key="key" class="order-item">
            <button
              type="button"
              class="order-move"
              :disabled="index === 0"
              :aria-label="`把“${nameOf(key)}”往前挪`"
              @click="moveFacet(index, -1)"
            >
              <el-icon :size="12"><ArrowLeft /></el-icon>
            </button>
            <span class="order-name">{{ nameOf(key) }}</span>
            <button
              type="button"
              class="order-move"
              :disabled="index === draft.facets.length - 1"
              :aria-label="`把“${nameOf(key)}”往后挪`"
              @click="moveFacet(index, 1)"
            >
              <el-icon :size="12"><ArrowRight /></el-icon>
            </button>
          </span>
        </div>

        <!-- 新建的维度一律是分类维度，不再让用户选类型 -->
        <div class="new-facet">
          <el-input
            v-model="newFacetName"
            placeholder="新维度名称"
            aria-label="新维度的名字"
            maxlength="40"
            @keydown.enter="handleNewFacetEnter"
          />
          <el-button @click="addPendingFacet">添加</el-button>
        </div>
      </div>

      <p v-if="error" class="field-error" role="alert">{{ error }}</p>
    </div>

    <template #footer>
      <div class="dialog-foot">
        <!-- 确认态：说明独占一行，按钮在下一行右对齐，窄屏下也不挤 -->
        <div v-if="confirmingDelete" class="confirm-block">
          <p class="confirm-text">{{ deleteText }}</p>
          <div class="confirm-actions">
            <el-button :disabled="submitting" @click="cancelDelete">不删了</el-button>
            <el-button
              type="danger"
              :loading="submitting"
              :disabled="previewLoading"
              @click="removeLibrary"
            >删除媒体库</el-button>
          </div>
        </div>
        <template v-else>
          <el-button v-if="!isNew" type="danger" plain :disabled="submitting" @click="startDelete">
            删除媒体库
          </el-button>
          <span class="spacer" />
          <el-button :disabled="submitting" @click="close">取消</el-button>
          <el-button type="primary" :loading="submitting" @click="save">{{ isNew ? '创建媒体库' : '保存' }}</el-button>
        </template>
      </div>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import type { TreeNodeData } from 'element-plus'
import { ArrowLeft, ArrowRight, EditPen, Headset, Picture, VideoCamera } from '@element-plus/icons-vue'
import { folderApi } from '../../api/folders'
import { libraryApi } from '../../api/library'
import { useAppStore } from '../../stores/app'
import { useFileStore } from '../../stores/files'
import { useLibraryStore } from '../../stores/library'
import { useTagStore } from '../../stores/tags'
import type {
  CardStyle, FacetKind, FolderNode, LibraryDeletePreview, LibraryDeleteResult, MediaLibrary, UpdateTagRequest,
} from '../../types'
import { pickDistinctColor, PRESET_COLORS } from '../../utils/color'
import {
  CARD_STYLE_SPECS, describeLibraryDeletion, describeRoot, outermostRoots, rootState, toPosixPath,
} from '../../utils/libraryDisplay'
import FacetEditPopover from './FacetEditPopover.vue'

/** 这次弹窗里新起名、还没建成标签的维度；保存时一律建成分类维度 */
interface PendingFacet {
  key: string
  name: string
  color: string
  /** 取值能否交叉：新起名的维度默认可交叉，可在编辑浮层里改 */
  multi: boolean
}

/** 维度候选：已有的维度标签（键是标签 id），或待建的维度（键是 `new:序号`） */
type FacetKey = number | string

interface FacetCandidate {
  key: FacetKey
  name: string
  /** 维度类型：只用来在芯片上提示，弹窗里不能改；待建的维度都是分类 */
  kind: FacetKind
  color: string
  /** 取值能否交叉：false 时一个文件在该维度下只有一个取值（与人物、分类的外观无关） */
  multi: boolean
  /** 是否是这次弹窗里新起名、还没建成标签的维度 */
  pending: boolean
}

/** 范围选择器里的一个节点：工作区，或其中的目录 */
interface FolderOption {
  /** 目录路径（正斜杠写法），也是选中后存下的值 */
  value: string
  /** 选中后输入框里显示的文字：「工作区名 / 相对路径」 */
  label: string
  /** 树里显示的名字 */
  name: string
  /** 目录里的文件数；工作区节点为 0 */
  count: number
  /** 工作区节点记着工作区路径（前端写法），目录节点为空 */
  workspace?: string
  /** 子目录（来自工作区的整棵目录树，展开时才转成节点） */
  kids?: FolderNode[]
  leaf: boolean
}

const TYPE_OPTIONS = [
  { value: 'video', label: '视频', icon: VideoCamera },
  { value: 'image', label: '图片', icon: Picture },
  { value: 'audio', label: '音频', icon: Headset },
] as const

/** 比例图标的长边（像素）：图标按比例缩进这个方框 */
const SHAPE_BOX = 18

/**
 * 卡片样式选项里比例图标的尺寸。
 *
 * @param ratio 封面宽、高的比例
 * @returns 内联样式：长边为 SHAPE_BOX，短边按比例缩短
 */
function shapeStyle([w, h]: readonly [number, number]): Record<string, string> {
  const scale = SHAPE_BOX / Math.max(w, h)
  return { width: `${Math.round(w * scale)}px`, height: `${Math.round(h * scale)}px` }
}

/** 新建维度的类型：一律建成分类维度（已有的人物维度照旧按头像墙显示，只是不再新建） */
const NEW_FACET_KIND: FacetKind = 'category'
// 新建维度不写图标：维度在标签树与折叠捷径区一律显示统一的维度图标（FacetIcon），
// 写进去也不会显示；以后取消浏览维度时，也不会带着一个不是用户选的图标退回普通标签

const appStore = useAppStore()
const fileStore = useFileStore()
const libraryStore = useLibraryStore()
const tagStore = useTagStore()

const baseName = (path: string) => toPosixPath(path).split('/').filter(Boolean).pop() || path

/** 媒体库不属于任何工作区，名称在全部媒体库里不重复 */
const libraries = computed(() => libraryStore.allLibraries)
/** 正在设置的媒体库；新建时为空 */
const editing = computed<MediaLibrary | undefined>(() => libraryStore.libraryById(libraryStore.dialog.libraryId))
const isNew = computed(() => libraryStore.dialog.libraryId === null)

// ── 草稿 ──
const draft = reactive({
  name: '',
  /** 范围目录（正斜杠写法），可以分属不同的工作区 */
  roots: [] as string[],
  types: ['video'] as string[],
  card: 'poster' as CardStyle,
  facets: [] as FacetKey[],
  pending: [] as PendingFacet[],
})
/** 名称是否被用户动过：没动过时，新建的库跟着所选目录起名 */
const nameTouched = ref(false)
const newFacetName = ref('')
const error = ref('')
const submitting = ref(false)
const confirmingDelete = ref(false)
let pendingSeq = 0

const nameInputRef = ref<{ focus: () => void } | null>(null)

/** 维度编辑浮层：正在编辑哪个维度、挂在哪枚芯片上、保存或删除是否进行中、失败原因 */
const facetEdit = reactive({
  key: null as FacetKey | null,
  anchor: null as HTMLElement | null,
  busy: false,
  error: '',
})

/** 每次打开都按当前要设置的库（或新建）重新起草，上次没保存的改动不带过来 */
function initDraft() {
  const library = editing.value
  draft.name = library?.name ?? ''
  // 新建时默认选上当前所在的工作区（全局视图或媒体库里没有当前工作区时空着）
  const current = fileStore.activeTab.browseMode === 'library' ? '' : appStore.currentWorkspace
  draft.roots = library ? outermostRoots(library.roots) : current ? [toPosixPath(current)] : []
  draft.types = library ? [...library.media_types] : ['video']
  draft.card = library?.card_style ?? 'poster'
  // 标签树还没到位时原样保留：此时按标签树去筛会把维度全筛掉，一保存就清空了
  draft.facets = library
    ? library.facet_ids.filter(id => !tagsReady.value || existingFacets.value.some(tag => tag.id === id))
    : []
  draft.pending = []
  if (!tagsReady.value) void tagStore.ensureLoaded(fileStore.tagRootOf())
  nameTouched.value = !!library
  newFacetName.value = ''
  error.value = ''
  confirmingDelete.value = false
  previewSeq++
  deletePreviewState.value = { status: 'idle', data: null }
  resetFacetEdit()
  folderTrees.clear()
  treeKey.value++
}

function focusName() {
  nameInputRef.value?.focus()
}

function close() {
  if (submitting.value) return
  libraryStore.closeDialog()
}

function handleVisible(visible: boolean) {
  if (!visible) close()
}

/**
 * 校验失败或请求失败时在弹窗里给出原因。
 *
 * @param message 原因
 */
function fail(message: string) {
  error.value = message
}

/** 后端返回的原因；连不上服务等没有原因的情况给一句通用的 */
function reasonOf(err: unknown, fallback: string): string {
  const response = (err as { response?: { data?: { detail?: unknown } } })?.response
  const detail = response?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  if (!response) return '连不上本机服务，请稍后重试。'
  return fallback
}

// ── 范围目录 ──

// 工作区 → 它的整棵目录树。一个工作区只取一次，展开工作区时才取
const folderTrees = new Map<string, Promise<FolderNode[]>>()
/** 范围树的 key：每次打开弹窗递增，让树按当时的工作区与目录重新懒加载 */
const treeKey = ref(0)

function treeOf(workspace: string): Promise<FolderNode[]> {
  let tree = folderTrees.get(workspace)
  if (!tree) {
    tree = folderApi.getTree(workspace).then(
      result => result.folders,
      err => {
        // 不可达的工作区（比如移动硬盘没接上）展不开，已经选上的范围照样保留
        console.error('Failed to load folder tree:', err)
        folderTrees.delete(workspace)
        return []
      }
    )
    folderTrees.set(workspace, tree)
  }
  return tree
}

function toOption(node: FolderNode): FolderOption {
  return {
    value: toPosixPath(node.path),
    label: describeRoot(node.path, appStore.workspaces),
    name: node.name,
    count: node.file_count,
    kids: node.children ?? [],
    leaf: !(node.children ?? []).length,
  }
}

/** el-tree-select 的懒加载：第一层是全部工作区，展开工作区时取它的目录树 */
async function loadFolderNode(
  node: { level: number; data: FolderOption },
  resolve: (data: FolderOption[]) => void
) {
  if (node.level === 0) {
    resolve(appStore.workspaces.map(ws => ({
      value: toPosixPath(ws),
      label: describeRoot(ws, appStore.workspaces),
      name: baseName(ws),
      count: 0,
      workspace: ws,
      leaf: false,
    })))
    return
  }
  const data = node.data
  const kids = data.workspace ? await treeOf(data.workspace) : data.kids ?? []
  // 嵌套工作区：里层工作区已经作为顶层节点出现，这里再列一遍会让 node-key 重复、勾选错乱
  const workspaceKeys = new Set(appStore.workspaces.map(ws => toPosixPath(ws).toLowerCase()))
  resolve(kids.filter(kid => !workspaceKeys.has(toPosixPath(kid.path).toLowerCase())).map(toOption))
}

/** 已选范围的显示文字：节点还没展开时输入框里也能显示「工作区名 / 相对路径」 */
const rootCache = computed<FolderOption[]>(() => draft.roots.map(root => ({
  value: root,
  label: describeRoot(root, appStore.workspaces),
  name: baseName(root),
  count: 0,
  leaf: true,
})))

/**
 * el-tree-select 读节点的字段。
 *
 * disabled 与 class 在树节点渲染时按已选范围现算（读的是 draft.roots，范围一变节点就跟着重画）：
 * 随上级一起选中的目录画成已勾选、不能单独取消，免得出现勾了却不起作用的状态；
 * 自己没选、里面有已选目录的画成半选。外观见文件末尾 .library-root-popper 的样式。
 */
const FOLDER_PROPS = {
  label: 'label',
  isLeaf: 'leaf',
  disabled: (data: TreeNodeData) => rootState((data as FolderOption).value, draft.roots) === 'inherited',
  class: (data: TreeNodeData) => {
    const state = rootState((data as FolderOption).value, draft.roots)
    return { 'is-inherited': state === 'inherited', 'is-partial': state === 'partial' }
  },
}

function isWorkspaceRoot(path: string): boolean {
  return appStore.workspaces.some(ws => toPosixPath(ws).toLowerCase() === toPosixPath(path).toLowerCase())
}

/**
 * 范围变了：立即收拢成最外层的目录（选了上级就去掉它里面已选的目录，它们已经随上级选中）。
 *
 * @param values 树里现在勾着的目录
 */
function handleRootsChange(values: string[]) {
  const roots = outermostRoots(values)
  draft.roots = roots
  // 新建时名称还没动过：只选了一个子目录就跟着它起名；选的是工作区或选了好几个就留空让用户自己起
  if (isNew.value && !nameTouched.value) {
    draft.name = roots.length === 1 && !isWorkspaceRoot(roots[0]) ? baseName(roots[0]) : ''
  }
}

// ── 收录类型 ──
function toggleType(type: string) {
  draft.types = draft.types.includes(type)
    ? draft.types.filter(item => item !== type)
    : [...draft.types, type]
}

// ── 浏览维度 ──

/**
 * 标签树是否已经到位。维度是全局标签，不管标签面板现在是哪个工作区的标签树，
 * 里面都有全部维度
 */
const tagsReady = computed(() => tagStore.loadedRoot !== null)

/** 已有的维度标签（设了 facet_kind 的顶级标签） */
const existingFacets = computed(() =>
  tagStore.tags.filter(tag => tag.parent_id == null && !!tag.facet_kind)
)

const candidates = computed<FacetCandidate[]>(() => [
  ...existingFacets.value.map(tag => ({
    key: tag.id,
    name: tag.name,
    kind: tag.facet_kind as FacetKind,
    color: tag.color || 'var(--color-accent)',
    multi: tag.facet_multi !== false,
    pending: false,
  })),
  ...draft.pending.map(item => ({ ...item, kind: NEW_FACET_KIND, pending: true })),
])

/** 维度在维度条上的序号（从 1 起）；没选上为 0 */
function orderOf(key: FacetKey): number {
  return draft.facets.indexOf(key) + 1
}

function nameOf(key: FacetKey): string {
  return candidates.value.find(item => item.key === key)?.name ?? ''
}

function toggleFacet(key: FacetKey) {
  draft.facets = draft.facets.includes(key)
    ? draft.facets.filter(item => item !== key)
    : [...draft.facets, key]
}

function moveFacet(index: number, delta: -1 | 1) {
  const target = index + delta
  if (target < 0 || target >= draft.facets.length) return
  const next = [...draft.facets]
  ;[next[index], next[target]] = [next[target], next[index]]
  draft.facets = next
}

/**
 * 把输入框里的名字加成一个待建的维度，并直接选上。
 *
 * 与已有维度或待建维度同名时直接选上那一个；与普通的顶级标签同名时提示去标签面板
 * 把它设为维度——同一层不能再建一个同名标签。
 */
function addPendingFacet() {
  const name = newFacetName.value.trim()
  error.value = ''
  if (!name) return
  const same = candidates.value.find(item => item.name === name)
  if (same) {
    if (!draft.facets.includes(same.key)) draft.facets = [...draft.facets, same.key]
    newFacetName.value = ''
    return
  }
  if (tagStore.tags.some(tag => tag.parent_id == null && tag.name === name)) {
    fail(`已经有叫“${name}”的顶级标签了。要用它当维度，回到它所在的工作区，在标签面板里右键它，选“设为浏览维度”。`)
    return
  }
  const used = [
    ...tagStore.tags.map(tag => tag.color).filter((color): color is string => !!color),
    ...draft.pending.map(item => item.color),
  ]
  const pending: PendingFacet = {
    key: `new:${++pendingSeq}`,
    name,
    color: pickDistinctColor(used, PRESET_COLORS),
    multi: true,
  }
  draft.pending = [...draft.pending, pending]
  draft.facets = [...draft.facets, pending.key]
  newFacetName.value = ''
}

// ── 编辑维度（浮层） ──

/** 正在编辑的维度；浮层只在它还在候选里时显示 */
const editingCandidate = computed<FacetCandidate | undefined>(() =>
  facetEdit.key === null ? undefined : candidates.value.find(item => item.key === facetEdit.key)
)

/** 浮层里的参数：取值个数、在用它的媒体库、除正在设置的库以外在用它的媒体库 */
const facetEditInfo = computed(() => {
  const item = editingCandidate.value
  if (!item || typeof item.key !== 'number') return { values: 0, usedBy: [] as string[], othersUsing: [] as string[] }
  const users = libraryStore.librariesUsingFacet(item.key)
  const self = libraryStore.dialog.libraryId
  return {
    values: libraryStore.valuesOf(item.key).length,
    usedBy: users.map(library => library.name),
    othersUsing: users.filter(library => library.id !== self).map(library => library.name),
  }
})

function resetFacetEdit() {
  facetEdit.key = null
  facetEdit.anchor = null
  facetEdit.busy = false
  facetEdit.error = ''
}

/**
 * 打开维度编辑浮层，挂在被点的那枚芯片上。
 *
 * @param key 维度的键
 * @param event 点击事件；用它找浮层要挂靠的芯片
 */
function openFacetEdit(key: FacetKey, event?: Event) {
  if (facetEdit.busy) return
  // 再点同一枚芯片的编辑按钮：收起
  if (facetEdit.key === key) {
    closeFacetEdit()
    return
  }
  const target = (event?.currentTarget ?? null) as HTMLElement | null
  facetEdit.anchor = (target?.closest('.facet-chip') as HTMLElement | null) ?? target
  facetEdit.key = key
  facetEdit.error = ''
}

function closeFacetEdit() {
  if (facetEdit.busy) return
  resetFacetEdit()
}

/**
 * 维度改名时的重名检查。
 *
 * 与其他维度（已建成的或待建的）同名不行；待建的维度与普通顶级标签同名也不行，
 * 与 addPendingFacet 的规则一致。已建成的维度与普通标签是否冲突由后端判定（409）。
 *
 * @param name 新名字
 * @param key 正在改名的维度
 * @returns 不能用时的原因；能用时为空串
 */
function facetNameClash(name: string, key: FacetKey): string {
  if (candidates.value.some(item => item.key !== key && item.name === name)) {
    return `已经有叫“${name}”的维度了，换一个名字。`
  }
  if (typeof key === 'string' && tagStore.tags.some(tag => tag.parent_id == null && tag.name === name)) {
    return `已经有叫“${name}”的顶级标签了。要用它当维度，回到它所在的工作区，在标签面板里右键它，选“设为浏览维度”。`
  }
  return ''
}

/**
 * 保存浮层里的名称与取值能否交叉。
 *
 * 待建的维度只改草稿；已建成的维度改标签本身（全局标签，用到它的媒体库都会跟着变），
 * 只发变了的字段。切换为不可交叉时不删除任何已有关联，之后给文件再加取值时才替换。
 * 维度类型不在这里改：已有的人物维度保持人物，已有的分类维度保持分类。
 *
 * @param payload 新名称与取值能否交叉；multi 省略时不改
 */
async function saveFacetEdit(payload: { name: string; multi?: boolean }) {
  const item = editingCandidate.value
  if (!item || facetEdit.busy) return
  facetEdit.error = ''
  const name = payload.name.trim()
  if (!name) {
    facetEdit.error = '给维度起个名字。'
    return
  }
  // 只在名字变了时查重：历史数据里的同名维度不妨碍只改取值规则
  const clash = name !== item.name ? facetNameClash(name, item.key) : ''
  if (clash) {
    facetEdit.error = clash
    return
  }

  const multi = payload.multi ?? item.multi
  if (typeof item.key === 'string') {
    const key = item.key
    draft.pending = draft.pending.map(pending => (pending.key === key ? { ...pending, name, multi } : pending))
    closeFacetEdit()
    return
  }

  const updates: UpdateTagRequest = {}
  if (name !== item.name) updates.name = name
  if (multi !== item.multi) updates.facet_multi = multi
  if (!Object.keys(updates).length) {
    closeFacetEdit()
    return
  }
  facetEdit.busy = true
  try {
    await tagStore.updateTag(item.key, updates)
  } catch (err) {
    console.error('Failed to update facet:', err)
    facetEdit.error = reasonOf(err, '维度没有保存成功，请重试。')
    return
  } finally {
    facetEdit.busy = false
  }
  closeFacetEdit()
}

/**
 * 删除浮层里的维度。
 *
 * 待建的维度直接从草稿里去掉。已建成的维度连同全部取值一起删除（文件上的这些标签随之移除，
 * 文件本身不动），走与标签面板相同的批量删除；引用它的媒体库随外键级联失去这个维度，
 * 所以之后重取库清单，各标签页过滤条件里的被删标签也一并去掉。
 */
async function deleteEditingFacet() {
  const item = editingCandidate.value
  if (!item || facetEdit.busy) return
  const key = item.key
  if (typeof key === 'string') {
    draft.pending = draft.pending.filter(pending => pending.key !== key)
    draft.facets = draft.facets.filter(facet => facet !== key)
    closeFacetEdit()
    return
  }

  facetEdit.busy = true
  facetEdit.error = ''
  let deletedIds: number[]
  try {
    deletedIds = (await tagStore.deleteMany([key], 'descendants')).deleted_ids
  } catch (err) {
    console.error('Failed to delete facet:', err)
    facetEdit.error = reasonOf(err, '维度没有删除成功，请重试。')
    facetEdit.busy = false
    return
  }
  facetEdit.busy = false
  draft.facets = draft.facets.filter(facet => facet !== key)
  closeFacetEdit()
  ElMessage.success(`已删除维度“${item.name}”`)

  // 已加载文件上的标签 deleteMany 已经去掉了；这里去掉各标签页过滤条件里的
  const staleTabId = fileStore.purgeDeletedTags(deletedIds.length ? deletedIds : [key])
  try {
    await libraryStore.loadLibraries(true)
  } catch (err) {
    console.error('Failed to reload media libraries:', err)
  }
  // 库清单到位后再收：停在媒体库里的标签页按新的维度列表收回位置
  fileStore.queueLibraryRefresh()
  if (staleTabId) {
    try {
      await fileStore.reloadCurrentView(staleTabId)
    } catch (err) {
      console.error('Failed to reload the current view:', err)
    }
  }
}

// 输入法组合期间的回车是选字，不是提交
function handleNewFacetEnter(event: Event | KeyboardEvent) {
  if ((event as KeyboardEvent).isComposing) return
  event.preventDefault()
  addPendingFacet()
}

function handleNameEnter(event: Event | KeyboardEvent) {
  if ((event as KeyboardEvent).isComposing) return
  event.preventDefault()
  void save()
}

/**
 * 把待建的维度建成标签（一律是分类维度，取值能否交叉按草稿）。
 *
 * 建好一个就把草稿里的键换成真实的标签 id：后面的保存失败了再点一次保存，
 * 不会把已经建好的维度再建一遍。
 *
 * @returns 维度标签 id，按维度条上的顺序
 */
async function materializeFacets(): Promise<number[]> {
  for (const key of [...draft.facets]) {
    if (typeof key === 'number') continue
    const pending = draft.pending.find(item => item.key === key)
    if (!pending) continue
    // 维度是全局标签（媒体库可以跨工作区），不带工作区
    const tag = await tagStore.createTag(
      pending.name,
      pending.color,
      undefined,
      undefined,
      undefined,
      null,
      NEW_FACET_KIND,
      pending.multi
    )
    draft.facets = draft.facets.map(item => (item === key ? tag.id : item))
    draft.pending = draft.pending.filter(item => item.key !== key)
  }
  return draft.facets.filter((key): key is number => typeof key === 'number')
}

async function save() {
  if (submitting.value || confirmingDelete.value || facetEdit.busy) return
  error.value = ''
  const name = draft.name.trim()
  if (!name) {
    focusName()
    return fail('给媒体库起个名字。')
  }
  if (libraries.value.some(item => item.id !== libraryStore.dialog.libraryId && item.name === name)) {
    focusName()
    return fail(`已经有叫“${name}”的媒体库了，换一个名字。`)
  }
  if (!draft.roots.length) return fail('至少选一个范围：一个工作区，或工作区里的目录。')
  if (!draft.types.length) return fail('至少收录一种文件类型。')
  if (!draft.facets.length) return fail('至少选一个浏览维度，否则这个库和“全部文件”没有区别。')

  submitting.value = true
  try {
    const facetIds = await materializeFacets()
    const body = {
      name,
      roots: outermostRoots(draft.roots),
      card_style: draft.card,
      media_types: [...draft.types],
      facet_ids: facetIds,
    }
    if (isNew.value) {
      const library = await libraryStore.createLibrary(body)
      libraryStore.closeDialog()
      await fileStore.openLibrary(library.id)
      ElMessage.success(`已创建媒体库“${name}”`)
    } else if (editing.value) {
      await libraryStore.updateLibrary(editing.value.id, body)
      libraryStore.closeDialog()
      ElMessage.success(`已保存“${name}”的设置`)
    }
  } catch (err) {
    console.error('Failed to save media library:', err)
    fail(reasonOf(err, isNew.value ? '媒体库没有建成，请重试。' : '设置没有保存成功，请重试。'))
  } finally {
    submitting.value = false
  }
}

// ── 删除媒体库 ──

/**
 * 删除预览的状态：loading 正在向后端要，ready 已拿到，failed 没拿到（给兜底说明，照样允许删除）。
 * 预览由后端按与实际删除同一份计划算，确认条据此写明会删掉什么。
 */
const deletePreviewState = ref<{ status: 'idle' | 'loading' | 'ready' | 'failed'; data: LibraryDeletePreview | null }>({
  status: 'idle',
  data: null,
})
// 最近一次预览请求的序号：取消或重新打开后，晚到的旧响应不再写回
let previewSeq = 0

/** 预览还没到：删除按钮先禁用 */
const previewLoading = computed(() => deletePreviewState.value.status === 'loading')

/** 进入删除确认态，并向后端要删除预览 */
async function startDelete() {
  const library = editing.value
  if (!library || submitting.value) return
  error.value = ''
  confirmingDelete.value = true
  const seq = ++previewSeq
  deletePreviewState.value = { status: 'loading', data: null }
  try {
    const data = await libraryApi.deletePreview(library.id)
    if (seq === previewSeq) deletePreviewState.value = { status: 'ready', data }
  } catch (err) {
    console.error('Failed to load the delete preview:', err)
    if (seq === previewSeq) deletePreviewState.value = { status: 'failed', data: null }
  }
}

function cancelDelete() {
  confirmingDelete.value = false
  previewSeq++
}

/** 确认条的说明：按后端的删除预览写；还没拿到时写「正在统计」 */
const deleteText = computed(() => {
  const library = editing.value
  if (!library) return ''
  const state = deletePreviewState.value
  if (state.status === 'idle' || state.status === 'loading') return `删除“${library.name}”这个媒体库？正在统计…`
  return describeLibraryDeletion(library.name, state.status === 'ready' ? state.data : null)
})

/**
 * 删除成功的提示，按后端实际删掉的数量写。
 *
 * @param name 媒体库名称
 * @param result 删除结果
 * @returns 提示文字
 */
function deletedMessage(name: string, result: LibraryDeleteResult): string {
  const facets = result.deleted_facet_ids.length
  // 取值里既有被删维度的，也有共用维度下被清空的，这里只报总数，不归到维度名下
  const values = result.deleted_tag_ids.length - facets
  const files = result.unlinked_files ?? 0
  const removed = [facets > 0 ? `${facets} 个维度` : '', values > 0 ? `${values} 个取值` : ''].filter(Boolean)
  const parts: string[] = []
  if (removed.length) parts.push(`共删除 ${removed.join('、')}`)
  if (files > 0) parts.push(`${files} 个文件的相关标签已移除`)
  return `已删除媒体库“${name}”` + (parts.length ? `，${parts.join('；')}` : '')
}

async function removeLibrary() {
  const library = editing.value
  if (!library || submitting.value) return
  submitting.value = true
  error.value = ''
  try {
    const result = await libraryStore.removeLibrary(library.id)
    libraryStore.closeDialog()
    ElMessage.success(deletedMessage(library.name, result))
  } catch (err) {
    console.error('Failed to delete media library:', err)
    confirmingDelete.value = false
    fail(reasonOf(err, '删除没有成功，请重试。'))
  } finally {
    submitting.value = false
  }
}

// 放在最后：起草要用到上面定义的各个计算属性
watch(() => libraryStore.dialog.open, open => {
  if (open) initDraft()
  else if (!facetEdit.busy) resetFacetEdit()
}, { immediate: true })

// 弹窗开着时库被别处删掉了（另一个标签页、或者导入覆盖），就没什么可设置的了
watch(editing, library => {
  if (libraryStore.dialog.open && !isNew.value && !library && !submitting.value) libraryStore.closeDialog()
})
</script>

<style scoped>
.dialog-body {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

.field {
  min-width: 0;
}

.field-label {
  display: block;
  margin: 0 0 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--color-text-primary);
}

.field-error {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--color-danger);
  animation: th-rise-in var(--motion-base) var(--ease-out);
}

/* ── 范围目录 ── */
.root-select {
  width: 100%;
}

.root-option {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.root-option-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.root-option-count {
  flex-shrink: 0;
  font-size: 12px;
  color: var(--color-text-tertiary);
  font-variant-numeric: tabular-nums;
}

.root-option-note {
  flex-shrink: 0;
  padding: 0 6px;
  border-radius: 999px;
  font-size: 11px;
  line-height: 18px;
  color: var(--color-text-secondary);
  background: var(--color-bg-secondary);
}

/* ── 收录类型 ── */
.type-choices {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.type-choice {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  padding: 0 12px;
  border: 1px solid var(--color-border);
  border-radius: 15px;
  font-size: 13px;
  color: var(--color-text-secondary);
  transition:
    border-color var(--motion-fast) ease,
    background-color var(--motion-fast) ease,
    color var(--motion-fast) ease;
}

.type-choice:hover {
  border-color: color-mix(in srgb, var(--color-accent) 50%, transparent);
}

.type-choice.on {
  border-color: var(--color-accent);
  background: var(--color-accent-light);
  color: var(--color-text-primary);
}

/* ── 卡片样式 ── */
/* 全部比例排在一行，等宽；每项是比例图标加「宽:高」数字 */
.style-choices {
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 8px;
}

.style-choice {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-width: 0;
  height: 32px;
  padding: 0 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  font-size: 13px;
  color: var(--color-text-secondary);
  transition:
    border-color var(--motion-fast) ease,
    background-color var(--motion-fast) ease,
    color var(--motion-fast) ease;
}

.style-choice:hover {
  border-color: color-mix(in srgb, var(--color-accent) 50%, transparent);
}

.style-choice.on {
  border-color: var(--color-accent);
  background: var(--color-accent-light);
  color: var(--color-text-primary);
}

.style-ratio {
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

/* 比例图标：尺寸由 shapeStyle 按比例给出 */
.shape {
  flex-shrink: 0;
  border-radius: 2px;
  background: linear-gradient(160deg, #33415a, #7b8bb0);
}

/* ── 浏览维度 ── */
.facet-choices {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

/* 芯片外层带边框与底色；里面是「切换选中」与「编辑」两个按钮 */
.facet-chip {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  height: 32px;
  border: 1px solid color-mix(in srgb, var(--fc) 30%, transparent);
  border-radius: 16px;
  background: color-mix(in srgb, var(--fc) 6%, transparent);
  font-size: 13px;
  color: color-mix(in srgb, var(--fc) 72%, var(--color-text-primary));
  transition:
    background-color var(--motion-fast) ease,
    border-color var(--motion-fast) ease;
}

.facet-chip:hover {
  border-color: color-mix(in srgb, var(--fc) 60%, transparent);
}

/* 待建的维度（保存时才建成标签）：虚线边框 */
.facet-chip.pending {
  border-style: dashed;
  border-color: color-mix(in srgb, var(--fc) 65%, transparent);
}

.facet-chip.on {
  background: var(--fc);
  border-color: var(--fc);
  color: #fff;
}

.facet-chip.on.pending {
  border-color: color-mix(in srgb, #fff 60%, var(--fc));
}

.facet-choice {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  height: 100%;
  padding: 0 2px 0 12px;
  border-radius: 16px 0 0 16px;
}

.facet-chip.on .facet-choice {
  padding-left: 7px;
}

.facet-choice:focus-visible,
.facet-edit-btn:focus-visible {
  outline: 2px solid var(--fc);
  outline-offset: 1px;
}

.facet-chip.on .facet-choice:focus-visible,
.facet-chip.on .facet-edit-btn:focus-visible {
  outline-color: #fff;
  outline-offset: -2px;
}

.facet-choice .order {
  min-width: 18px;
  height: 18px;
  display: grid;
  place-items: center;
  border-radius: 50%;
  background: rgba(255, 255, 255, 0.28);
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.facet-name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 取值不可交叉的维度：名字后面一个小方块「单」 */
.facet-mode-mark {
  flex-shrink: 0;
  display: grid;
  place-items: center;
  min-width: 16px;
  height: 16px;
  padding: 0 3px;
  border: 1px solid color-mix(in srgb, var(--fc) 50%, transparent);
  border-radius: 4px;
  font-size: 10px;
  font-weight: 600;
  line-height: 1;
}

.facet-chip.on .facet-mode-mark {
  border-color: rgba(255, 255, 255, 0.6);
  background: rgba(255, 255, 255, 0.18);
}

/* 编辑按钮：悬停或聚焦到芯片上、或浮层正开着时才显现；触屏没有悬停，一直显示 */
.facet-edit-btn {
  flex-shrink: 0;
  width: 22px;
  height: 22px;
  margin: 0 4px 0 2px;
  display: grid;
  place-items: center;
  border-radius: 50%;
  opacity: 0;
  transition:
    opacity var(--motion-fast) ease,
    background-color var(--motion-fast) ease;
}

.facet-chip:hover .facet-edit-btn,
.facet-chip:focus-within .facet-edit-btn,
.facet-chip.editing .facet-edit-btn {
  opacity: 1;
}

.facet-edit-btn:hover,
.facet-chip.editing .facet-edit-btn {
  background: color-mix(in srgb, var(--fc) 16%, transparent);
}

.facet-chip.on .facet-edit-btn:hover,
.facet-chip.on.editing .facet-edit-btn {
  background: rgba(255, 255, 255, 0.24);
}

@media (hover: none) {
  .facet-edit-btn {
    opacity: 1;
  }
}

.facet-order {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 10px;
  margin-top: 10px;
  font-size: 12px;
  color: var(--color-text-secondary);
}

.order-label {
  color: var(--color-text-tertiary);
}

.order-item {
  display: inline-flex;
  align-items: center;
  gap: 2px;
  padding: 2px;
  border-radius: 12px;
  background: var(--color-bg-tertiary);
}

.order-name {
  padding: 0 4px;
  max-width: 10em;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--color-text-primary);
}

.order-move {
  width: 20px;
  height: 20px;
  display: grid;
  place-items: center;
  border-radius: 50%;
  color: var(--color-text-secondary);
  transition:
    background-color var(--motion-fast) ease,
    color var(--motion-fast) ease;
}

.order-move:hover:not(:disabled) {
  background: var(--color-bg-primary);
  color: var(--color-accent);
}

.order-move:disabled {
  opacity: 0.3;
  cursor: default;
}

.new-facet {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 10px;
}

.new-facet .el-input {
  flex: 1;
  min-width: 0;
}

/* ── 底部 ── */
.dialog-foot {
  display: flex;
  align-items: center;
  gap: 8px;
}

.dialog-foot .el-button + .el-button {
  margin-left: 0;
}

.spacer {
  flex: 1;
}

.confirm-block {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.confirm-actions {
  display: flex;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 8px;
}

.confirm-actions .el-button + .el-button {
  margin-left: 0;
}

.confirm-text {
  margin: 0;
  font-size: 13px;
  line-height: 1.5;
  text-align: left;
  color: var(--color-text-secondary);
}

/* 窄窗口里五种比例仍排在一行，只收紧间隔与内边距 */
@media (max-width: 520px) {
  .style-choices {
    gap: 4px;
  }

  .style-choice {
    gap: 4px;
    padding: 0 4px;
  }
}
</style>

<style>
/* 范围树的勾选外观。el-tree-select 的下拉传送到了 body 下面，scoped 样式管不到，所以写在这个全局样式块里。
 * 节点的 is-inherited / is-partial 由 FOLDER_PROPS.class 按已选范围给出；
 * 只作用于节点自己那一行（> .el-tree-node__content），不往它的子节点上传 */

/* 随上级选中：画成已勾选，稍淡一些，与直接选中的区分开；不能单独取消，但不显示成灰色的不可用 */
.library-root-popper .el-tree-node.is-inherited > .el-tree-node__content .el-checkbox__input .el-checkbox__inner {
  background-color: var(--el-color-primary);
  border-color: var(--el-color-primary);
  opacity: 0.5;
  cursor: default;
}

.library-root-popper .el-tree-node.is-inherited > .el-tree-node__content .el-checkbox__input .el-checkbox__inner::after {
  border-color: var(--el-color-white);
  transform: translate(-45%, -60%) rotate(45deg) scaleY(1);
  cursor: default;
}

.library-root-popper .el-tree-node.is-inherited > .el-tree-node__content .el-checkbox,
.library-root-popper .el-tree-node.is-inherited > .el-tree-node__content .el-checkbox__input {
  cursor: default;
}

.library-root-popper .el-tree-node.is-inherited > .el-tree-node__content .el-select-dropdown__item.is-disabled {
  color: var(--el-text-color-regular);
  cursor: default;
}

/* 部分子目录被选：画成半选（横杠），与自己被直接选中的对勾区分开 */
.library-root-popper .el-tree-node.is-partial > .el-tree-node__content .el-checkbox__input:not(.is-checked) .el-checkbox__inner {
  background-color: var(--el-color-primary);
  border-color: var(--el-color-primary);
}

.library-root-popper .el-tree-node.is-partial > .el-tree-node__content .el-checkbox__input:not(.is-checked) .el-checkbox__inner::before {
  content: '';
  position: absolute;
  top: 5px;
  left: 0;
  right: 0;
  display: block;
  height: 2px;
  background-color: var(--el-color-white);
  transform: scale(0.5);
}

.library-root-popper .el-tree-node.is-partial > .el-tree-node__content .el-checkbox__input:not(.is-checked) .el-checkbox__inner::after {
  display: none;
}
</style>
