<template>
  <!-- 维度编辑浮层：改名、设置取值能否交叉、删除（维度类型不在这里改，已有维度保持原来的类型）。
       挂在被点的维度芯片下面，显隐由父组件控制 -->
  <!-- 不传送到 body：留在媒体库弹窗里，弹窗的焦点约束才不会把输入框的焦点抢回去 -->
  <!-- 受控浮层（不监听 update:visible）：el-popover 自带的点外关闭是延迟的，换到另一枚芯片时会把刚打开的浮层关掉；
       挂在芯片上的触发键、右键监听也会吞掉芯片按钮的回车与空格。所以触发方式全关，点外关闭自己判断 -->
  <el-popover
    :visible="visible"
    :virtual-ref="anchor ?? undefined"
    virtual-triggering
    :trigger="[]"
    :trigger-keys="[]"
    placement="bottom-start"
    :width="288"
    :teleported="false"
    popper-class="facet-edit-popper"
    @after-enter="focusName"
  >
    <div class="facet-edit" @keydown.esc.stop.prevent="requestClose">
      <template v-if="!confirming">
        <div class="facet-edit-row">
          <el-input
            ref="nameRef"
            v-model="draftName"
            size="small"
            maxlength="40"
            aria-label="维度名称"
            @keydown.enter="handleEnter"
          />
        </div>
        <!-- 取值能否交叉：待建与已建的维度都能设；与人物、分类的外观无关 -->
        <div class="facet-edit-mode">
          <el-radio-group v-model="draftMulti" size="small" aria-label="取值能否交叉" :disabled="busy">
            <el-radio-button :value="true">可交叉</el-radio-button>
            <el-radio-button :value="false">不可交叉</el-radio-button>
          </el-radio-group>
        </div>
        <p class="facet-edit-hint">{{ modeHint }}</p>
        <p v-if="conflictText" class="facet-edit-warn" role="status">{{ conflictText }}</p>
        <p v-if="meta" class="facet-edit-meta">{{ meta }}</p>
        <p v-if="error" class="facet-edit-error" role="alert">{{ error }}</p>
        <div class="facet-edit-actions">
          <el-button size="small" type="danger" text :disabled="busy" @click="askRemove">删除</el-button>
          <span class="spacer" />
          <el-button size="small" :disabled="busy" @click="requestClose">取消</el-button>
          <el-button size="small" type="primary" :loading="busy" @click="submit">保存</el-button>
        </div>
      </template>
      <template v-else>
        <p class="facet-edit-confirm">{{ confirmText }}</p>
        <p v-if="error" class="facet-edit-error" role="alert">{{ error }}</p>
        <div class="facet-edit-actions">
          <span class="spacer" />
          <el-button size="small" :disabled="busy" @click="confirming = false">不删了</el-button>
          <el-button size="small" type="danger" :loading="busy" @click="emit('remove')">删除维度</el-button>
        </div>
      </template>
    </div>
  </el-popover>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { tagApi } from '../../api/tags'
import { quoteNames } from '../../utils/libraryDisplay'

const props = withDefaults(defineProps<{
  /** 浮层是否显示 */
  visible: boolean
  /** 浮层挂靠的元素（被点的维度芯片） */
  anchor?: HTMLElement | null
  /** 维度的键：已建成的是标签 id，待建的是 `new:序号`；换了维度就重置表单 */
  facetKey?: number | string | null
  /** 维度现在的名字 */
  name?: string
  /** 维度现在的取值能否交叉：true 可交叉（一个文件可以有多个取值），false 不可交叉 */
  multi?: boolean
  /** 是否是这次弹窗里新起名、还没建成标签的维度：删除不用确认，也没有取值和在用的库 */
  pending?: boolean
  /** 取值个数 */
  valueCount?: number
  /** 在用这个维度的媒体库名称 */
  usedBy?: string[]
  /** 除了正在设置的这个库以外，在用这个维度的媒体库名称（删除确认里点名） */
  othersUsing?: string[]
  /** 保存或删除进行中 */
  busy?: boolean
  /** 失败原因 */
  error?: string
}>(), {
  anchor: null,
  facetKey: null,
  name: '',
  multi: true,
  pending: false,
  valueCount: 0,
  usedBy: () => [],
  othersUsing: () => [],
  busy: false,
  error: '',
})

const emit = defineEmits<{
  /** 请求关闭浮层 */
  (e: 'close'): void
  /** 保存名称与取值能否交叉 */
  (e: 'save', payload: { name: string; multi: boolean }): void
  /** 删除这个维度（已建成的维度在浮层里确认过之后才发） */
  (e: 'remove'): void
}>()

const draftName = ref('')
/** 取值能否交叉的草稿 */
const draftMulti = ref(true)
/** 是否处在删除确认态 */
const confirming = ref(false)
const nameRef = ref<{ focus: () => void } | null>(null)

/** 打开或换了维度时按维度现在的样子重新起草 */
function reset() {
  draftName.value = props.name
  draftMulti.value = props.multi
  confirming.value = false
}

watch(() => [props.visible, props.facetKey] as const, ([visible]) => {
  if (visible) reset()
}, { immediate: true })

/** 两种取值规则的说明 */
const modeHint = computed(() =>
  draftMulti.value ? '一个文件可以同时有多个取值，如演员' : '一个文件只有一个取值，新加的会替换原有的'
)

