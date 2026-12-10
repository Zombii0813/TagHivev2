import { computed, onScopeDispose, ref, watch, type Ref } from 'vue'

/** 封面的加载状态：与 useThumbnail 的 status 同一套取值 */
export type CoverStatus = 'pending' | 'ready' | 'error'

/** 从请求到出图这么快，说明命中了缓存，不再淡入 */
export const FAST_LOAD_MS = 100
/** 略长于 --motion-slow（320ms）：等新图淡入完成再撤掉垫底的旧图 */
export const STALE_HOLD_MS = 360

/**
 * 判断 <img> 当前显示的是不是这个地址：src 换过之后，旧地址迟到的 load 不能算新图就绪。
 *
 * @param image 触发事件的图片元素；没有 currentSrc（测试桩）时视为当前地址
 * @param url 期望的地址（可以是相对地址）
 * @returns 是当前地址时为 true
 */
export function isCurrentSource(image: Pick<HTMLImageElement, 'currentSrc'> | null | undefined, url: string): boolean {
  if (!image?.currentSrc) return true
  return image.currentSrc === new URL(url, location.href).href
}

/**
 * 网格卡片封面的换图双缓冲：界面上只出现“占位→图”或“旧图→新图”，不在占位与真图之间来回切换。
 *
 * - 新地址的图载入并解码完成前，上一张已经显示的图垫在下面（staleUrl），不退回占位；
 *   新图淡入完成后再撤掉旧图。地址变成空串（没有封面可显示）或加载失败时不留旧图。
 * - 从请求到出图不到 FAST_LOAD_MS（命中缓存）时不淡入（instant），重新出现的卡片直接显示。
 * - 创建时状态已经就绪（卡片重建、记忆里这张图载入过），第一帧就直接显示，不经过占位、也不淡入。
 *
 * 必须在封面状态（useThumbnail 等）建好之后调用，保证初值正确。
 *
 * @param url 当前要显示的封面地址；空串表示没有封面
 * @param status 当前地址的加载状态
 * @param now 取当前时间（毫秒）的函数，测试可替换
 * @returns shown 当前地址的图已经可以显示；staleUrl 垫底旧图的地址；instant 本次出图不淡入；
 *   present 新图 load 后调用（等解码完成再换上）；drop 立即撤掉旧图与已显示记录
 */
export function useCoverSwap(
  url: Ref<string>,
  status: Ref<CoverStatus>,
  now: () => number = () => performance.now(),
) {
  // 最近一次真正显示出来的地址；只有它才能拿来垫底
  const shownUrl = ref(status.value === 'ready' ? url.value : '')
  const staleUrl = ref('')
  const instant = ref(!!shownUrl.value)
  const shown = computed(() => !!url.value && status.value === 'ready' && shownUrl.value === url.value)
  let requestedAt = now()
  let timer: ReturnType<typeof setTimeout> | undefined

  watch(url, next => {
    requestedAt = now()
    instant.value = false
    clearTimeout(timer)
    if (!next) {
      staleUrl.value = ''
      shownUrl.value = ''
      return
    }
    // 上一张已经显示的图垫在下面；连续换了几次地址都还没出图时，垫的仍是最初那张
    staleUrl.value = shownUrl.value !== next ? shownUrl.value : ''
  })

  watch(status, next => {
    if (next === 'error') drop()
    // 同一地址退回等待（记忆里出过真图，这次却回了透明占位）：它不算显示过
    else if (next !== 'ready' && shownUrl.value === url.value) shownUrl.value = ''
  })

  /** 新图已解码：换上它；有垫底旧图时等淡入完成再撤掉 */
  function settle() {
    instant.value = now() - requestedAt < FAST_LOAD_MS
    shownUrl.value = url.value
    clearTimeout(timer)
    if (staleUrl.value) timer = setTimeout(() => { staleUrl.value = '' }, instant.value ? 0 : STALE_HOLD_MS)
  }

  /**
   * 封面 <img> 触发 load 后调用：状态已就绪、且载入的是当前地址时，等解码完成再换上新图。
   *
   * @param image 触发 load 的图片元素；没有 decode（测试桩）时立即换上
   */
  function present(image?: HTMLImageElement | null) {
    const target = url.value
    if (!target || status.value !== 'ready' || !isCurrentSource(image, target)) return
    const done = () => { if (url.value === target && status.value === 'ready') settle() }
    if (image && typeof image.decode === 'function') image.decode().then(done, done)
    else done()
  }

  /** 撤掉垫底旧图与已显示记录（加载失败时） */
  function drop() {
    clearTimeout(timer)
    staleUrl.value = ''
    shownUrl.value = ''
  }

  onScopeDispose(() => clearTimeout(timer))
  return { shown, staleUrl, instant, present, drop }
}
