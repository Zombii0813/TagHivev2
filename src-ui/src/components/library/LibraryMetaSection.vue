<template>
  <!-- 详情栏的媒体信息区：小封面图与片名年份、每个维度一行取值、其余标签，下方是照片墙（UI-09-08）。
       媒体库模式下代替普通的标签区 -->
  <section class="library-meta-section">
    <!-- 多选时详情仍跟随最后点选的那一个，这里只说一起改的入口在哪里 -->
    <p v-if="selectedCount >= 2" class="multi-note">
      已选 {{ selectedCount }} {{ wording.unit }}，这里显示最后点选的一{{ wording.unit }}。要一起添加，用上方的操作条。
    </p>

    <h4 class="section-title">媒体信息</h4>

    <div class="meta-top">
      <!-- 小封面图：显示当前封面，点击打开 DLG-19 更换或重置。
           默认封面是同目录同名图片（单片目录里也可以是 poster/cover/folder 图），没有时用文件自身的画面 -->
      <button
        type="button"
        class="mini-cover"
        :style="miniCoverStyle"
        :disabled="saving"
        :aria-label="`更换封面（当前：${coverSourceText}）`"
        :title="`更换封面（当前：${coverSourceText}）`"
        @click="coverPickerOpen = true"
      >
        <img
          v-if="customCoverUrl && !customCoverBroken"
          :key="customCoverUrl"
          :src="customCoverUrl"
          alt=""
          draggable="false"
          @error="customCoverBroken = true"
        />
        <ThumbnailImage v-else-if="!customCoverUrl && hasOwnFrame" :file="file" size="medium-fit" />
        <el-icon v-else :size="18"><Picture /></el-icon>
        <span class="mini-cover-mask" aria-hidden="true">更换</span>
      </button>

      <div class="meta-main">
        <!-- 片名与年份：平时是一行标题加一个编辑按钮，编辑时原地换成两个输入框；没有片名时显示去掉扩展名的文件名 -->
        <form
          v-if="editing"
          class="meta-form"
          @submit.prevent="saveMeta"
          @keydown.esc.stop.prevent="cancelEdit"
        >
          <el-input
            ref="titleInputRef"
            v-model="draft.title"
            :placeholder="`${titleLabel}，留空则显示文件名`"
            :aria-label="titleLabel"
            :disabled="saving"
            maxlength="200"
            autocomplete="off"
          />
          <div class="meta-form-row">
            <el-input
              class="year-input"
              :model-value="draft.year"
              placeholder="年份"
              aria-label="年份"
              inputmode="numeric"
              maxlength="4"
              autocomplete="off"
              :disabled="saving"
              @update:model-value="setYear"
            />
            <el-button type="primary" size="small" native-type="submit" :loading="saving">保存</el-button>
            <el-button size="small" :disabled="saving" @click="cancelEdit">取消</el-button>
          </div>
          <p v-if="metaError" class="meta-error" role="alert">{{ metaError }}</p>
        </form>
        <div v-else class="meta-head">
          <div class="meta-title">
            {{ displayTitle }}<span v-if="file.year" class="meta-year">（{{ file.year }}）</span>
          </div>
          <button
            type="button"
            class="icon-btn"
            :aria-label="`修改${titleLabel}和年份`"
            :title="`修改${titleLabel}和年份`"
            @click="startEdit"
          >
            <el-icon :size="14"><EditPen /></el-icon>
          </button>
        </div>
      </div>
    </div>

    <div class="mi-grid">
      <!-- 每个维度一行：这个文件在该维度下的取值，行尾的「添加」在按钮下方弹出取值小弹窗。
           不可交叉的维度只有一个取值：已有取值时入口写作「更换」，选新值后替换原有的 -->
      <template v-for="row in rows" :key="row.facet.id">
        <div
          class="mi-label"
          :style="{ '--fc': row.color }"
          :title="row.exclusive ? `${row.facet.name}（取值不可交叉，一个文件只有一个）` : row.facet.name"
        >
          <i aria-hidden="true"></i><span>{{ row.facet.name }}</span>
        </div>
        <div class="mi-values" :class="{ conflict: row.conflict }" :style="{ '--fc': row.color }">
          <span
            v-for="tag in row.tags"
            :key="tag.id"
            class="chip"
            @mouseenter="hoveredChip = { tag, facet: row.facet, el: $event.currentTarget as HTMLElement }"
            @mouseleave="hoveredChip = null"
          >
            <button
              type="button"
              class="chip-name"
              :title="`查看“${tag.name}”名下的全部${wording.noun}`"
              @click="openTag(tag)"
            >{{ tag.name }}</button>
            <button
              type="button"
              class="chip-x"
              :disabled="busy"
              :aria-label="`移除${tag.name}`"
              :title="`移除${tag.name}`"
              @click="emit('remove-tag', tag)"
            >
              <el-icon :size="10"><Close /></el-icon>
            </button>
          </span>
          <button
            type="button"
            class="chip-add"
            :class="{ on: addingFacet?.id === row.facet.id }"
            aria-haspopup="dialog"
            :aria-expanded="addingFacet?.id === row.facet.id"
            :aria-label="`${row.addText}${row.facet.name}`"
            @click="toggleAdd(row.facet, $event)"
          >{{ row.addText }}</button>
          <!-- 历史数据：切换为不可交叉之前留下的多个取值，不自动去掉，在这里标出来 -->
          <p v-if="row.conflict" class="mi-conflict" role="note">
            {{ row.facet.name }}的取值不可交叉，请移除多余的
          </p>
        </div>
      </template>

      <!-- 其他标签：文件上不属于任何媒体库的普通标签（文件所在工作区与全局的）。
           别的媒体库的维度取值、直接挂着的维度、别的工作区的标签（历史数据）不在这里显示，编辑时原样保留 -->
      <div class="mi-label plain"><span>其他标签</span></div>
      <div class="mi-values plain">
        <span
          v-for="item in otherTags"
          :key="item.tag.id"
          class="chip"
          :style="{ '--fc': item.color }"
        >
          <span class="chip-name">{{ item.label }}</span>
          <button
            type="button"
            class="chip-x"
            :disabled="busy"
            :aria-label="`移除${item.tag.name}`"
            :title="`移除${item.tag.name}`"
            @click="emit('remove-tag', item.tag)"
          >
            <el-icon :size="10"><Close /></el-icon>
          </button>
        </span>
        <button type="button" class="chip-add" @click="emit('edit-tags')">编辑</button>
      </div>

    </div>

    <!-- 照片墙（UI-09-08）：添加照片（本地或粘贴），设为封面，点开看大图（DLG-21） -->
    <MediaStillStrip
      :file-id="file.id"
      :file-name="file.name"
      :cover-path="file.cover_custom ? file.cover_path : null"
      @set-cover="changeCover"
    />

    <!-- 光标停在取值上时浮现它的封面 -->
    <ValueCoverPopup
      :tag="hoveredChip?.tag ?? null"
      :facet="hoveredChip?.facet ?? null"
      :anchor="hoveredChip?.el ?? null"
      placement="top"
    />

    <!-- 维度取值的浮动小弹窗：挂到 body 上（详情栏会滚动、抽屉会裁剪），贴在被点的「添加」按钮下方。
         搜索框 + 已有取值点选，输入不存在的名字时末尾出现「新建取值」；不可交叉的维度选中即替换 -->
    <el-popover
      ref="valuePopoverRef"
      :visible="!!addingRow"
      :virtual-ref="addAnchor"
      virtual-triggering
      placement="bottom-start"
      :width="260"
      popper-class="meta-value-popover"
    >
      <div
        v-if="addingRow"
        ref="addBodyRef"
        class="meta-popover-body"
        :style="{ '--fc': addingRow.color }"
      >
        <div class="meta-popover-title">{{ addingTitle }}</div>
        <p v-if="addingRow.exclusive" class="meta-popover-note">
          {{ addingRow.facet.name }}的取值不可交叉：选中的会替换原有的
        </p>
        <ValuePicker
          :key="addingRow.facet.id"
          :facet="addingRow.facet"
          :file-ids="pickerFileIds"
          :exclude="addingRow.exclude"
          :label="addingTitle"
          placeholder="搜索已有的，或输入新名字"
          @close="closeAdd(true)"
          @assigned="handleAssigned"
        />
      </div>
    </el-popover>

    <CoverPickerDialog
      v-model="coverPickerOpen"
      title="更换封面"
      :workspace="pickerWorkspace"
      :workspaces="libraryWorkspaces"
      :initial-path="fileFolder"
      :ratio="coverRatio"
      uploadable
      resettable
      :can-reset="canResetCover"
      @pick="changeCover"
      @reset="changeCover(null)"
    />
  </section>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { Close, EditPen, Picture } from '@element-plus/icons-vue'
