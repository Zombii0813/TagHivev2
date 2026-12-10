/**
 * 文件区布局突变时的 FLIP 过渡（UI-09 文件详情栏停靠开合让 UI-08 文件浏览区换列）。
 *
 * 详情栏停靠或收起会让中列一次性变窄或变宽，网格随之换列、整行重新居中。做法：
 * - First：布局变化之前，记下视口里带 data-flip-key 的卡片位置（MainLayout 在 DOM 更新之前通知）；
 * - Last：新布局渲染后量出新位置；
 * - Invert / Play：用反向位移把卡片放回旧位置，再动画归零；新出现在视口里的卡片淡入。
 * 只动 transform 与 opacity，不触发重排。
 *
 * 卡片外壳须带 data-flip-key（文件 `f:<id>`，目录 `d:<path>`）。
 *
 * 时序要求：新布局第一次绘制之前就要把反向位移加上。BrowserView 在 ResizeObserver 回调里
 * 接着 await nextTick() 再调 playFlip，都在同一帧的微任务里完成（WAAPI 动画创建后立即应用第 0 帧）；
 * 不能把这条链改成 requestAnimationFrame、setTimeout 或节流，否则会先露出一帧新布局。
 */
import { EASE_OUT, prefersReducedMotion } from './motion'

/** 本模块创建的动画标识，只取消自己创建的那些 */
const FLIP_ANIMATION_ID = 'th-layout-flip'
/** 一次最多处理的卡片数：超过时放弃 FLIP，退回整块淡入（极小卡片铺满大屏时） */
export const MAX_FLIP_ITEMS = 600
/** 快照的有效期：通知之后这么久还没等到宽度变化，就当这次没换布局 */
export const SNAPSHOT_TTL_MS = 600
/** 视口上下额外记录的范围，与虚拟列表的默认缓冲区相当：刚好在视口外的卡片也能滑进来 */
const VIEWPORT_MARGIN = 200
/** 小于这个位移（像素）不做动画 */
const MIN_DELTA = 1

/** 卡片左上角在视口里的位置 */
export interface FlipPoint {
  left: number
  top: number
}

/** 布局变化前拍下的卡片位置 */
export interface FlipSnapshot {
  /** data-flip-key → 位置（含正在进行的 transform，即用户看到的位置） */
  rects: Map<string, FlipPoint>
  /** 拍快照的时间（performance.now） */
  at: number
  /** 随后 FLIP 的时长（毫秒），与详情栏进出场同步 */
  duration: number
}

/** planFlip 的结果 */
export interface FlipPlan {
  /** 新旧布局里都有的卡片：从旧位置移到新位置要反向位移的量 */
  moves: { key: string; dx: number; dy: number }[]
  /** 只在新布局里出现的卡片 */
  enters: string[]
}

type Listener = (duration: number) => void
const listeners = new Set<Listener>()

// 正在进行的位移动画；重新开始或重新瞄准时先撤掉
const moving = new Set<Animation>()
// 正在进行的淡入动画；只有重新开始一轮 FLIP 时才撤掉，重新瞄准时让它们接着淡完
const fading = new Set<Animation>()
// 上一轮 FLIP 的终点（不含动画位移的布局位置），重新瞄准时据此还原上一帧画出来的位置
let lastLayout = new Map<string, FlipPoint>()

/** 当前时间（毫秒）；没有 performance 的环境退回 Date.now */
function now(): number {
  return typeof performance !== 'undefined' ? performance.now() : Date.now()
}

/** 运行环境能做 Web Animations、且用户没开「减少动态效果」 */
function canAnimate(root: HTMLElement): boolean {
  return typeof root.animate === 'function' && typeof root.getBoundingClientRect === 'function' && !prefersReducedMotion()
}

/**
 * 登记「文件区布局即将突变」的回调。
 *
 * @param fn 回调，参数是随后 FLIP 的时长（毫秒）
 * @returns 注销函数
 */
export function onBeforeLayoutShift(fn: Listener): () => void {
  listeners.add(fn)
  return () => { listeners.delete(fn) }
}

/**
 * 通知文件区：布局马上要变了，趁 DOM 还没更新记下卡片当前（已绘制）的位置。
 *
 * 必须在 Vue 给引起布局变化的组件打补丁之前调用：MainLayout 用自己组件里的 pre watcher
 * （同一组件的 pre 任务排在它的渲染任务之前），晚到打补丁之后就拍不到旧位置了。
 *
 * @param duration 随后 FLIP 的时长（毫秒）
 */
