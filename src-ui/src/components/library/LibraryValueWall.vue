<template>
  <!-- 取值墙：一个维度下有内容的全部取值。人物是六边形头像，分类是封面拼图 -->
  <div ref="rootRef" class="library-value-wall" :class="kind" :style="{ '--fc': color }">
    <div class="wall-tools">
      <label class="wall-search">
        <el-icon :size="14"><Search /></el-icon>
        <input
          v-model="keyword"
          type="text"
          :placeholder="`在${facet.name}里查找`"
          :aria-label="`在${facet.name}里查找`"
          @keydown.esc="handleSearchEsc"
        />
        <button v-if="keyword" type="button" class="wall-search-clear" aria-label="清空" @click="keyword = ''">
          <el-icon :size="12"><Close /></el-icon>
        </button>
      </label>
      <div class="wall-sort" role="group" aria-label="排序方式">
        <button
          v-for="option in SORT_OPTIONS"
          :key="option.value"
          type="button"
          :class="{ on: sortMode === option.value }"
          :aria-pressed="sortMode === option.value"
          @click="setSortMode(option.value)"
        >{{ option.label }}</button>
      </div>
      <span class="wall-total">{{ totalText }}</span>
    </div>

    <!-- 墙是缓存：换代后先照旧显示，只有从没取到过才显示加载中 -->
    <div v-if="!wall" class="wall-status">
      <el-icon class="wall-loading"><Loading /></el-icon>
      <span>正在加载…</span>
    </div>
    <div v-else-if="!entries.length" class="wall-status">
      <p>这个维度下还没有内容。选中{{ wording.noun }}后，在右侧详情里添加。</p>
    </div>
    <div v-else-if="!visible.length" class="wall-status">
      <p>没有名字里带“{{ keyword.trim() }}”的{{ facet.name }}。</p>
      <button type="button" class="wall-link" @click="keyword = ''">清除查找</button>
    </div>
    <!-- 按行虚拟化：一位高产演员的库里可以有上千个取值 -->
    <RecycleScroller
      v-else
      ref="scrollerInst"
      class="wall-scroll"
      :items="rows"
      :item-size="rowHeight"
      key-field="index"
    >
      <template #before><div class="wall-pad" /></template>
      <template #default="{ item: row }">
        <div class="wall-row" :style="rowStyle">
          <button
            v-for="entry in row.entries"
            :key="entry.tag.id"
            type="button"
            class="value-card"
            :title="entry.tag.name"
            :style="cardStyle"
            @click="openValue(entry.tag.id)"
          >
            <FacetAvatar
              v-if="kind === 'person'"
              :name="entry.tag.name"
              :cover-path="entry.tag.cover_path"
              :size="AVATAR_SIZE"
            />
            <CoverMosaic v-else :files="entry.coverFiles" :cover-path="entry.tag.cover_path" />
            <span class="value-text">
              <span class="value-name">{{ entry.tag.name }}</span>
              <span class="value-count">{{ countText(entry.count) }}</span>
            </span>
          </button>
        </div>
      </template>
      <template #after><div class="wall-pad end" /></template>
    </RecycleScroller>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { RecycleScroller } from 'vue-virtual-scroller'
import { Close, Loading, Search } from '@element-plus/icons-vue'
import type { FacetWall, MediaLibrary, Tag, ThumbnailSource } from '../../types'
import { useFileStore } from '../../stores/files'
import { useTagStore } from '../../stores/tags'
import { libraryWording, wallCoverFiles } from '../../utils/libraryDisplay'
import CoverMosaic from './CoverMosaic.vue'
import FacetAvatar from './FacetAvatar.vue'

/** 墙上的一个取值 */
interface WallEntry {
  tag: Tag
  count: number
  coverFiles: ThumbnailSource[]
}

/** 虚拟列表的一行 */
interface WallRow {
  index: number
  entries: WallEntry[]
}

type SortMode = 'count' | 'name'

const props = defineProps<{
  /** 所在的媒体库 */
  library: MediaLibrary
  /** 正在看的维度 */
  facet: Tag
  /** 取值墙数据；还没取到时为空 */
  wall?: FacetWall
}>()

const fileStore = useFileStore()
const tagStore = useTagStore()

const SORT_KEY = 'taghive:library-wall-sort'
const SORT_OPTIONS: { value: SortMode; label: string }[] = [
  { value: 'count', label: '按数量' },
  { value: 'name', label: '按名称' },
]