import { fileApi } from '../../api/files'
import { thumbnailApi } from '../../api/thumbnails'
import { useAppStore } from '../../stores/app'
import { useFileStore } from '../../stores/files'
import { useLibraryStore } from '../../stores/library'
import { isExclusiveFacet, useTagStore } from '../../stores/tags'
import type { FileSummary, MediaLibrary, MediaMetaUpdate, Tag } from '../../types'
import {
  cardStyleSpec, fileStem, isOutsideFileWorkspace, libraryWording, toPosixPath, workspaceOfPath, workspacesOfRoots,
} from '../../utils/libraryDisplay'
import { parseMediaYear } from '../../utils/mediaName'
import type { AssignedPayload } from '../../utils/valuePicker'
import ThumbnailImage from '../ThumbnailImage.vue'
import CoverPickerDialog from './CoverPickerDialog.vue'
import MediaStillStrip from './MediaStillStrip.vue'
import ValueCoverPopup from './ValueCoverPopup.vue'
import ValuePicker from './ValuePicker.vue'

const props = defineProps<{
  /** 详情栏正在显示的文件（最后点选的那一个） */
  file: FileSummary
  /** 标签页当前所在的媒体库 */
  library: MediaLibrary
  /** 选中了多少个文件：两个以上时提示这里只管最后点选的那一个 */
  selectedCount: number
  /** 外层正在提交标签改动：期间不再接受移除 */
  busy?: boolean
}>()

