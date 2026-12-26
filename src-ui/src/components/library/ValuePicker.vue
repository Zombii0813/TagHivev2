<template>
  <!-- 取值选择器：输入名字筛候选，已有的直接选，没有的新建。
       详情栏按维度添加、多选后一起添加、合并时挑目标都用它 -->
  <div ref="rootRef" class="value-picker" :class="{ compact }" :style="{ '--fc': color }" @focusout="handleFocusOut">
    <input
      ref="inputRef"
      v-model="query"
      class="picker-input"
      type="text"
      role="combobox"
      aria-autocomplete="list"
      aria-expanded="true"
      :aria-controls="listId"
      :aria-activedescendant="activeOptionId"
      :aria-label="label || `${facet.name}的名字`"
      :aria-busy="busy"
      :placeholder="placeholderText"
      :readonly="busy"
      autocomplete="off"
      spellcheck="false"
      @keydown="handleKeydown"
    />
    <!-- 失败原因放在候选列表上方，选择器不关，改一改可以再试 -->
    <p v-if="error" class="picker-error" role="alert">{{ error }}</p>
    <div :id="listId" ref="listRef" class="picker-list" role="listbox" :aria-label="`${facet.name}的候选`" @wheel.passive="wheeled = true" @mouseleave="previewing = false">
      <button
        v-for="(option, index) in result.options"
        :id="optionId(index)"
        :key="option.key"
        type="button"
        role="option"
        tabindex="-1"
        class="picker-option"
        :class="{ cur: index === cursor, create: !option.tag }"
        :aria-selected="index === cursor"
        @mousedown.prevent
        @mouseenter="wheeled && pointAt(index)"
        @mousemove="pointAt(index)"
        @click="commit(option)"
      >
        <span class="option-name">
          <template v-if="option.tag">{{ option.name }}</template>
          <template v-else>新建取值“{{ option.name }}”</template>
        </span>
        <span v-if="option.parentName" class="option-parent">{{ option.parentName }}</span>
        <span v-if="option.tag && option.count !== null" class="option-count">{{ option.count }}</span>
      </button>
      <div v-if="!result.options.length" class="picker-tip">{{ tip }}</div>
    </div>
    <ValueCoverPopup :tag="previewTag" :facet="facet" :anchor="previewAnchor" placement="side" />
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import type { Tag } from '../../types'
import { useFileStore } from '../../stores/files'
import { useLibraryStore } from '../../stores/library'
import { isExclusiveFacet, useTagStore } from '../../stores/tags'
import { buildValueOptions, collectFacetValues } from '../../utils/valuePicker'
import type { AssignedPayload, ValueOption } from '../../utils/valuePicker'
import ValueCoverPopup from './ValueCoverPopup.vue'

// 同一页面里可能同时有好几个选择器，列表的 id 不能重
let uid = 0

const props = withDefaults(defineProps<{
  /** 在哪个维度下选 */
  facet: Tag
  /** assign 模式下要加取值的文件：打开时的快照，等待接口期间选择变了也不受影响 */
  fileIds?: number[]
  /** 不列出的标签 id：已经加过的取值，或者合并时的自己 */
  exclude?: number[]
  /** assign：选中即调用接口加到文件上，可以新建；pick：只把选中的取值交出去，不能新建 */
  mode?: 'assign' | 'pick'
  placeholder?: string
  /** 输入框的无障碍名称 */
  label?: string
  /** 焦点移出选择器时是否关闭（详情栏里点别处就收起） */
  closeOnBlur?: boolean
  /** 紧凑尺寸，放在详情栏的一行里 */
  compact?: boolean
}>(), {
  fileIds: () => [],
  exclude: () => [],
  mode: 'assign',
  placeholder: undefined,
  label: undefined,
  closeOnBlur: false,
  compact: false,
})

const emit = defineEmits<{
  close: []
  assigned: [payload: AssignedPayload]
  pick: [tag: Tag]
}>()

const libraryStore = useLibraryStore()
const tagStore = useTagStore()
const fileStore = useFileStore()

const listId = `value-picker-${++uid}`
const optionId = (index: number) => `${listId}-option-${index}`

const rootRef = ref<HTMLElement | null>(null)
const inputRef = ref<HTMLInputElement | null>(null)
const listRef = ref<HTMLElement | null>(null)
const query = ref('')
const cursor = ref(0)
const busy = ref(false)
const error = ref('')

const isAssign = computed(() => props.mode === 'assign')
// 不可交叉的维度：一个文件只有一个取值，选中即替换原有的
const exclusive = computed(() => isExclusiveFacet(props.facet))
const color = computed(() => props.facet.color || 'var(--color-accent)')

