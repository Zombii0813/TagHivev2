<template>
  <Transition name="th-fade">
  <div v-if="store.isScanning || showDuration" class="background-tasks">
    <!-- 任务入口随任务开始/结束淡入淡出（外层 Transition），避免状态栏左侧内容突然出现或消失 -->
    <el-popover placement="top-start" trigger="click" :width="340">
      <template #reference>
        <el-button class="task-entry" size="small" text :title="summary" :aria-label="`查看后台任务：${summary}`">
          <el-icon :class="{ 'task-running': store.isScanning || job.running }"><Loading v-if="store.isScanning || job.running" /><Clock v-else /></el-icon>
          <span class="task-summary" role="status">{{ summary }}</span>
        </el-button>
      </template>
      <div class="task-details">
        <section v-if="store.isScanning" class="scan-task">
          <strong>工作区扫描</strong>
          <el-progress :percentage="store.scanProgress" :stroke-width="4" />
          <span>已处理 {{ store.scanCount }} / {{ store.scanTotal }}</span>
          <span v-if="store.scanCurrentFile" class="task-path">{{ store.scanCurrentFile }}</span>
          <el-button size="small" @click="wsClient.cancelScan()">取消全部扫描</el-button>
        </section>
        <section v-if="showDuration" class="coverage">
          <strong>媒体时长</strong>
          <span v-if="error" class="task-error" role="alert">{{ error }}</span>
          <span v-if="coverageLoaded">时长覆盖 {{ coverage.known }} / {{ coverage.total }}</span>
          <span v-else-if="!error">正在读取覆盖率…</span>
          <span>按时长排序时自动补探测，未知时长排在末尾。</span>
          <template v-if="job.running">
            <span>补探测 {{ job.processed }} / {{ job.total }}（失败 {{ job.failed }}）</span>
            <el-progress :percentage="job.total ? Math.min(100, Math.round(job.processed / job.total * 100)) : 0" :stroke-width="4" />
            <el-button size="small" :disabled="busy" @click="cancel">取消补探测</el-button>
            <span>取消将在当前文件结束后生效</span>
          </template>
          <el-button v-else size="small" :loading="busy" :disabled="!coverageLoaded || coverage.probed >= coverage.total" @click="start">补探测未处理媒体</el-button>
          <el-button v-if="error" size="small" :disabled="busy" @click="refresh">重试读取</el-button>
        </section>
      </div>
    </el-popover>
  </div>
  </Transition>
</template>

<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { Clock, Loading } from '@element-plus/icons-vue'
import { apiClient } from '../api/client'
import { wsClient } from '../api/websocket'
import { useFileStore } from '../stores/files'
import { useAppStore } from '../stores/app'
import { useTagStore } from '../stores/tags'