const emit = defineEmits<{
  /** 移除这个文件上的一个标签（确认与提交由详情栏负责） */
  'remove-tag': [tag: Tag]
  /** 打开详情栏原有的标签编辑弹窗 */
  'edit-tags': []
}>()

const fileStore = useFileStore()
const libraryStore = useLibraryStore()
const tagStore = useTagStore()

const wording = computed(() => libraryWording(props.library.card_style, props.library.media_types))
// 海报样式的库说「片名」，其余样式的库说「标题」
const titleLabel = computed(() => (props.library.card_style === 'poster' ? '片名' : '标题'))
const displayTitle = computed(() => props.file.title || fileStem(props.file.name))

// ── 每个维度一行 ──

/**
 * 维度行：这个文件挂在该维度下的标签（取值本身，或取值的后代），以及它们归属的取值。
 *
 * tags 是行里显示的小块（历史深层标签也单独列出、可以移除）；values 是按所属取值去重后的取值，
 * 同一取值和它下面的深层标签只算一个（与后端 count_multi_value_files 的口径一致）。
 * 不可交叉的维度（exclusive）已有取值时入口写作「更换」；带着多个不同的取值（conflict，
 * 切换为不可交叉之前留下的）时标出提示，选择器也列出这些取值，选其中一个即只保留它。
 */