// 维度下只有一层取值：添加与合并都只在维度的直接子标签里找（与后端按名字找取值的范围一致）
const pool = computed(() =>
  collectFacetValues(props.facet.id, id => libraryStore.valuesOf(id))
)
const excludeSet = computed(() => new Set(props.exclude))

/** 更深层级的取值显示它的上级，例如「枪战」后面写「动作」 */
function parentNameOf(tag: Tag): string {
  if (tag.parent_id == null || tag.parent_id === props.facet.id) return ''
  return tagStore.tagMap.get(tag.parent_id)?.name ?? ''
}

/**
 * 候选取值的库内条目数：取当前媒体库的整库计数（后端按库的范围与收录类型算），
 * 不用标签自己的 file_count（那是全部工作区、全部类型的关联数）。
 * 计数只按维度的直接取值汇总（含后代），更深层级的标签与还没取到计数时不显示数字。
 */
const libraryCounts = computed(() => {
  const overview = libraryStore.overviewOf(fileStore.currentLibrary?.id)
  return overview ? overview.facets[props.facet.id] ?? {} : null
})
function countOf(tag: Tag): number | null {
  const counts = libraryCounts.value
  if (!counts || tag.parent_id !== props.facet.id) return null
  return counts[tag.id] ?? 0
}

const result = computed(() => buildValueOptions(pool.value, query.value, {
  exclude: excludeSet.value,
  allowCreate: isAssign.value,
  parentNameOf,
  countOf: fileStore.currentLibrary ? countOf : undefined,
}))

// 光标所在候选的封面：鼠标移上去或用方向键选到时才显示，刚打开、正在输入时不显示；
// 「新建取值」没有封面可看
const previewing = ref(false)
const previewTag = computed(() =>
  previewing.value && !busy.value ? result.value.options[cursor.value]?.tag ?? null : null
)
const previewAnchor = ref<HTMLElement | null>(null)
watch(previewTag, tag => {
  previewAnchor.value = tag ? listRef.value?.querySelector<HTMLElement>(`#${optionId(cursor.value)}`) ?? null : null
}, { flush: 'post' })

// 滚轮滚动后鼠标没动，只有移入事件：光标要跟到鼠标下的候选。
// 不能一律跟着移入走，弹窗在鼠标下打开、方向键带动列表滚动时也会触发它
let wheeled = false

function pointAt(index: number) {
  cursor.value = index
  previewing.value = true
}

watch(query, () => {
  cursor.value = 0
  previewing.value = false
  wheeled = false
  error.value = ''
})
// 候选变少了（例如刚加上的那个不再列出），光标不能悬在列表外面
watch(() => result.value.options.length, length => {
  if (cursor.value >= length) cursor.value = Math.max(0, length - 1)
})

const activeOptionId = computed(() => (result.value.options.length ? optionId(cursor.value) : undefined))

const placeholderText = computed(() => {
  if (props.placeholder) return props.placeholder
  if (!isAssign.value) return '输入要保留的名字'
  return exclusive.value ? '输入名字，回车设为这一个（替换原有的）' : '输入名字，回车添加'
})

/** 没有候选时的说明 */
const tip = computed(() => {
  if (result.value.alreadyAdded) return `已经有“${result.value.alreadyAdded.name}”了`
  if (!isAssign.value) return query.value.trim() ? '没有叫这个名字的取值' : `${props.facet.name}下还没有别的取值`
  if (!pool.value.length) return '还没有取值，输入名字新建'
  // 不可交叉的维度：已有的那一个不再列出，列表空了说明没有别的取值
  return exclusive.value ? '没有别的取值了，输入新名字可以新建' : '已经全部添加，输入新名字可以新建'
})

/**
 * 把接口错误转成一句话。
 *
 * @param err 接口抛出的错误
 * @returns 给用户看的原因
 */
