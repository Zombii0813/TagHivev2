<template>
  <!-- 取值页头：这是谁（或哪个分类）、名下有多少、同一个名字在别的维度下还有没有 -->
  <header class="library-value-head" :style="{ '--fc': color }">
    <FacetAvatar
      v-if="isPerson"
      :name="value.name"
      :cover-path="value.cover_path"
      :size="108"
    />
    <CoverMosaic v-else class="head-mosaic" :files="coverFiles" :cover-path="value.cover_path" />

    <div class="value-head-body">
      <!-- 重命名：标题原地换成输入框。改的是标签本身，不是只在这个库里换个叫法 -->
      <template v-if="renaming">
        <input
          ref="renameInputRef"
          v-model="renameDraft"
          class="rename-input"
          type="text"
          maxlength="100"
          autocomplete="off"
          spellcheck="false"
          :aria-label="`${facet.name}的新名字`"
          :readonly="busy"
          @keydown="handleRenameKeydown"
        />
        <div class="value-sub">
          <el-button type="primary" size="small" :loading="busy" @click="saveRename">保存</el-button>
          <el-button size="small" :disabled="busy" @click="cancelRename">取消</el-button>
          <span>改的是标签本身，{{ ownText }}上的名字会一起变。</span>
        </div>
      </template>
      <template v-else>
        <h2 :title="value.name">{{ value.name }}</h2>
        <div class="value-sub">
          <span class="kind-pill">{{ facet.name }}</span>
          <span v-if="total !== null" class="value-total">{{ total }} {{ wording.unit }}{{ wording.noun }}</span>
          <span v-if="filtered !== null" class="value-filtered">筛选后 {{ filtered }} {{ wording.unit }}</span>
          <!-- 同一个人既导又演：从演员页一步跳到他的导演页 -->
          <button
            v-for="alias in aliases"
            :key="alias.tag.id"
            type="button"
            class="alias"
            :style="{ '--fc': alias.color }"
            @click="openAlias(alias)"
          >
            <FacetAvatar :name="alias.tag.name" :cover-path="alias.tag.cover_path" :size="22" />
            <span>也是{{ alias.facet.name }}，{{ alias.count }} {{ wording.unit }}</span>
          </button>
        </div>
      </template>
    </div>

    <!-- 管理这个取值：重命名、合并、头像或封面 -->
    <el-dropdown class="value-menu" trigger="click" placement="bottom-end" @command="handleMenuCommand">
      <el-button
        :icon="MoreFilled"
        circle
        text
        :disabled="busy"
        :aria-label="`管理“${value.name}”`"
        :title="`重命名、合并、${coverLabel}`"
      />
      <template #dropdown>
        <el-dropdown-menu>
          <el-dropdown-item command="rename"><el-icon><EditPen /></el-icon>重命名</el-dropdown-item>
          <el-dropdown-item command="merge" :disabled="!hasSiblings">
            <el-icon><Connection /></el-icon>合并到另一{{ classifier }}{{ facet.name }}
          </el-dropdown-item>
          <el-dropdown-item command="cover" divided>
            <el-icon><Picture /></el-icon>{{ value.cover_path ? '更换' : '设置' }}{{ coverLabel }}
          </el-dropdown-item>
          <el-dropdown-item v-if="value.cover_path" command="clear-cover">
            <el-icon><Close /></el-icon>移除{{ coverLabel }}
          </el-dropdown-item>
        </el-dropdown-menu>
      </template>
    </el-dropdown>

    <!-- 合并：挑一个要保留的取值，当前取值名下的文件改挂过去，当前取值随后被删除 -->
    <div v-if="merging" class="merge-panel">
      <p>
        把“{{ value.name }}”合并到另一{{ classifier }}{{ facet.name }}：{{ ownText }}会改挂到你选的名字上，然后“{{ value.name }}”这个标签被删除。{{ mergeWhen }}有两种写法时用它。
      </p>
      <div class="merge-pick">
        <ValuePicker
          mode="pick"
          :facet="facet"
          :exclude="[value.id]"
          :label="`要合并到的${facet.name}`"
          @pick="confirmMerge"
          @close="merging = false"
        />
      </div>
      <el-button size="small" :disabled="busy" @click="merging = false">不合并了</el-button>
    </div>

    <CoverPickerDialog
      v-model="coverPickerOpen"
      :title="`${value.cover_path ? '更换' : '设置'}“${value.name}”的${coverLabel}`"
      :workspace="pickerWorkspace"
      :workspaces="libraryWorkspaces"
      :initial-path="library.roots[0]"
      :label="coverLabel"
      :ratio="coverRatio"
      uploadable
      resettable
      :can-reset="!!value.cover_path"
      @pick="changeCover"
      @reset="changeCover(null)"
    />
  </header>