export function notifyBeforeLayoutShift(duration = 320): void {
  listeners.forEach(fn => fn(duration))
}

/**
 * 量出 root 视口（上下各放宽 margin）内带 data-flip-key 的元素位置。只读不写。
 *
 * @param root 滚动容器
 * @param margin 视口上下放宽的像素
 * @returns key → 元素与位置；数量超过 MAX_FLIP_ITEMS 时返回 null
 */
function measure(root: HTMLElement, margin: number): Map<string, { el: HTMLElement; point: FlipPoint; inView: boolean }> | null {
  const view = root.getBoundingClientRect()
  const result = new Map<string, { el: HTMLElement; point: FlipPoint; inView: boolean }>()
  for (const el of root.querySelectorAll<HTMLElement>('[data-flip-key]')) {
    const rect = el.getBoundingClientRect()
    if (rect.bottom < view.top - margin || rect.top > view.bottom + margin) continue
    if (rect.right < view.left || rect.left > view.right) continue
    const key = el.dataset.flipKey
    if (!key) continue
    const inView = rect.bottom > view.top && rect.top < view.bottom
    result.set(key, { el, point: { left: rect.left, top: rect.top }, inView })
    if (result.size > MAX_FLIP_ITEMS) return null
  }
  return result
}

/**
 * 记下 root 视口内卡片的位置（含正在进行的 transform，即用户看到的位置）。
 *
 * @param root 滚动容器
 * @param duration 随后 FLIP 的时长（毫秒）
 * @returns 快照；运行环境不支持动画、开了减少动态效果或卡片过多时返回 null
 */
export function captureFlipRects(root: HTMLElement, duration = 320): FlipSnapshot | null {
  if (!canAnimate(root)) return null
  const measured = measure(root, VIEWPORT_MARGIN)
  if (!measured) return null
  const rects = new Map<string, FlipPoint>()
  for (const [key, { point }] of measured) rects.set(key, point)
  return { rects, at: now(), duration }
}

/**
 * 快照是否还在有效期内。
 *
 * @param snapshot 快照
 * @param at 当前时间（毫秒），测试可传入
 * @returns 有效时为 true
 */
export function isSnapshotFresh(snapshot: FlipSnapshot | null | undefined, at = now()): snapshot is FlipSnapshot {
  return !!snapshot && at - snapshot.at < SNAPSHOT_TTL_MS
}

/**
 * 纯函数：比较新旧两组位置，算出每张卡片要反向位移的量。
 *
 * @param first 旧位置
 * @param last 新位置
 * @returns moves 两边都有、位移不小于 1px 的卡片；enters 只在新位置里出现的卡片
 */
export function planFlip(first: Map<string, FlipPoint>, last: Map<string, FlipPoint>): FlipPlan {
  const moves: FlipPlan['moves'] = []
  const enters: string[] = []
  for (const [key, to] of last) {
    const from = first.get(key)
    if (!from) { enters.push(key); continue }
    const dx = from.left - to.left
    const dy = from.top - to.top
    if (Math.abs(dx) >= MIN_DELTA || Math.abs(dy) >= MIN_DELTA) moves.push({ key, dx, dy })
  }
  return { moves, enters }
}

/**
 * 纯函数：挑一张锚点卡片，换列后让它留在原来的视口位置。
 *
 * @param rects 快照里的位置
 * @param preferred 优先的 key（活动文件：点开详情时被点的那张留在指针下）
 * @returns 锚点 key；快照为空时为 null
 */
export function pickFlipAnchor(rects: Map<string, FlipPoint>, preferred: string | null): string | null {
  if (preferred && rects.has(preferred)) return preferred
  let best: string | null = null
  let bestPoint: FlipPoint | null = null
  for (const [key, point] of rects) {
    // 视口最上方一行里最左边的那张；同一行的 top 可能有亚像素误差
    if (!bestPoint || point.top < bestPoint.top - 0.5 || (Math.abs(point.top - bestPoint.top) <= 0.5 && point.left < bestPoint.left)) {
      best = key
      bestPoint = point
    }
  }
  return best
}

/**
 * 纯函数：换列后保持锚点卡片所在行的视口位置不变时的新滚动位置（虚拟列表按行号换算）。
 *
 * 新 scrollTop = 旧 scrollTop + (新行号 − 旧行号) × 行高 + 列表前插槽的高度差。
 *
 * @param a.index 锚点文件在列表里的序号
 * @param a.oldColumns 换列前的列数
 * @param a.newColumns 换列后的列数
 * @param a.rowHeight 行高（像素）
 * @param a.scrollTop 换列前的滚动位置
 * @param a.beforeDelta 列表前插槽（媒体库页头）新高度减旧高度
 * @returns 新的滚动位置，不小于 0
 */
