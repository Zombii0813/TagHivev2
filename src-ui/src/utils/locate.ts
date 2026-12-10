// UI-07「定位」按钮的纯计算：在选中的文件里挑一个滚过去。
//
// 不碰 DOM 与 store：盒子与视口由视图量好传进来，都用滚动内容里的像素坐标。
// 只由当前视口位置决定结果，不记上一次定位到了谁；只去最近的那一个，不在多个选中项之间轮换。

/** 一张卡片（或一个列表行）在滚动内容里的位置：顶边与高度 */
export interface LocateBox {
  top: number
  height: number
}

/** 滚动容器的视口：当前滚动位置、可视高度、最大可滚动位置 */
export interface LocateViewport {
  scrollTop: number
  height: number
  maxScroll: number
}

/** 定位的结果：目标在 boxes 里的下标，以及要不要滚动（已经在眼前的只闪一下） */
export interface LocateTarget {
  index: number
  scroll: boolean
}

/**
 * 让这张卡片完整露出最少要滚多少像素；0 表示已经完整在视口里。
 *
 * 被视口边切掉一截的不算可见；卡片比视口还高、已经盖满视口时算可见（再滚也露不全）。
 * 不到 1px 的差当作 0：缩放比例不是整数时滚动位置带小数。
 *
 * @param box 卡片的位置
 * @param view 视口
 * @returns 距离（像素）
 */
export function revealDistance(box: LocateBox, view: LocateViewport): number {
  const above = view.scrollTop - box.top
  const below = box.top + box.height - (view.scrollTop + view.height)
  if (above > 0 && below > 0) return 0
  const distance = Math.max(0, above, below)
  return distance <= 1 ? 0 : distance
}

/**
 * 把这张卡片滚到视口垂直居中时的滚动位置，夹在可滚动范围内。
 *
 * @param box 卡片的位置
 * @param view 视口
 * @returns 目标 scrollTop
 */
export function centeredScrollTop(box: LocateBox, view: LocateViewport): number {
  const top = Math.round(box.top + box.height / 2 - view.height / 2)
  return Math.max(0, Math.min(Math.max(0, view.maxScroll), top))
}

/**
 * 在选中的文件里挑定位目标。
 *
 * - 眼前一个选中的都没有：去离视口最近的那个（同一行、或上下等距时取列表里靠前的）。
 * - 眼前已经有选中的（不管别处还有没有）：最近的就在眼前，不滚动，
 *   目标是眼前这些里离视口中心最近的那个。
 *
 * 距离相同时，prefer 指的那一个优先（传详情栏正在显示的文件，闪的就是它）。
 *
 * @param boxes 选中文件的位置，按列表顺序
 * @param view 视口
 * @param prefer 距离相同时优先的下标；没有时传 -1 或不传
 * @returns 目标；boxes 为空时为 null
 */
export function pickLocateTarget(boxes: LocateBox[], view: LocateViewport, prefer = -1): LocateTarget | null {
  if (!boxes.length) return null
  const distances = boxes.map(box => revealDistance(box, view))
  const visible = (index: number) => distances[index] === 0

  /** 在 among 圈出的范围里取 score 最小的下标；并列时 prefer 优先，其次列表里靠前的 */
  const nearest = (score: (index: number) => number, among: (index: number) => boolean): number => {
    let best = -1
    let bestScore = Infinity
    for (let index = 0; index < boxes.length; index++) {
      if (!among(index)) continue
      const value = score(index)
      if (value < bestScore || (value === bestScore && index === prefer)) {
        best = index
        bestScore = value
      }
    }
    return best
  }

  if (!distances.some(distance => distance === 0)) {
    return { index: nearest(index => distances[index], () => true), scroll: true }
  }
  const center = view.scrollTop + view.height / 2
  const offCenter = (index: number) => Math.abs(boxes[index].top + boxes[index].height / 2 - center)
  return { index: nearest(offCenter, visible), scroll: false }
}