</template>

<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { Close, Connection, EditPen, MoreFilled, Picture } from '@element-plus/icons-vue'
import type { MediaLibrary, Tag, ThumbnailSource } from '../../types'
import { useAppStore } from '../../stores/app'
import { useFileStore } from '../../stores/files'
import { useLibraryStore } from '../../stores/library'
import { useTagStore } from '../../stores/tags'
import { libraryWording, wallCoverFiles, workspaceOfPath, workspacesOfRoots } from '../../utils/libraryDisplay'
import CoverMosaic from './CoverMosaic.vue'
import CoverPickerDialog from './CoverPickerDialog.vue'
import FacetAvatar from './FacetAvatar.vue'
import ValuePicker from './ValuePicker.vue'

/** 同名的另一个身份：别的人物维度下名字相同的取值 */
interface Alias {
  facet: Tag
  tag: Tag
  count: number
  color: string
}

const props = defineProps<{
  /** 所在的媒体库 */
  library: MediaLibrary
  /** 取值所属的维度 */
  facet: Tag
  /** 正在看的取值 */
  value: Tag
}>()

const fileStore = useFileStore()
const libraryStore = useLibraryStore()
const tagStore = useTagStore()

const isPerson = computed(() => props.facet.facet_kind === 'person')
/** 头像按 1:1 裁剪，分类封面按取值卡片的 3:4 裁剪 */
const coverRatio = computed<readonly [number, number]>(() => (isPerson.value ? [1, 1] : [3, 4]))
const color = computed(() => props.facet.color || 'var(--color-accent)')
const wording = computed(() => libraryWording(props.library.card_style, props.library.media_types))
const overview = computed(() => libraryStore.overviewOf(props.library.id))

/** 这个取值名下一共有多少（不受附加条件与搜索词影响）；整库计数还没到时不显示 */
const total = computed<number | null>(() => {
  if (!overview.value) return null
  return overview.value.facets[props.facet.id]?.[props.value.id] ?? 0
})

/** 加了附加条件或搜索词之后还剩多少；没有筛选、或列表还在路上时不显示 */
const filtered = computed<number | null>(() => {
  const tab = fileStore.activeTab
  const narrowed = tab.library.conds.length > 0 || !!tab.searchText.trim() || !!tab.searchType
  if (!narrowed || tab.queryError || tab.queryKey !== tab.appliedQuery) return null
  return fileStore.totalCount
})

/** 分类的拼图：优先用取值墙给的那几张，墙还没看过就拿列表最前面的几个图片或视频 */
const coverFiles = computed<ThumbnailSource[]>(() => {
  const fromWall = libraryStore.wallOf(props.library.id, props.facet.id)
    ?.values.find(item => item.tag_id === props.value.id)
  if (fromWall?.cover_file_ids.length) return wallCoverFiles(fromWall)
  return fileStore.files.filter(file => file.type === 'image' || file.type === 'video').slice(0, 4)
})

const aliases = computed<Alias[]>(() => {
  if (!isPerson.value || !overview.value) return []
  const name = props.value.name.trim().toLowerCase()
  const list: Alias[] = []
  for (const facet of libraryStore.facetsOf(props.library)) {
    if (facet.id === props.facet.id || facet.facet_kind !== 'person') continue
    const tag = libraryStore.valuesOf(facet.id).find(item => item.name.trim().toLowerCase() === name)
    const count = tag ? overview.value.facets[facet.id]?.[tag.id] ?? 0 : 0
    if (tag && count > 0) list.push({ facet, tag, count, color: facet.color || 'var(--color-accent)' })
  }
  return list
})

function openAlias(alias: Alias) {
  void fileStore.setLibraryView({ facetId: alias.facet.id, valueId: alias.tag.id, conds: [], unsorted: false })
}

// ── 管理这个取值：重命名、合并、头像或封面 ──
//
// 取值就是标签。这里改的都是标签本身：在别的媒体库、标签面板里看到的也跟着变。

/** 人物论「位」，分类论「个」 */
const classifier = computed(() => (isPerson.value ? '位' : '个'))
const coverLabel = computed(() => (isPerson.value ? '头像' : '封面'))