export function anchoredScrollTop(a: {
  index: number
  oldColumns: number
  newColumns: number
  rowHeight: number
  scrollTop: number
  beforeDelta?: number
}): number {
  const oldRow = Math.floor(a.index / Math.max(1, a.oldColumns))
  const newRow = Math.floor(a.index / Math.max(1, a.newColumns))
  return Math.max(0, a.scrollTop + (newRow - oldRow) * a.rowHeight + (a.beforeDelta ?? 0))
}

/** 撤掉一组动画并清空 */
function cancelAll(set: Set<Animation>) {
  for (const animation of set) animation.cancel()
  set.clear()
}

/** 登记一条动画，结束或被撤掉后自动移出 */
function track(set: Set<Animation>, animation: Animation) {
  set.add(animation)
  const done = () => { set.delete(animation) }
  animation.addEventListener?.('finish', done)
  animation.addEventListener?.('cancel', done)
}

/**
 * 按旧位置播放一轮 FLIP。
 *
 * 先撤掉上一轮的动画再统一测量（先读后写，只触发一次布局）：旧位置有记录的卡片从旧位置移到新位置，
 * 新出现在视口里的卡片淡入。
 *
 * @param root 滚动容器
 * @param first 旧位置（captureFlipRects 的结果）
 * @param keepFades 重新瞄准时为 true：正在淡入的卡片接着淡完，不重新开始
 * @returns 实际播放了动画时为 true
 */
export function playFlip(root: HTMLElement, first: FlipSnapshot, keepFades = false): boolean {
  if (!canAnimate(root)) return false
  cancelAll(moving)
  if (!keepFades) cancelAll(fading)
  const measured = measure(root, VIEWPORT_MARGIN)
  if (!measured) { lastLayout = new Map(); return false }
  const last = new Map<string, FlipPoint>()
  for (const [key, { point }] of measured) last.set(key, point)
  lastLayout = last
  const { moves, enters } = planFlip(first.rects, last)
  const duration = Math.max(1, first.duration)
  for (const { key, dx, dy } of moves) {
    const el = measured.get(key)!.el
    track(moving, el.animate(
      [{ transform: `translate(${dx}px, ${dy}px)` }, { transform: 'none' }],
      { duration, easing: EASE_OUT, id: FLIP_ANIMATION_ID },
    ))
  }
  if (!keepFades) {
    for (const key of enters) {
      const entry = measured.get(key)!
      if (!entry.inView) continue
      track(fading, entry.el.animate(
        [{ opacity: 0 }, { opacity: 1 }],
        { duration: duration * 0.7, delay: duration * 0.3, fill: 'backwards', easing: EASE_OUT, id: FLIP_ANIMATION_ID },
      ))
    }
  }
  return moves.length > 0 || enters.length > 0
}

/**
 * FLIP 进行中又发生了一次布局变化（工具栏换成两行、媒体库页头折行）：从用户上一帧看到的位置接着平滑过去。
 *
 * 上一帧画出来的位置 = 上一轮的终点 + 当时的动画位移；动画位移由「含动画的视觉位置 − 新布局位置」得出。
 * 这样即使新布局已经先一步改了 DOM，也不会露出跳变。还在同一帧里（动画仍在第 0 帧）时，
 * 算出来的正是最初快照里的位置。
 *
 * @param root 滚动容器
 * @param duration 剩余时长（毫秒）
 * @returns 实际重新播放了动画时为 true；没有进行中的 FLIP 时为 false
 */
export function retargetFlip(root: HTMLElement, duration: number): boolean {
  if (!moving.size || !canAnimate(root)) return false
  const visual = measure(root, VIEWPORT_MARGIN)
  if (!visual) return false
  cancelAll(moving)
  const layout = measure(root, VIEWPORT_MARGIN)
  if (!layout) return false
  const rects = new Map<string, FlipPoint>()
  for (const [key, { point }] of visual) {
    const previous = lastLayout.get(key)
    const current = layout.get(key)?.point
    rects.set(key, previous && current
      ? { left: previous.left + point.left - current.left, top: previous.top + point.top - current.top }
      : point)
  }
  return playFlip(root, { rects, at: now(), duration }, true)
}