// ── 切到不可交叉时：已建的维度先问后端有多少文件已经带着多个取值 ──

/** 在这个维度下带着两个及以上取值的文件数；没问过、问不到或待建维度为 null */
const conflictFiles = ref<number | null>(null)
// 每次请求一个序号：换了维度或又切回去时，晚到的旧响应不写回
let conflictRequest = 0

watch(() => [draftMulti.value, props.facetKey, props.visible, props.pending] as const,
  async ([multi, key, visible, pending]) => {
    const request = ++conflictRequest
    conflictFiles.value = null
    if (!visible || pending || multi || typeof key !== 'number') return
    try {
      const { files } = await tagApi.getMultiValueFiles(key)
      if (request === conflictRequest) conflictFiles.value = files
    } catch {
      // 统计只是提示，失败时静默不显示
      if (request === conflictRequest) conflictFiles.value = null
    }
  }, { immediate: true })

/** 改为不可交叉前的提示：已有多值的文件不会被自动处理 */
const conflictText = computed(() => {
  const files = conflictFiles.value
  if (draftMulti.value || !files) return ''
  return `有 ${files} 个文件在这个维度下不止一个取值。改为不可交叉后不会自动去掉，给它们再添加时会替换成新选的那个。`
})

function focusName() {
  nameRef.value?.focus()
}

function requestClose() {
  if (props.busy) return
  emit('close')
}

/**
 * 点在浮层与各芯片的编辑按钮之外时请求关闭。
 *
 * 点的是别的芯片的编辑按钮时不在这里关：父组件据此把浮层换到那个维度上。
 * 用捕获阶段的 pointerdown，芯片按钮自己的点击处理还没跑之前就判断完。
 *
 * @param event 指针按下事件
 */
function handleOutsidePointerDown(event: PointerEvent) {
  const target = event.target as Element | null
  if (!target?.closest) return
  if (target.closest('.facet-edit-popper') || target.closest('.facet-edit-btn')) return
  requestClose()
}

// 没有 DOM 的环境（单元测试里跑 setup）不挂监听
const hasDocument = typeof document !== 'undefined'

watch(() => props.visible, visible => {
  if (!hasDocument) return
  document.removeEventListener('pointerdown', handleOutsidePointerDown, true)
  if (visible) document.addEventListener('pointerdown', handleOutsidePointerDown, true)
}, { immediate: true })

onBeforeUnmount(() => {
  if (hasDocument) document.removeEventListener('pointerdown', handleOutsidePointerDown, true)
})

function submit() {
  if (props.busy) return
  emit('save', { name: draftName.value, multi: draftMulti.value })
}

// 输入法组合期间的回车是选字，不是提交
function handleEnter(event: Event | KeyboardEvent) {
  if ((event as KeyboardEvent).isComposing) return
  event.preventDefault()
  submit()
}

/** 待建的维度直接去掉；已建成的维度先在浮层里确认 */
function askRemove() {
  if (props.busy) return
  if (props.pending) emit('remove')
  else confirming.value = true
}

/** 一行必要的参数：取值个数与在用的库 */
const meta = computed(() => {
  if (props.pending) return ''
  const used = props.usedBy.length ? ` · 用于 ${props.usedBy.join('、')}` : ''
  return `取值 ${props.valueCount}${used}`
})

/** 删除确认的说明：删掉什么、文件怎样、还有哪些库在用 */
const confirmText = computed(() => {
  const values = props.valueCount > 0 ? `及其 ${props.valueCount} 个取值` : ''
  const others = props.othersUsing
  const othersText = !others.length ? ''
    : others.length > 3 ? `${quoteNames(others, 3, '媒体库')}也在用它，会一并失去这个维度。`
      : `媒体库${quoteNames(others)}也在用它，会一并失去这个维度。`
  return `删除维度“${props.name}”${values}？文件上的这些标签随之移除，文件本身不动。${othersText}`
})
</script>

<style scoped>
.facet-edit {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.facet-edit-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.facet-edit-row .el-input {
  flex: 1;
  min-width: 0;
}

.facet-edit-mode :deep(.el-radio-group) {
  display: flex;
}

.facet-edit-mode :deep(.el-radio-button) {
  flex: 1;
}

.facet-edit-mode :deep(.el-radio-button__inner) {
  width: 100%;
}

.facet-edit-hint {
  margin: -4px 0 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--color-text-tertiary);
}

.facet-edit-warn {
  margin: 0;
  padding: 6px 8px;
  border-radius: 6px;
  background: color-mix(in srgb, var(--color-warning) 12%, transparent);
  font-size: 12px;
  line-height: 1.5;
  color: color-mix(in srgb, var(--color-warning) 70%, var(--color-text-primary));
}

.facet-edit-meta {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--color-text-secondary);
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}

.facet-edit-confirm {
  margin: 0;
  font-size: 13px;
  line-height: 1.6;
  color: var(--color-text-primary);
}

.facet-edit-error {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: var(--color-danger);
}

.facet-edit-actions {
  display: flex;
  align-items: center;
  gap: 6px;
}

.facet-edit-actions .el-button + .el-button {
  margin-left: 0;
}

.spacer {
  flex: 1;
}
</style>