// 头像与封面从库的第一个范围目录所在的工作区里选（媒体库可以跨工作区）；
// 那个目录不在任何已添加的工作区里时就从它本身开始
const pickerWorkspace = computed(() => {
  const first = props.library.roots[0] ?? ''
  return workspaceOfPath(first, useAppStore().workspaces) ?? first
})
/** 库的范围落在的工作区：头像、封面可以从其中任意一个里选 */
const libraryWorkspaces = computed(() => workspacesOfRoots(props.library.roots, useAppStore().workspaces))
/** 「这 12 部影片」；计数还没到时不说数字 */
const ownText = computed(() =>
  total.value === null
    ? `名下的${wording.value.noun}`
    : `这 ${total.value} ${wording.value.unit}${wording.value.noun}`
)
const mergeWhen = computed(() => (isPerson.value ? '同一个人' : `同一种${props.facet.name}`))
/** 维度下还有别的取值才谈得上合并 */
const hasSiblings = computed(() => libraryStore.valuesOf(props.facet.id).some(tag => tag.id !== props.value.id))

const busy = ref(false)
const renaming = ref(false)
const renameDraft = ref('')
const renameInputRef = ref<HTMLInputElement | null>(null)
const merging = ref(false)
const coverPickerOpen = ref(false)

/**
 * 取接口错误的状态码与给用户看的那句话。
 *
 * @param error 接口抛出的错误
 * @returns 状态码（取不到为 0）与服务端给的原因（没有为空串）
 */
function errorInfo(error: unknown): { status: number; detail: string } {
  const response = (error as { response?: { status?: number; data?: { detail?: unknown } } })?.response
  const detail = response?.data?.detail
  return { status: response?.status ?? 0, detail: typeof detail === 'string' ? detail : '' }
}

function handleMenuCommand(command: string) {
  if (busy.value) return
  if (command === 'rename') startRename()
  else if (command === 'merge') startMerge()
  else if (command === 'cover') coverPickerOpen.value = true
  else if (command === 'clear-cover') void changeCover(null)
}

function startRename() {
  merging.value = false
  renameDraft.value = props.value.name
  renaming.value = true
  void nextTick(() => {
    renameInputRef.value?.focus()
    renameInputRef.value?.select()
  })
}

function cancelRename() {
  if (busy.value) return
  renaming.value = false
}

function handleRenameKeydown(event: KeyboardEvent) {
  // 输入法组合期间的回车属于输入法
  if (event.isComposing || event.keyCode === 229) return
  if (event.key === 'Enter') {
    event.preventDefault()
    void saveRename()
  } else if (event.key === 'Escape') {
    // 只取消改名：不让外层把它当成「退回上一级」
    event.preventDefault()
    event.stopPropagation()
    cancelRename()
  }
}

async function saveRename() {
  if (busy.value) return
  const name = renameDraft.value.trim()
  if (!name) {
    ElMessage.warning('名字不能是空的')
    renameInputRef.value?.focus()
    return
  }
  const old = props.value.name
  if (name === old) {
    renaming.value = false
    return
  }
  busy.value = true
  try {
    await tagStore.updateTag(props.value.id, { name })
    renaming.value = false
    ElMessage.success(`已把“${old}”改名为“${name}”`)
  } catch (error) {
    const { status, detail } = errorInfo(error)
    ElMessage.error(status === 409
      ? `已经有${props.facet.name}“${name}”了。想把两个并成一个，用“合并”。`
      : detail || '改名失败，请稍后重试')
    void nextTick(() => renameInputRef.value?.focus())
  } finally {
    busy.value = false
  }
}

function startMerge() {
  renaming.value = false
  merging.value = true
}

/**
 * 选定了要保留的取值：确认后把当前取值并入它。
 *
 * 合并成功后各标签页停在当前取值上的位置会跟着改到目标取值上（见 replaceTagInAllFiles），
 * 这个页头随之换成目标取值的。
 *
 * @param target 要保留的取值
 */
async function confirmMerge(target: Tag) {
  if (busy.value) return
  const source = props.value
  const { unit, noun } = wording.value
  const owned = total.value === null ? `${noun}` : ` ${total.value} ${unit}${noun}`
  try {
    await ElMessageBox.confirm(
      `把“${source.name}”名下的${owned}并入“${target.name}”，“${source.name}”会被删除。这一步不能撤销。`,
      `合并${props.facet.name}`,
      { confirmButtonText: '合并', cancelButtonText: '取消', type: 'warning' },
    )
  } catch {
    return
  }
  busy.value = true
  try {
    const result = await tagStore.mergeTag(source.id, target.id)
    merging.value = false
    ElMessage.success(`已把“${source.name}”合并到“${target.name}”，${result.files} ${unit}${noun}改挂了过去`)
  } catch (error) {
    console.error('Failed to merge facet value:', error)
    ElMessage.error(errorInfo(error).detail || '合并失败，请稍后重试')
  } finally {
    busy.value = false
  }
}