const store = useFileStore(), app = useAppStore(), tagStore = useTagStore()
const coverage = ref({ total: 0, probed: 0, known: 0 })
const coverageLoaded = ref(false)
const job = ref<{ running: boolean; processed: number; total: number; failed: number; task_id?: string }>({ running: false, processed: 0, total: 0, failed: 0 })
const error = ref(''), busy = ref(false)
let timer: ReturnType<typeof setTimeout> | undefined
let version = 0, disposed = false
/** 补探测进行中每秒查一次进度，平时 2.5 秒查一次覆盖率；取消别的范围后很快就停，尽快再查 */
const RUNNING_POLL = 1000, IDLE_POLL = 2500, RESTART_POLL = 300
/** 补探测进行中每隔多少次查询重排一次列表：太勤会让列表一直跳动 */
const RELOAD_EVERY = 10
// 用户取消后不再自动补探测，直到手动点按钮或重新切到时长排序
let paused = false
// 当前任务的范围；不是由这里启动的任务（界面重载前留下的）为空
let jobScope = ''
/** 跑完一遍没有进展（磁盘未连接、文件还在写入）时，隔多久才自动重试 */
const RETRY_AFTER = 60_000
// 上次自动启动时的范围、覆盖率与时间，用来避免没有进展时连续重复启动
let attempted = '', attemptedAt = 0
let launching = false
let sinceReload = 0, reloadedKnown = 0
// 已经处理过「结束」的任务。小范围可能在两次查询之间就跑完，只看 running 的变化会漏掉
let endedTask: string | null | undefined = null
const showDuration = computed(() => store.sortBy === 'duration' || job.value.running || busy.value)
const summary = computed(() => {
  if (store.isScanning && job.value.running) return '任务 · 2（扫描、补探测）'
  if (store.isScanning) return `扫描 ${store.scanCount} / ${store.scanTotal}`
  if (job.value.running) return `补探测 ${job.value.processed} / ${job.value.total}`
  if (error.value) return '时长读取失败'
  return coverageLoaded.value ? `时长 ${coverage.value.known} / ${coverage.value.total}` : '正在读取时长…'
})
const scope = computed(() => {
  const tab = store.activeTab
  // 媒体库视角：范围就是库的查询（库的范围目录、收录类型与当前条件），不是某个目录；
  // 库还没就绪时为 null，不读覆盖率、不能补探测，免得拿空条件作用到全部文件
  if (tab.browseMode === 'library') return store.libraryScopeOf(tab)
  const folder = tab.browseMode !== 'all' && !!tab.currentFolderPath
  // 工作区视角与文件查询一致，不按属于媒体库的标签（以前留在条件里的维度取值）过滤
  const tags = tab.searchQuery.tags?.length ? tagStore.withoutLibraryTags(tab.searchQuery.tags) : tab.searchQuery.tags
  const filtered = !!(tab.searchText || tab.searchType || tags?.length)
  return { ...tab.searchQuery, tags, root: folder ? tab.currentFolderPath : tab.isGlobalView ? undefined : tab.workspace,
    roots: tab.isGlobalView ? [...app.workspaces] : undefined, text: tab.searchText || undefined,
    types: tab.searchType ? [tab.searchType] : undefined,
    direct_root: folder && !filtered ? tab.currentFolderPath : undefined }
})
/** 范围的比较键：排序与分页不影响要补探测哪些文件，字段顺序与空条件也不算差别 */
const scopeKey = computed(() => {
  if (!scope.value) return ''
  const { sort_by: _by, sort_desc: _desc, offset: _offset, limit: _limit, with_media_meta: _meta, ...rest } = scope.value as Record<string, unknown>
  // 没有搜索词时是否匹配片名没有差别：取值墙与「全部」是同一批文件
  if (!rest.text) delete rest.include_title
  return JSON.stringify(Object.keys(rest).sort()
    // 空的 roots 表示没有任何文件，与不限范围不同，不能当作空条件略去
    .filter(key => rest[key] && (key === 'roots' || !Array.isArray(rest[key]) || (rest[key] as unknown[]).length))
    .map(key => [key, rest[key]]))
})
/** 重排列表：各标签页共用排序，都标记过期；当前标签页立即重载，拖拽中的推迟到松手 */
function reloadList() {
  sinceReload = 0; reloadedKnown = coverage.value.known
  void store.refreshChangedPaths()
}
/**
 * 按时长排序时自动补探测当前范围，不必逐个点开文件。
 *
 * 正在跑的是别的范围时先取消它，下一次查询再为当前范围启动，免得等一个大范围跑完；
 * 扫描期间不启动，避免与扫描争用数据库写锁。
 *
 * @returns 是否取消了别的范围的任务，需要尽快再查一次
 */