// ── 尺寸 ──
// 墙按行虚拟化，行高必须事先算得出来，所以卡片各部分的高度都在这里定死，
// 下面样式里的数字要与这些常量对得上。
const AVATAR_SIZE = 96
/** 人物卡片：上内边距 14 + 头像 96 + 间隔 8 + 文字区 56 + 下内边距 12 + 上下边框 2 */
const PERSON_CARD_HEIGHT = 188
/** 分类卡片除封面以外的高度：上下内边距 20 + 间隔 8 + 文字区 40 + 上下边框 2 */
const CATEGORY_CARD_CHROME = 70
/** 分类卡片左右内边距与边框占掉的宽度 */
const CATEGORY_CARD_INSET = 22
const LAYOUTS = {
  person: { minWidth: 116, gap: 6, paddingX: 14 },
  category: { minWidth: 156, gap: 14, paddingX: 20 },
} as const

const kind = computed(() => (props.facet.facet_kind === 'category' ? 'category' : 'person'))
const layout = computed(() => LAYOUTS[kind.value])
const color = computed(() => props.facet.color || 'var(--color-accent)')
const wording = computed(() => libraryWording(props.library.card_style, props.library.media_types))

// ── 查找与排序 ──
const keyword = ref('')
const sortMode = ref<SortMode>(readSortMode())

function readSortMode(): SortMode {
  try {
    return localStorage.getItem(SORT_KEY) === 'name' ? 'name' : 'count'
  } catch {
    return 'count'
  }
}

function setSortMode(mode: SortMode) {
  sortMode.value = mode
  try {
    localStorage.setItem(SORT_KEY, mode)
  } catch {
    // 存不下就只在这次会话里生效
  }
}

// 输入框里按 Esc：有内容先清空，已经空了才让出焦点（之后 Esc 归文件区逐级返回）
function handleSearchEsc(event: KeyboardEvent) {
  if (keyword.value) {
    keyword.value = ''
    event.stopPropagation()
  } else {
    (event.target as HTMLElement).blur()
  }
}

const entries = computed<WallEntry[]>(() => {
  const tagMap = tagStore.tagMap
  const list: WallEntry[] = []
  for (const value of props.wall?.values ?? []) {
    const tag = tagMap.get(value.tag_id)
    // 墙是缓存，可能比标签树旧：标签已经删了、或已不在这个维度下的跳过
    if (!tag || tag.parent_id !== props.facet.id) continue
    list.push({ tag, count: value.count, coverFiles: wallCoverFiles(value) })
  }
  return list
})

// 中文按拼音、数字按数值排，「第 2 季」排在「第 10 季」前面
const collator = new Intl.Collator('zh-Hans-CN', { numeric: true })

const visible = computed<WallEntry[]>(() => {
  const word = keyword.value.trim().toLowerCase()
  const list = word
    ? entries.value.filter(entry => entry.tag.name.toLowerCase().includes(word))
    : [...entries.value]
  if (sortMode.value === 'name') {
    list.sort((a, b) => collator.compare(a.tag.name, b.tag.name))
  } else {
    list.sort((a, b) => b.count - a.count || collator.compare(a.tag.name, b.tag.name))
  }
  return list
})

const totalText = computed(() => {
  if (!props.wall) return ''
  const unit = kind.value === 'person' ? '位' : '种'
  const total = entries.value.length
  return keyword.value.trim()
    ? `${visible.value.length} / ${total} ${unit}${props.facet.name}`
    : `${total} ${unit}${props.facet.name}`
})

function countText(count: number): string {
  // 分类卡片地方宽，把称呼也写上：「12 部影片」；人物卡片窄，只写「12 部」
  return kind.value === 'category'
    ? `${count} ${wording.value.unit}${wording.value.noun}`
    : `${count} ${wording.value.unit}`
}

// ── 列数与行高 ──
const rootRef = ref<HTMLElement | null>(null)
const scrollerInst = ref<{ $el?: HTMLElement } | null>(null)
/** 滚动区的可用宽度（不含滚动条）；量到之前为 0 */
const width = ref(0)
let resizeObserver: ResizeObserver | null = null

function measure() {
  const root = rootRef.value
  if (!root) return
  const scroller = root.querySelector<HTMLElement>('.wall-scroll')
  width.value = scroller?.clientWidth || root.clientWidth
}