const rows = computed(() => {
  const places = libraryStore.placesOf(props.library)
  const tagMap = tagStore.tagMap
  return libraryStore.facetsOf(props.library).map(facet => {
    const tags = props.file.tag_ids.flatMap(id => {
      const place = places.get(id)
      const tag = place && place.facetId === facet.id && place.valueId !== null ? tagMap.get(id) : undefined
      return tag ? [tag] : []
    })
    const values = libraryStore.fileValuesOf(props.library, props.file.tag_ids, facet.id)
    const exclusive = isExclusiveFacet(facet)
    // 按取值数而不是标签数判定：取值 A 加上 A 的历史深层标签仍只是一个取值
    const conflict = exclusive && values.length > 1
    const own = new Set(tags.map(tag => tag.id))
    return {
      facet,
      color: facet.color || 'var(--color-accent)',
      tags,
      values,
      exclusive,
      conflict,
      addText: exclusive && values.length ? '更换' : '添加',
      exclude: conflict ? props.file.tag_ids.filter(id => !own.has(id)) : props.file.tag_ids,
    }
  })
})

/** 光标停在哪个取值上，旁边浮现它的封面 */
const hoveredChip = ref<{ tag: Tag; facet: Tag; el: HTMLElement } | null>(null)
// 取值被移除、换了文件时小块随之消失，不会再有移出事件
watch(rows, () => { hoveredChip.value = null })

/**
 * 其他标签：文件上不属于任何媒体库的普通标签（文件所在工作区与全局的）。
 *
 * 维度与取值一律不列，包括别的媒体库的取值和直接挂着的维度（历史数据）；
 * 别的工作区的标签（历史数据，例如文件挪到别的工作区之前挂上的）也不列，
 * 与详情栏编辑弹窗共用 isOutsideFileWorkspace 判定，两处列出的范围一致。
 * 这些关联在编辑弹窗保存时由详情栏原样并回去，要看就去对应的媒体库或工作区。
 */
const otherTags = computed(() => {
  const libraryIds = tagStore.libraryTagIds
  const tagMap = tagStore.tagMap
  const filePath = props.file.path ?? ''
  return props.file.tag_ids.flatMap(id => {
    if (libraryIds.has(id)) return []
    const tag = tagMap.get(id)
    if (!tag || isOutsideFileWorkspace(tag, filePath)) return []
    const parent = tag.parent_id != null ? tagMap.get(tag.parent_id) : undefined
    return [{
      tag,
      // 带上上级的名字，例如「系列：007」
      label: parent ? `${parent.name}：${tag.name}` : tag.name,
      color: tag.color || parent?.color || 'var(--color-text-tertiary)',
    }]
  })
})

// ── 维度取值的浮动小弹窗 ──

/** 正在添加取值的维度；为空时小弹窗收起 */
const addingFacet = ref<Tag | null>(null)
/** 小弹窗贴着的那个「添加」按钮 */
const addAnchor = ref<HTMLElement>()
const addBodyRef = ref<HTMLElement | null>(null)
// 只用到 element-plus 暴露的 popper 实例：行里多了取值小块、按钮挪了位置后让小弹窗重新贴上去
const valuePopoverRef = ref<{ popperRef?: { popperInstanceRef?: { update?: () => void } } } | null>(null)
// 打开选择器时固定下来的目标：等待接口期间即使点了别的文件，也只加给这一个
const pickerFileIds = ref<number[]>([])

/** 小弹窗对应的那一行；维度被移出这个库时为空，小弹窗随之收起 */
const addingRow = computed(() => {
  const facetId = addingFacet.value?.id
  return facetId == null ? undefined : rows.value.find(row => row.facet.id === facetId)
})

/** 小弹窗的标题：不可交叉且已有取值时是「更换」，其余是「添加」或「设置」 */
const addingTitle = computed(() => {
  const row = addingRow.value
  if (!row) return ''
  if (!row.exclusive) return `添加${row.facet.name}`
  // 只列去重后的取值名：历史深层标签算在所属取值名下，不另列
  return row.values.length
    ? `更换${row.facet.name}（现在是“${row.values.map(value => value.name).join('、')}”）`
    : `设置${row.facet.name}`
})

