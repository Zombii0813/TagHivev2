// 网格卡片（UI-08-03 文件卡片、UI-08-15 媒体卡片）共用的取图规格与文件卡片尺寸。
//
// 文件区按行虚拟化，每行高度必须事先算得出来：FileCard.vue 的内联样式与
// BrowserView 的行高计算共用这里的常量，外观样式见 styles/cards.css。

import type { ThumbnailSize } from '../api/thumbnails'
import { MEDIA_CARD_GAP, MEDIA_CARD_PADDING } from './libraryDisplay'

/**
 * 网格卡片封面的取图规格：原比例、不铺底，前端用 object-fit: cover 填满封面框并居中裁剪。
 *
 * 取 large-fit 而不是 medium-fit：填满时要以画面短边覆盖封面框，medium-fit 的 16:9 画面
 * 只有 135 像素高，放大后会发糊。也不要按卡片大小动态切换规格：跨过阈值时地址会变，
 * 缓存未命中时后端先回 1×1 透明占位，整片卡片会闪一次。
 */
export const GRID_COVER_SIZE: ThumbnailSize = 'large-fit'

/** 两种卡片共用的四周内边距（与媒体卡片同一份数）：选中时的底色从封面四周露出来这么宽 */
export const CARD_PADDING = MEDIA_CARD_PADDING
/** 两种卡片共用的区块间隔：封面与标题之间这么宽，标题与信息行之间往回收一半 */
export const CARD_GAP = MEDIA_CARD_GAP

/** 文件卡片文字区高度：文件名一行（18）、间隔 4、大小与标签一行（18） */
export const FILE_CARD_INFO_HEIGHT = 40

/**
 * 文件卡片的总高度。
 *
 * 卡片宽 = size（含 1px 透明边框）；方形封面边长 = size - 2 - CARD_PADDING * 2，
 * 所以总高 = 边框 2 + 内边距 12 + 封面 + 间隔 + 文字区 = size + CARD_GAP + FILE_CARD_INFO_HEIGHT。
 *
 * @param size 卡片大小滑块的值（像素），即卡片宽度
 * @returns 卡片高度（像素），含上下边框
 */
export function fileCardHeight(size: number): number {
  return size + CARD_GAP + FILE_CARD_INFO_HEIGHT
}