const usableWidth = computed(() => {
  const { minWidth, paddingX } = layout.value
  // 还没量到宽度时按一个常见的宽度排，量到后立刻重排
  return Math.max((width.value || 960) - paddingX * 2, minWidth)
})

const columns = computed(() => {
  const { minWidth, gap } = layout.value
  return Math.max(1, Math.floor((usableWidth.value + gap) / (minWidth + gap)))
})

const cardHeight = computed(() => {
  if (kind.value === 'person') return PERSON_CARD_HEIGHT
  const columnWidth = (usableWidth.value - layout.value.gap * (columns.value - 1)) / columns.value
  // 封面是 3:4 的
  return CATEGORY_CARD_CHROME + Math.round(Math.max(0, columnWidth - CATEGORY_CARD_INSET) * 4 / 3)
})

const rowHeight = computed(() => cardHeight.value + layout.value.gap)

const rows = computed<WallRow[]>(() => {
  const list: WallRow[] = []
  const size = columns.value
  for (let i = 0; i < visible.value.length; i += size) {
    list.push({ index: i / size, entries: visible.value.slice(i, i + size) })
  }
  return list
})

const rowStyle = computed(() => ({
  gridTemplateColumns: `repeat(${columns.value}, minmax(0, 1fr))`,
  columnGap: `${layout.value.gap}px`,
  padding: `0 ${layout.value.paddingX}px`,
  height: `${rowHeight.value}px`,
}))

const cardStyle = computed(() => ({ height: `${cardHeight.value}px` }))

// ── 滚动位置 ──
// 进某个取值再按 Esc 回来，墙应该停在原来的位置。组件随「标签页 + 库 + 维度」重建，
// 位置记在模块级的表里；键在创建时就定下来，卸载时当前标签页可能已经换了。
const memoryKey = `${fileStore.activeTabId}:${props.library.id}:${props.facet.id}`
let restored = false

function restoreScroll() {
  if (restored || !rows.value.length) return
  restored = true
  const top = scrollMemory.get(memoryKey) ?? 0
  if (!top) return
  // 虚拟列表的高度在数据落地后的下一帧才撑起来，早了会被夹回 0
  nextTick(() => requestAnimationFrame(() => {
    const el = scrollerInst.value?.$el
    if (el) el.scrollTop = top
  }))
}

watch(() => rows.value.length, restoreScroll)

// 滚动区是有内容时才挂上的：它一出现就按它自己的宽度（不含滚动条）重新量一次
watch(() => rows.value.length > 0, has => {
  if (has) void nextTick(measure)
})

// 查找或换排序后回到顶部：新的结果从头看
watch([keyword, sortMode], () => {
  const el = scrollerInst.value?.$el
  if (el) el.scrollTop = 0
})

function openValue(valueId: number) {
  void fileStore.setLibraryView({ valueId, conds: [], unsorted: false })
}

onMounted(() => {
  measure()
  if (rootRef.value && typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(measure)
    resizeObserver.observe(rootRef.value)
  }
  restoreScroll()
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  resizeObserver = null
  const el = scrollerInst.value?.$el
  if (el) scrollMemory.set(memoryKey, el.scrollTop)
})
</script>

<script lang="ts">
/** 「标签页:库:维度」→ 取值墙的滚动位置；只在本次会话里记着 */
const scrollMemory = new Map<string, number>()
</script>

<style scoped>
.library-value-wall {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  animation: th-fade-in var(--motion-base) var(--ease-out);
}

/* ── 工具条 ── */
.wall-tools {
  flex-shrink: 0;
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 14px 20px 4px;
}

.wall-search {
  display: flex;
  align-items: center;
  gap: 6px;
  width: 220px;
  height: 30px;
  padding: 0 8px 0 10px;
  border: 1px solid var(--color-border);
  border-radius: 8px;
  background: var(--color-bg-primary);
  color: var(--color-text-tertiary);
  transition:
    border-color var(--motion-fast) ease,
    box-shadow var(--motion-base) ease;
}

.wall-search:focus-within {
  border-color: var(--fc);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--fc) 16%, transparent);
}

.wall-search input {
  flex: 1;
  min-width: 0;
  border: 0;
  outline: 0;
  background: transparent;
  font-size: 13px;
  color: var(--color-text-primary);
}

.wall-search input::placeholder {
  color: var(--color-text-tertiary);
}