/**
 * 打开某个维度的取值小弹窗。
 *
 * @param facet 要添加取值的维度
 * @param anchor 小弹窗贴着的按钮
 */
function openAdd(facet: Tag, anchor: HTMLElement | undefined) {
  pickerFileIds.value = [props.file.id]
  addAnchor.value = anchor
  addingFacet.value = facet
}

/**
 * 收起取值小弹窗。
 *
 * @param restoreFocus 是否把焦点还给原来的「添加」按钮（按 Esc、换好取值时）
 */
function closeAdd(restoreFocus = false) {
  const anchor = addAnchor.value
  addingFacet.value = null
  if (restoreFocus) void nextTick(() => anchor?.focus())
}

/** 点「添加」：点的是正开着的那个就收起，否则在它下方打开 */
function toggleAdd(facet: Tag, event: MouseEvent) {
  if (addingFacet.value?.id === facet.id) closeAdd()
  else openAdd(facet, event.currentTarget as HTMLElement)
}

function handleAssigned(payload: AssignedPayload) {
  const facet = addingFacet.value
  if (!facet) return
  // 加上已有的取值，小块出现在这一行里就是反馈；新建了取值、或替换了原有的取值才多说一句
  if (payload.created) ElMessage.success(`已新建${facet.name}“${payload.name}”并添加`)
  else if (payload.replaced > 0) ElMessage.success(`已把${facet.name}换成“${payload.name}”`)
  // 不可交叉的维度只有一个取值：换好就收起小弹窗；可交叉的不关，可以接着加
  if (isExclusiveFacet(facet)) {
    closeAdd(true)
    return
  }
  void nextTick(() => valuePopoverRef.value?.popperRef?.popperInstanceRef?.update?.())
}

/** 点在小弹窗和它贴着的按钮之外：收起 */
function handleOutsidePointerDown(event: PointerEvent) {
  const target = event.target as Element | null
  if (!target || addBodyRef.value?.contains(target)) return
  // 小弹窗的内边距也算在里面
  if (typeof target.closest === 'function' && target.closest('.meta-value-popover')) return
  // 点的是正开着的那个「添加」：交给它的点击处理去收起，免得先收起又被点开
  if (addAnchor.value?.contains(target)) return
  closeAdd()
}

watch(addingFacet, facet => {
  if (typeof document === 'undefined') return
  document.removeEventListener('pointerdown', handleOutsidePointerDown, true)
  if (facet) document.addEventListener('pointerdown', handleOutsidePointerDown, true)
})
// 维度被移出这个库（库设置改了）：小弹窗贴着的那一行已经不在了
watch(() => !!addingFacet.value && !addingRow.value, gone => {
  if (gone) closeAdd()
})

onBeforeUnmount(() => {
  if (typeof document !== 'undefined') document.removeEventListener('pointerdown', handleOutsidePointerDown, true)
})

/** 点取值的名字：进这个取值的取值页（取值的后代则作为附加条件带上）；标签页已固定时开新标签页，标签页上的「返回」回到这一页 */
function openTag(tag: Tag) {
  void fileStore.applyLibraryTag(tag.id)
}

// ── 片名与年份 ──

const editing = ref(false)
const saving = ref(false)
const metaError = ref('')
const draft = reactive({ title: '', year: '' })
const titleInputRef = ref<{ focus: () => void } | null>(null)

function startEdit() {
  draft.title = props.file.title ?? ''
  draft.year = props.file.year ? String(props.file.year) : ''
  metaError.value = ''
  editing.value = true
  void nextTick(() => titleInputRef.value?.focus())
}

function cancelEdit() {
  if (saving.value) return
  editing.value = false
  metaError.value = ''
}