/**
 * 设置头像或封面，或把它去掉。
 *
 * @param path 选中的图片路径；null 表示去掉
 */
async function changeCover(path: string | null) {
  if (busy.value) return
  coverPickerOpen.value = false
  busy.value = true
  try {
    await tagStore.updateTag(props.value.id, { cover_path: path })
    ElMessage.success(path ? `${coverLabel.value}已设置` : `${coverLabel.value}已移除`)
  } catch (error) {
    ElMessage.error(errorInfo(error).detail || `${coverLabel.value}修改失败，请稍后重试`)
  } finally {
    busy.value = false
  }
}
</script>

<style scoped>
.library-value-head {
  display: flex;
  align-items: center;
  /* 合并面板占满下一行 */
  flex-wrap: wrap;
  gap: 18px;
  padding: 20px 20px 6px;
  animation: th-rise-in var(--motion-base) var(--ease-out);
}

/* 右上角的「更多」 */
.value-menu {
  align-self: flex-start;
  flex-shrink: 0;
}

.rename-input {
  width: min(420px, 100%);
  height: 42px;
  box-sizing: border-box;
  margin-bottom: 6px;
  padding: 0 12px;
  border: 1px solid var(--fc);
  border-radius: var(--radius-md);
  outline: 0;
  background: var(--color-bg-primary);
  color: var(--color-text-primary);
  font: inherit;
  font-size: 22px;
  font-weight: 800;
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--fc) 16%, transparent);
}

.rename-input[readonly] {
  opacity: 0.7;
}

.value-sub .el-button + .el-button {
  margin-left: 0;
}

.merge-panel {
  flex: 0 0 100%;
  box-sizing: border-box;
  padding: 12px 14px;
  border: 1px solid color-mix(in srgb, var(--fc) 35%, transparent);
  border-radius: var(--radius-md);
  background: color-mix(in srgb, var(--fc) 6%, transparent);
  font-size: 13px;
  line-height: 1.7;
  color: var(--color-text-secondary);
  animation: th-rise-in var(--motion-base) var(--ease-out);
}

.merge-panel p {
  max-width: 62ch;
  margin: 0 0 10px;
}

.merge-pick {
  max-width: 320px;
  margin-bottom: 10px;
}

/* 3:4 的封面：宽 102、高 136 */
.head-mosaic {
  flex-shrink: 0;
  width: 102px;
}

.value-head-body {
  flex: 1;
  min-width: 0;
}

.value-head-body h2 {
  margin: 0 0 6px;
  font-size: 26px;
  font-weight: 800;
  line-height: 1.25;
  letter-spacing: -0.01em;
  color: var(--color-text-primary);
  overflow: hidden;
  overflow-wrap: anywhere;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.value-sub {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 12px;
  font-size: 13px;
  color: var(--color-text-secondary);
  font-variant-numeric: tabular-nums;
}

.kind-pill {
  padding: 1px 9px;
  border-radius: 10px;
  font-size: 12px;
  background: color-mix(in srgb, var(--fc) 14%, transparent);
  color: color-mix(in srgb, var(--fc) 72%, var(--color-text-primary));
}

.value-filtered {
  color: var(--color-text-primary);
  font-weight: 600;
}

.alias {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 2px 10px 2px 4px;
  border: 1px dashed color-mix(in srgb, var(--fc) 50%, transparent);
  border-radius: 14px;
  font-size: 12px;
  color: color-mix(in srgb, var(--fc) 72%, var(--color-text-primary));
  transition:
    background-color var(--motion-fast) ease,
    border-color var(--motion-fast) ease;
}

.alias:hover {
  background: color-mix(in srgb, var(--fc) 10%, transparent);
  border-style: solid;
}

.alias:focus-visible {
  outline: 2px solid var(--fc);
  outline-offset: 1px;
}

/* 这么小的头像里放不下字 */
.alias :deep(.facet-avatar b) {
  display: none;
}

@media (max-width: 640px) {
  .library-value-head {
    gap: 12px;
    padding: 14px 14px 4px;
  }

  .value-head-body h2 {
    font-size: 21px;
  }
}
</style>