async function autoProbe(): Promise<boolean> {
  if (store.sortBy !== 'duration' || paused || launching || busy.value || store.isScanning) return false
  if (!coverageLoaded.value) return false
  if (coverage.value.probed >= coverage.value.total) {
    // 全部处理过了：以后同样的计数再出现（换了一个新文件）要重新启动
    attempted = ''
    return false
  }
  const attempt = `${scopeKey.value}|${coverage.value.probed}/${coverage.value.total}`
  launching = true
  try {
    if (job.value.running) {
      if (jobScope === scopeKey.value) return false
      await apiClient.delete('/api/media/probe')
      return true
    }
    if (attempt === attempted && Date.now() - attemptedAt < RETRY_AFTER) return false
    attempted = attempt; attemptedAt = Date.now()
    await launch()
  } catch {
    // 没启动成功不算尝试过，下一次查询再试
    attempted = ''
    error.value = '补探测启动失败，请稍后重试'
  } finally { launching = false }
  return false
}
/** 安排下一次查询，顶掉已经安排的那次 */
function schedule(delay: number) {
  clearTimeout(timer)
  timer = setTimeout(() => { timer = undefined; return refresh() }, delay)
}
async function refresh() {
  const request = ++version
  let delay = IDLE_POLL
  clearTimeout(timer); timer = undefined
  try {
    const [value, status] = await Promise.all([
      showDuration.value && scope.value ? apiClient.post<typeof coverage.value>('/api/media/coverage', scope.value, { retryOnNetworkError: true }) : Promise.resolve(null),
      apiClient.get<typeof job.value>('/api/media/probe'),
    ])
    if (disposed || request !== version) return
    // 首次查询时已经结束的任务与当前列表无关
    if (endedTask === null) endedTask = status.running ? undefined : status.task_id
    const finished = !status.running && status.task_id !== endedTask
    if (finished) endedTask = status.task_id
    if (value) { coverage.value = value; coverageLoaded.value = true }
    job.value = status; error.value = ''
    // 一个也没读到就不必重排；正在加载下一页时推迟，免得它的结果作废
    if (finished) { if (status.processed > status.failed) reloadList() }
    else if (status.running && store.sortBy === 'duration' && ++sinceReload >= RELOAD_EVERY
      && coverage.value.known > reloadedKnown && !store.activeTab.isLoading) reloadList()
    if (await autoProbe()) delay = RESTART_POLL
    else if (job.value.running) delay = RUNNING_POLL
    // 启动期间切走了排序：较新的那次查询没看到任务、不再轮询，由这里接着跟踪
    if (!disposed && request !== version && job.value.running && timer === undefined) schedule(delay)
  } catch { if (!disposed && request === version && showDuration.value) error.value = '时长覆盖率读取失败' }
  finally { if (!disposed && request === version && showDuration.value) schedule(delay) }
}
/** 为当前范围启动补探测 */
async function launch() {
  const key = scopeKey.value
  job.value = await apiClient.post('/api/media/probe', { ...scope.value })
  jobScope = key; sinceReload = 0; reloadedKnown = coverage.value.known
}
async function start() {
  if (!scope.value) return
  busy.value = true
  paused = false
  try { await launch(); await refresh() }
  catch { error.value = '补探测启动失败，请稍后重试' }
  finally { busy.value = false }
}
async function cancel() {
  busy.value = true
  paused = true
  try { await apiClient.delete('/api/media/probe'); await refresh() }
  catch { error.value = '取消失败，请重试' }
  finally { busy.value = false }
}
// 初始检查后台任务；只有时长排序下的范围变化需要立即重读覆盖率。
// 运行中的任务始终由轮询跟踪，避免普通名称搜索的每次输入都请求时长接口。
watch([() => store.sortBy === 'duration', () => store.sortBy === 'duration' ? scopeKey.value : ''], ([sorted], [wasSorted]) => {
  if (sorted && !wasSorted) { paused = false; attempted = '' }
  coverageLoaded.value = false
  void refresh()
}, { immediate: true })
// 文件有变化就值得再读：复制中的视频没写完时已读过一次，写完后计数可能与上次尝试时相同
const unsubscribe = ['file_changed', 'scan_completed'].map(event => wsClient.on(event, () => { attempted = '' }))
onUnmounted(() => { disposed = true; version++; clearTimeout(timer); unsubscribe.forEach(off => off()) })
</script>

<style scoped>
.background-tasks { display: flex; min-width: 0; max-width: 100%; }
.task-entry { min-width: 0; max-width: 100%; padding: 4px 0; }
.task-entry :deep(> span) { min-width: 0; }
.task-summary { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.task-entry .el-icon { flex-shrink: 0; margin-right: 6px; }
.task-details { display: flex; flex-direction: column; gap: 16px; max-height: min(70vh, 520px); overflow-y: auto; }
.scan-task, .coverage { display: flex; flex-direction: column; align-items: flex-start; gap: 10px; font-size: 12px; }
.task-details .el-progress { width: 100%; }
.task-details :deep(.el-button + .el-button) { margin-left: 0; }
.task-path { max-width: 100%; overflow-wrap: anywhere; color: var(--color-text-secondary); }
.task-error { color: var(--el-color-danger); }
.task-running { animation: task-spin 1s linear infinite; }
@keyframes task-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .task-running { animation: none; } }
</style>