/** 年份只收数字，最多四位 */
function setYear(value: string) {
  draft.year = value.replace(/\D/g, '').slice(0, 4)
  metaError.value = ''
}

/**
 * 取接口错误里给用户看的那句话。
 *
 * @param error 接口抛出的错误
 * @returns 服务端给的原因；没有则为空串
 */
function errorDetail(error: unknown): string {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  return typeof detail === 'string' ? detail : ''
}

/**
 * 提交媒体信息的修改，并把服务端返回的结果回填到列表里。
 *
 * 失败时异常原样抛出，由调用方决定在哪里提示。
 *
 * @param body 要改的字段；省略的字段不动，null 表示清空
 */
async function submitMeta(body: MediaMetaUpdate) {
  saving.value = true
  try {
    const summary = await fileApi.updateMediaMeta(props.file.id, body)
    fileStore.applyMediaMeta(summary)
  } finally {
    saving.value = false
  }
}

async function saveMeta() {
  if (saving.value) return
  const title = draft.title.trim()
  const { year, error } = parseMediaYear(draft.year)
  if (error) {
    metaError.value = error
    return
  }
  // 什么都没改：不发请求
  if (title === (props.file.title ?? '') && year === (props.file.year ?? null)) {
    editing.value = false
    return
  }
  metaError.value = ''
  try {
    await submitMeta({ title: title || null, year })
    editing.value = false
    ElMessage.success(`${titleLabel.value}已保存`)
  } catch (error) {
    console.error('Failed to save media meta:', error)
    metaError.value = errorDetail(error) || '保存失败，请稍后重试'
  }
}

// ── 封面 ──

const coverPickerOpen = ref(false)

/** 文件所在的目录：选封面时从这里开始，封面图多半就在旁边 */
const fileFolder = computed(() => props.file.path.replace(/\\/g, '/').replace(/\/[^/]*$/, ''))

// 选封面在文件所在的工作区里选；媒体库可以跨工作区，不在任何已添加工作区里时退到文件所在目录
const pickerWorkspace = computed(() =>
  workspaceOfPath(props.file.path, useAppStore().workspaces) ?? toPosixPath(fileFolder.value)
)
/** 库的范围落在的工作区：选图时可以切过去找 */
const libraryWorkspaces = computed(() => workspacesOfRoots(props.library.roots, useAppStore().workspaces))

/**
 * 当前封面从哪里来，写在小封面图的提示里。
 *
 * 与后端 resolve_media_covers 的优先级一致：固定用视频画面（历史数据）> 手动指定的图片 >
 * 同目录同名图片或目录封面图 > 文件自身的画面（视频截图、图片本身）。
 */
const coverSourceText = computed(() => {
  const file = props.file
  if (file.cover_mode === 'thumbnail') return '视频画面'
  if (file.cover_custom) return '自定义图片'
  if (file.cover_path) return '目录里的图片'
  if (file.type === 'video') return '视频画面'
  if (file.type === 'image') return '图片本身'
  return '无'
})

/** 能否重置封面：手动指定过图片，或正在固定用视频画面（历史数据） */
const canResetCover = computed(() => !!props.file.cover_custom || props.file.cover_mode === 'thumbnail')

/** 文件自身有画面（图片、视频）：没有封面图时小封面图显示它的缩略图 */
const hasOwnFrame = computed(() => props.file.type === 'image' || props.file.type === 'video')

/** 封面图（手动指定的，或同目录同名图片）的缩略图地址；没有封面图时为空串 */
const customCoverUrl = computed(() =>
  props.file.cover_path ? thumbnailApi.getThumbnailUrlByPath(props.file.cover_path, 'medium-fit') : ''
)
/** 封面图载入失败：显示占位图标；换了封面图后重新尝试 */
const customCoverBroken = ref(false)
watch(customCoverUrl, () => { customCoverBroken.value = false })

