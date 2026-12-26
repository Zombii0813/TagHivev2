// 框选（UI-08-10）在虚拟网格里的命中计算：纯函数，不碰 DOM 与 store。
//
// 虚拟网格只渲染眼前的几行，回收的行还留在 DOM 里、带着旧文件的 id，滚出去的行则根本不在，
// 逐个量单元格会漏选，也会把刚选中的又去掉；所以按行列算出框住的是第几个到第几个文件。

/** 框选矩形，四条边都是视口坐标 */
export interface LassoBox {
  left: number
  top: number
  right: number
  bottom: number
}

/** 网格的几何量；left、top 是第一行左上角的视口坐标（可以在视口外），其余是像素尺寸 */
export interface LassoGrid {
  left: number
  top: number
  /** 行高，含行内上下留白 */
  rowHeight: number
  /** 行内上下留白，卡片本体不含这一段 */
  inset: number
  cellWidth: number
  gap: number
  columns: number
}

/**
 * 框选矩形碰到了哪些文件。碰到卡片一角就算；只碰到卡片之间的空隙或刚好贴边不算。
 *
 * @param box 框选矩形
 * @param grid 网格的几何量
 * @param count 文件总数
 * @returns 命中的文件在列表里的下标，从小到大
 */
export function lassoIndexes(box: LassoBox, grid: LassoGrid, count: number): number[] {
  const { left, top, rowHeight, inset, cellWidth, gap, columns } = grid
  const hits: number[] = []
  if (count <= 0 || columns <= 0 || rowHeight <= 0) return hits

  const cols: number[] = []
  for (let col = 0; col < columns; col++) {
    const x = left + col * (cellWidth + gap)
    if (x < box.right && x + cellWidth > box.left) cols.push(col)
  }
  if (!cols.length) return hits

  // 第 row 行卡片占 [top + row × rowHeight + inset, top + (row + 1) × rowHeight − inset]
  const firstRow = Math.max(0, Math.floor((box.top - top + inset) / rowHeight))
  const lastRow = Math.min(
    Math.ceil(count / columns) - 1,
    Math.ceil((box.bottom - top - inset) / rowHeight) - 1,
  )
  for (let row = firstRow; row <= lastRow; row++) {
    for (const col of cols) {
      const index = row * columns + col
      if (index < count) hits.push(index)
    }
  }
  return hits
}
