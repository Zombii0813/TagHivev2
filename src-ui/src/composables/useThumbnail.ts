import { computed, onUnmounted, ref, watch, type Ref } from 'vue'
import { thumbnailApi, type ThumbnailSize } from '../api/thumbnails'
import { apiClient } from '../api/client'
import { wsClient } from '../api/websocket'
import type { ThumbnailReadyEvent, ThumbnailSource } from '../types'
import { createLruMemory } from '../utils/coverMemory'

const consumers = new Map<string, number>()
let visibilityTimer: ReturnType<typeof setTimeout> | undefined
function updateVisibility(path: string | undefined, delta: number) {
  if (!path) return
  const count = (consumers.get(path) ?? 0) + delta
  if (count > 0) consumers.set(path, count)
  else consumers.delete(path)
  clearTimeout(visibilityTimer)
  visibilityTimer = setTimeout(() => {
    void apiClient.post('/api/thumbnails/async/visible', [...consumers.keys()]).catch(() => {})
  }, 150)
}

/**
 * 缩略图身份：同一文件、同一规格、同一内容版本才算同一张图。
 *
 * 后端缓存键含文件的 mtime 与大小，同一身份的缩略图内容不会变。
 */
function identityOf(file: ThumbnailSource | undefined, size: ThumbnailSize): string {
  return file ? `${file.id}:${size}:${file.modified_at}-${file.size}` : ''
}

// 已确认拿到真图的重试序号：卡片重建时沿用同一地址，浏览器直接从内存缓存出图
const readyAttempts = createLruMemory<number>()
// 回过 1×1 透明占位的最大重试序号：同一页面里浏览器按地址复用已取回的图片（不看 no-store），
// 之后只能用更大的序号，否则重建的卡片会拿回缓存里的占位，要再等一轮重试才出图
const placeholderAttempts = createLruMemory<number>()

/** 清空缩略图的跨实例记忆（测试用：模块级记忆会在用例之间残留） */
export function resetThumbnailMemory() {
  readyAttempts.reset()
  placeholderAttempts.reset()
}

/**
 * 卡片和详情共用缩略图状态；透明占位保持 pending，丢失通知后有限重试。
 *
 * size 可以是方形规格，也可以是原比例规格（如 medium-fit）；后端在 thumbnail_ready 事件里
 * 原样回报规格名，按 size 比对即可区分同一文件的不同规格。
 *
 * 为了让界面稳定、不在占位与真图之间来回切换：
 * - 只在文件的 id、modified_at、size 变化时重置。列表刷新把文件换成内容相同的新对象时不重置，
 *   已经显示的图保持不动，也不重新请求。
 * - 同一身份的图载入成功过（跨实例记忆），卡片重建（滚动回收、列数变化）时沿用同一地址并直接就绪；
 *   回过透明占位的地址不再复用。
 * - 已经就绪时忽略 thumbnail_ready：同一身份的缩略图内容不会变，再请求一遍只会先退回占位。
 *
 * @param file 要取缩略图的文件；为 undefined 时不取图。只用到 id、path、size、modified_at，
 *   文件摘要之外，目录卡片拼图用的封面文件（ChildDir.cover_files）也能直接传进来
 * @param size 取图规格
 * @returns url 当前地址；status 加载状态；onLoad/onError 交给 <img> 的事件；retry 重新取图
 */
export function useThumbnail(file: Ref<ThumbnailSource | undefined>, size: ThumbnailSize) {
  const status = ref<'pending' | 'ready' | 'error'>('pending')
  // 地址上的重试序号：换一个序号就绕开浏览器对同一地址的复用
  const attempt = ref(0)
  let attempts = 0
  let timer: ReturnType<typeof setTimeout> | undefined
  const identity = () => identityOf(file.value, size)
  const url = computed(() => file.value
    ? `${thumbnailApi.getThumbnailUrl(file.value.id, size)}&v=${file.value.modified_at}-${file.value.size}&retry=${attempt.value}` : '')
  function retry() {
    clearTimeout(timer)
    status.value = 'pending'
    // 跳过回过占位的序号：这些地址在浏览器里可能还缓存着 1×1
    attempt.value = Math.max(attempt.value, placeholderAttempts.get(identity()) ?? -1) + 1
  }
  function schedule() {
    clearTimeout(timer)
    if (++attempts > 4) { status.value = 'error'; return }
    timer = setTimeout(retry, 1500 * attempts)
  }
  function onLoad(event: Event) {
    const image = event.target as HTMLImageElement
    if (image.currentSrc !== new URL(url.value, location.href).href) return
    const key = identity()
    // 后端缓存未命中时回 1×1 透明占位；原比例规格的细长画面可能只有一边是 1 像素，要两边一起判断
    if (image.naturalWidth <= 1 && image.naturalHeight <= 1) {
      // 记忆里这个地址出过真图、这次却是占位：后端缓存被清理过，这条记忆作废
      if (readyAttempts.get(key) === attempt.value) readyAttempts.forget(key)
      placeholderAttempts.remember(key, Math.max(attempt.value, placeholderAttempts.get(key) ?? -1))
      status.value = 'pending'
      schedule()
      return
    }
    clearTimeout(timer)
    readyAttempts.remember(key, attempt.value)
    status.value = 'ready'
  }
  function onError() {
    status.value = 'error'
    clearTimeout(timer)
    // 出错的地址不再当作“出过真图”沿用
    const key = identity()
    if (key && readyAttempts.get(key) === attempt.value) readyAttempts.forget(key)
  }
  const off = wsClient.on<ThumbnailReadyEvent>('thumbnail_ready', data => {
    if (data.file_path !== file.value?.path || data.size !== size) return
    // 已经显示真图：同一身份的缩略图内容不会变，再请求一遍只会先退回占位
    if (status.value === 'ready') return
    if (data.success) retry()
    else onError()
  })
  let registered: string | undefined
  watch(() => file.value?.path, path => {
    updateVisibility(registered, -1)
    registered = path
    updateVisibility(registered, 1)
  }, { immediate: true })
  // 多源写法让 Vue 逐项比较：getter 返回新数组时每次都算“变了”，列表换成新对象就会误重置
  watch([() => file.value?.id, () => file.value?.modified_at, () => file.value?.size], () => {
    clearTimeout(timer)
    attempts = 0
    const key = identity()
    const known = key ? readyAttempts.get(key) : undefined
    if (known !== undefined) {
      attempt.value = known
      status.value = 'ready'
    } else {
      attempt.value = key ? (placeholderAttempts.get(key) ?? -1) + 1 : 0
      status.value = 'pending'
    }
  }, { immediate: true })
  onUnmounted(() => { off(); clearTimeout(timer); updateVisibility(registered, -1) })
  return { url, status, onLoad, onError, retry: () => { attempts = 0; retry() } }
}