/** 封面比例：库的卡片比例，选图后按它裁剪 */
const coverRatio = computed(() => cardStyleSpec(props.library.card_style).ratio)

/** 小封面图按库的卡片比例：高 60，过宽的比例（16:9 等）改为限宽 96 */
const miniCoverStyle = computed(() => {
  const [w, h] = coverRatio.value
  let height = 60
  let width = Math.round(height * w / h)
  if (width > 96) {
    width = 96
    height = Math.round(width * h / w)
  }
  return { width: `${width}px`, height: `${height}px` }
})

/**
 * 更换封面，或重置为默认封面。
 *
 * 重置（null）同时取消历史数据里的「固定用视频截图」，回到同目录同名图片，找不到时用文件自身的画面。
 *
 * @param path 选中的图片路径；null 表示恢复默认
 */
async function changeCover(path: string | null) {
  if (saving.value) return
  coverPickerOpen.value = false
  try {
    await submitMeta({ cover_path: path })
    ElMessage.success(path ? '封面已更换' : '封面已重置')
  } catch (error) {
    console.error('Failed to change cover:', error)
    ElMessage.error(errorDetail(error) || '封面修改失败，请稍后重试')
  }
}

</script>

<style scoped>
.library-meta-section {
  --fc: var(--color-text-tertiary);
}

.multi-note {
  margin: 0 0 12px;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--color-bg-tertiary);
  font-size: 12px;
  line-height: 1.6;
  color: var(--color-text-secondary);
}

/* 区块标题：与详情栏标签区（DetailPanel 的 .section-title）同一套字号与颜色 */
.section-title {
  margin: 0 0 10px;
  font-size: 12px;
  font-weight: 600;
  letter-spacing: 0.02em;
  color: var(--color-text-secondary);
}

/* ── 小封面图 + 片名与年份 ── */
.meta-top {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  margin-bottom: 12px;
}

.meta-main {
  flex: 1;
  min-width: 0;
}

/* 片名一行与编辑表单在封面图右边，不再自带下边距 */
.meta-main .meta-head,
.meta-main .meta-form {
  margin-bottom: 0;
}

.mini-cover {
  position: relative;
  display: grid;
  place-items: center;
  flex-shrink: 0;
  border-radius: 6px;
  background: var(--color-bg-tertiary);
  color: var(--color-text-tertiary);
  box-shadow: 0 1px 3px rgb(0 0 0 / 12%);
  overflow: hidden;
  cursor: pointer;
}

.mini-cover:disabled {
  cursor: default;
}

.mini-cover > img,
.mini-cover :deep(.thumb-image) {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
}

.mini-cover > img {
  object-fit: cover;
}

/* 悬停或键盘聚焦时盖一层「更换」 */
.mini-cover-mask {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  background: rgb(0 0 0 / 45%);
  color: #fff;
  font-size: 12px;
  opacity: 0;
  transition: opacity var(--motion-fast) ease;
}

.mini-cover:hover:not(:disabled) .mini-cover-mask,
.mini-cover:focus-visible .mini-cover-mask {
  opacity: 1;
}

.meta-head {
  display: flex;
  align-items: flex-start;
  gap: 4px;
  margin-bottom: 12px;
}

.meta-title {
  flex: 1;
  min-width: 0;
  font-size: 15px;
  font-weight: 600;
  line-height: 1.5;
  color: var(--color-text-primary);
  overflow-wrap: anywhere;
}

.meta-year {
  font-weight: 400;
  color: var(--color-text-secondary);
  font-variant-numeric: tabular-nums;
}

.icon-btn {
  display: grid;
  place-items: center;
  flex-shrink: 0;
  width: 24px;
  height: 24px;
  border-radius: 6px;
  color: var(--color-text-tertiary);
  transition:
    background-color var(--motion-fast) ease,
    color var(--motion-fast) ease;
}

.icon-btn:hover {
  background: var(--color-bg-hover);
  color: var(--color-accent);
}