.wall-search-clear {
  flex-shrink: 0;
  width: 18px;
  height: 18px;
  display: grid;
  place-items: center;
  border-radius: 50%;
  color: var(--color-text-tertiary);
}

.wall-search-clear:hover {
  background: var(--color-bg-tertiary);
  color: var(--color-text-primary);
}

.wall-sort {
  display: inline-flex;
  flex-shrink: 0;
  padding: 2px;
  border-radius: 10px;
  background: var(--color-bg-tertiary);
}

.wall-sort button {
  height: 26px;
  padding: 0 12px;
  border-radius: 8px;
  font-size: 12px;
  color: var(--color-text-secondary);
  transition:
    background-color var(--motion-fast) ease,
    color var(--motion-fast) ease;
}

.wall-sort button.on {
  background: var(--color-bg-primary);
  color: var(--color-text-primary);
  font-weight: 600;
  box-shadow: var(--shadow-sm);
}

.wall-total {
  margin-left: auto;
  font-size: 12px;
  color: var(--color-text-tertiary);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

/* ── 墙 ── */
.wall-scroll {
  flex: 1;
  min-height: 0;
  /* 滚动条出现与否不改变可用宽度，否则列数会来回跳 */
  scrollbar-gutter: stable;
}

.wall-pad {
  height: 10px;
}

.wall-pad.end {
  height: 22px;
}

.wall-row {
  display: grid;
  align-items: start;
  box-sizing: border-box;
}

.value-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  min-width: 0;
  box-sizing: border-box;
  padding: 14px 8px 12px;
  border: 1px solid transparent;
  border-radius: var(--radius-lg);
  text-align: center;
  color: var(--color-text-primary);
  transition:
    background-color var(--motion-base) var(--ease-standard),
    border-color var(--motion-fast) ease,
    box-shadow var(--motion-base) var(--ease-standard);
}

.value-card:hover,
.value-card:focus-visible {
  background: var(--glass-bg);
  border-color: color-mix(in srgb, var(--fc) 45%, transparent);
  box-shadow: var(--shadow-lg);
}

.value-card:focus-visible {
  outline: 2px solid var(--fc);
  outline-offset: -2px;
}

.value-card:hover .facet-avatar {
  scale: 1.06;
}

/* 文字区高度固定：名字一行或两行，数量都紧跟在名字下面，多出来的空白留在卡片底部 */
.value-text {
  flex-shrink: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  height: 56px;
  min-width: 0;
}

.value-name {
  font-size: 13px;
  font-weight: 600;
  line-height: 18px;
  max-height: 36px;
  overflow: hidden;
  overflow-wrap: anywhere;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}

.value-count {
  font-size: 12px;
  line-height: 18px;
  color: var(--color-text-tertiary);
  font-variant-numeric: tabular-nums;
}

/* 分类卡片：左对齐，常驻底色与边框 */
.category .value-card {
  align-items: stretch;
  padding: 10px;
  text-align: left;
  background: var(--glass-bg);
  border-color: var(--color-border);
  box-shadow: var(--shadow-sm);
}

.category .value-card:hover,
.category .value-card:focus-visible {
  border-color: color-mix(in srgb, var(--fc) 45%, transparent);
  box-shadow: var(--shadow-lg);
}

.category .value-card .cover-mosaic {
  flex-shrink: 0;
  width: 100%;
}

.category .value-text {
  height: 40px;
}

.category .value-name {
  font-size: 14px;
  line-height: 20px;
  max-height: 20px;
  -webkit-line-clamp: 1;
}

/* ── 加载中、没有内容、查不到 ── */
.wall-status {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding: 48px 20px;
  text-align: center;
  font-size: 14px;
  color: var(--color-text-secondary);
  animation: th-rise-in var(--motion-slow) var(--ease-out);
}

.wall-status p {
  margin: 0;
  max-width: 46ch;
  line-height: 1.7;
}

.wall-loading {
  font-size: 20px;
  color: var(--color-text-tertiary);
  animation: spin 1s linear infinite;
}

.wall-link {
  padding: 4px 12px;
  border: 1px solid var(--color-border);
  border-radius: 14px;
  font-size: 13px;
  color: var(--color-text-secondary);
  transition:
    border-color var(--motion-fast) ease,
    color var(--motion-fast) ease;
}

.wall-link:hover {
  border-color: var(--fc);
  color: var(--color-text-primary);
}

@media (max-width: 860px) {
  .wall-tools {
    flex-wrap: wrap;
  }
}
</style>