function errorText(err: unknown): string {
  const detail = (err as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail
  return typeof detail === 'string' && detail ? detail : '添加失败，请稍后重试'
}

/**
 * 选定一项。
 *
 * assign 模式下调用接口加到文件上，成功后清空输入、保持打开，方便连着加；
 * 失败时保留输入并在列表上方说明原因。pick 模式只把选中的取值交出去。
 *
 * @param option 选中的候选
 */
async function commit(option: ValueOption) {
  if (busy.value) return
  if (!isAssign.value) {
    // 接着弹出的确认框不该被封面盖着
    previewing.value = false
    if (option.tag) emit('pick', option.tag)
    return
  }
  if (!props.fileIds.length) return
  const fileIds = [...props.fileIds]
  busy.value = true
  error.value = ''
  try {
    const outcome = await libraryStore.assignValues(fileIds, props.facet.id, [option.name])
    query.value = ''
    cursor.value = 0
    previewing.value = false
    emit('assigned', {
      tags: outcome.tags,
      files: outcome.files,
      name: option.name,
      created: !option.tag,
      replaced: outcome.replaced_files ?? 0,
      removedTagIds: outcome.removed_tag_ids ?? [],
    })
  } catch (err) {
    console.error('Failed to assign facet value:', err)
    error.value = errorText(err)
  } finally {
    busy.value = false
    await nextTick()
    inputRef.value?.focus()
  }
}

/** 让光标所在的候选滚进可见范围 */
function revealCursor() {
  void nextTick(() => {
    listRef.value?.querySelector<HTMLElement>(`#${optionId(cursor.value)}`)?.scrollIntoView({ block: 'nearest' })
  })
}

function handleKeydown(event: KeyboardEvent) {
  // 输入法组合期间的方向键、回车属于输入法
  if (event.isComposing || event.keyCode === 229) return
  wheeled = false
  const count = result.value.options.length
  switch (event.key) {
    case 'ArrowDown':
      event.preventDefault()
      if (count) pointAt((cursor.value + 1) % count)
      revealCursor()
      break
    case 'ArrowUp':
      event.preventDefault()
      if (count) pointAt((cursor.value - 1 + count) % count)
      revealCursor()
      break
    case 'Enter':
      event.preventDefault()
      if (count) void commit(result.value.options[Math.min(cursor.value, count - 1)])
      break
    case 'Escape':
      // 只收起选择器：不让外层把它当成「退回上一级」或「关闭弹窗」
      event.preventDefault()
      event.stopPropagation()
      emit('close')
      break
  }
}

function handleFocusOut(event: FocusEvent) {
  const next = event.relatedTarget as Node | null
  if (next && rootRef.value?.contains(next)) return
  previewing.value = false
  if (!props.closeOnBlur) return
  // 窗口切走时焦点并没有离开输入框；等一帧再看焦点到底去了哪里
  requestAnimationFrame(() => {
    if (busy.value || !rootRef.value) return
    if (!rootRef.value.contains(document.activeElement)) emit('close')
  })
}

/** 把焦点放回输入框 */
function focus() {
  inputRef.value?.focus()
}

defineExpose({ focus })

onMounted(() => {
  void nextTick(() => inputRef.value?.focus({ preventScroll: true }))
})
</script>

<style scoped>
.value-picker {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  min-width: 0;
}

.picker-input {
  width: 100%;
  height: 32px;
  box-sizing: border-box;
  padding: 0 12px;
  border: 1px solid var(--fc);
  border-radius: 16px;
  outline: 0;
  background: var(--color-bg-primary);
  color: var(--color-text-primary);
  font: inherit;
  font-size: 13px;
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--fc) 16%, transparent);
}

.picker-input[readonly] {
  opacity: 0.7;
}

.compact .picker-input {
  height: 26px;
  padding: 0 10px;
  border-radius: 13px;
  font-size: 12px;
}

.picker-error {
  margin: 0;
  padding: 0 6px;
  font-size: 12px;
  line-height: 1.5;
  color: var(--color-danger);
}

.picker-list {
  display: flex;
  flex-direction: column;
  gap: 1px;
  max-height: 232px;
  overflow-y: auto;
  padding: 4px;
  border: 1px solid var(--color-border);
  border-radius: 10px;
  background: var(--color-bg-primary);
  box-shadow: var(--shadow-md);
  font-size: 12px;
  animation: th-drop-in var(--motion-fast) var(--ease-out);
}

.picker-option {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 6px 9px;
  border-radius: 7px;
  color: var(--color-text-secondary);
  text-align: left;
  white-space: nowrap;
}

.picker-option.cur {
  background: color-mix(in srgb, var(--fc) 14%, transparent);
  color: var(--color-text-primary);
}

.picker-option.create {
  color: color-mix(in srgb, var(--fc) 72%, var(--color-text-primary));
  font-weight: 600;
}

.option-name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
}

.option-parent {
  flex-shrink: 0;
  max-width: 40%;
  overflow: hidden;
  text-overflow: ellipsis;
  font-size: 11px;
  color: var(--color-text-tertiary);
}

.option-count {
  flex-shrink: 0;
  color: var(--color-text-tertiary);
  font-variant-numeric: tabular-nums;
}

.picker-tip {
  padding: 6px 9px;
  color: var(--color-text-tertiary);
}
</style>