.meta-form {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin-bottom: 12px;
}

.meta-form-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.meta-form-row .el-button + .el-button {
  margin-left: 0;
}

.year-input {
  width: 76px;
  flex-shrink: 0;
  font-variant-numeric: tabular-nums;
}

.meta-error {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--color-danger);
}

/* ── 维度行 ── */
/* 所有行共用一张网格：左列按最长的维度名对齐，右列放取值 */
.mi-grid {
  display: grid;
  grid-template-columns: fit-content(88px) minmax(0, 1fr);
  gap: 10px;
  align-items: start;
}

.mi-label {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  /* 与右边 26px 高的取值小块上下居中 */
  height: 26px;
  font-size: 13px;
  color: var(--color-text-secondary);
  white-space: nowrap;
}

.mi-label span {
  overflow: hidden;
  text-overflow: ellipsis;
}

.mi-label i {
  flex-shrink: 0;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--fc);
}

.mi-values {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
}

.chip {
  display: inline-flex;
  align-items: center;
  max-width: 100%;
  height: 26px;
  border: 1px solid color-mix(in srgb, var(--fc) 28%, transparent);
  border-radius: 13px;
  background: color-mix(in srgb, var(--fc) 8%, transparent);
  color: color-mix(in srgb, var(--fc) 72%, var(--color-text-primary));
  font-size: 12px;
  white-space: nowrap;
}

.chip-name {
  min-width: 0;
  height: 100%;
  padding: 0 4px 0 10px;
  overflow: hidden;
  text-overflow: ellipsis;
  line-height: 24px;
}

button.chip-name:hover {
  text-decoration: underline;
  text-underline-offset: 3px;
}

.chip-x {
  display: grid;
  place-items: center;
  flex-shrink: 0;
  width: 20px;
  height: 100%;
  border-radius: 0 13px 13px 0;
  opacity: 0.45;
  transition: opacity var(--motion-fast) ease;
}

.chip-x:hover:not(:disabled) {
  opacity: 1;
  background: color-mix(in srgb, var(--fc) 22%, transparent);
}

.chip-add {
  height: 26px;
  padding: 0 10px;
  border: 1px dashed color-mix(in srgb, var(--fc) 45%, transparent);
  border-radius: 13px;
  font-size: 12px;
  color: color-mix(in srgb, var(--fc) 72%, var(--color-text-primary));
  white-space: nowrap;
  transition: background-color var(--motion-fast) ease;
}

.chip-add:hover:not(:disabled) {
  border-style: solid;
  background: color-mix(in srgb, var(--fc) 10%, transparent);
}

.chip-add:disabled {
  opacity: 0.5;
}

/* 取值小弹窗开着：它贴着的那个「添加」按钮保持按下的样子 */
.chip-add.on {
  border-style: solid;
  background: color-mix(in srgb, var(--fc) 14%, transparent);
}

/* ── 维度取值的浮动小弹窗（挂在 body 上，scoped 样式照样作用于本模板的节点） ── */
.meta-popover-title {
  margin-bottom: 8px;
  font-size: 12px;
  font-weight: 600;
  line-height: 1.5;
  color: var(--color-text-secondary);
  overflow-wrap: anywhere;
}

.meta-popover-note {
  margin: -4px 0 8px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--color-text-tertiary);
}

/* 不可交叉的维度带着多个取值（历史数据）：取值底下一行提示 */
.mi-values.conflict .chip {
  border-color: color-mix(in srgb, var(--color-warning) 55%, transparent);
}

.mi-conflict {
  flex-basis: 100%;
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: color-mix(in srgb, var(--color-warning) 80%, var(--color-text-primary));
}

.mini-cover:focus-visible,
.icon-btn:focus-visible,
.chip-name:focus-visible,
.chip-x:focus-visible,
.chip-add:focus-visible {
  outline: 2px solid var(--color-accent);
  outline-offset: 1px;
}
</style>
