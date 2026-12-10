// 封面裁剪：按封面比例在原图上框出一块，导出成图片再上传。
// 这里只放纯计算与导出，选框的拖动交给 CoverCropper.vue。
// 选框一律用原图的像素坐标，显示时再换算成百分比，换窗口大小不影响选框。

/** 原图上的裁剪选框（原图像素坐标） */
export interface CropRect {
  x: number
  y: number
  width: number
  height: number
}

/** 拖动缩放的角：nw 左上、ne 右上、sw 左下、se 右下 */
export type CropCorner = 'nw' | 'ne' | 'sw' | 'se'

/** 导出图的长边上限：封面只在卡片与详情栏里显示，再大也看不出区别 */
export const CROP_MAX_EDGE = 1600
/** 选框宽度的下限（原图像素）；原图本身更小时以原图能容纳的最大选框为准 */
export const CROP_MIN_WIDTH = 32

/**
 * 原图里能放下的最大选框尺寸。
 *
 * @param imageWidth 原图宽
 * @param imageHeight 原图高
 * @param aspect 封面宽高比（宽 / 高）
 * @returns 最大选框的宽与高
 */
export function maxCropSize(imageWidth: number, imageHeight: number, aspect: number): { width: number; height: number } {
  const width = Math.min(imageWidth, imageHeight * aspect)
  return { width, height: width / aspect }
}

/**
 * 初始选框：原图里能放下的最大选框，居中。
 *
 * @param imageWidth 原图宽
 * @param imageHeight 原图高
 * @param aspect 封面宽高比（宽 / 高）
 * @returns 选框
 */
export function initialCrop(imageWidth: number, imageHeight: number, aspect: number): CropRect {
  const { width, height } = maxCropSize(imageWidth, imageHeight, aspect)
  return { x: (imageWidth - width) / 2, y: (imageHeight - height) / 2, width, height }
}

/**
 * 把选框挪回原图范围内（尺寸不变）。
 *
 * @param rect 选框
 * @param imageWidth 原图宽
 * @param imageHeight 原图高
 * @returns 挪好的选框
 */
function clampPosition(rect: CropRect, imageWidth: number, imageHeight: number): CropRect {
  return {
    ...rect,
    x: Math.min(Math.max(rect.x, 0), Math.max(0, imageWidth - rect.width)),
    y: Math.min(Math.max(rect.y, 0), Math.max(0, imageHeight - rect.height)),
  }
}

/**
 * 平移选框，不出原图范围。
 *
 * @param start 开始拖动时的选框
 * @param dx 横向位移（原图像素）
 * @param dy 纵向位移（原图像素）
 * @param imageWidth 原图宽
 * @param imageHeight 原图高
 * @returns 新的选框
 */
export function moveCrop(start: CropRect, dx: number, dy: number, imageWidth: number, imageHeight: number): CropRect {
  return clampPosition({ ...start, x: start.x + dx, y: start.y + dy }, imageWidth, imageHeight)
}

/**
 * 拖一个角缩放选框：对角固定不动，保持封面比例，不出原图范围。
 *
 * 横竖两个方向的位移取换算成宽度后变化更大的那个，斜着拖也跟手。
 *
 * @param start 开始拖动时的选框
 * @param corner 拖的是哪个角
 * @param dx 横向位移（原图像素）
 * @param dy 纵向位移（原图像素）
 * @param imageWidth 原图宽
 * @param imageHeight 原图高
 * @param aspect 封面宽高比（宽 / 高）
 * @returns 新的选框
 */
export function resizeCrop(
  start: CropRect,
  corner: CropCorner,
  dx: number,
  dy: number,
  imageWidth: number,
  imageHeight: number,
  aspect: number,
): CropRect {
  const sx = corner === 'ne' || corner === 'se' ? 1 : -1
  const sy = corner === 'sw' || corner === 'se' ? 1 : -1
  // 固定不动的对角
  const anchorX = sx > 0 ? start.x : start.x + start.width
  const anchorY = sy > 0 ? start.y : start.y + start.height
  const fromX = start.width + sx * dx
  const fromY = (start.height + sy * dy) * aspect
  let width = Math.abs(fromX - start.width) >= Math.abs(fromY - start.width) ? fromX : fromY
  // 对角固定时还能伸展的空间
  const roomX = sx > 0 ? imageWidth - anchorX : anchorX
  const roomY = sy > 0 ? imageHeight - anchorY : anchorY
  const maxWidth = Math.max(0, Math.min(roomX, roomY * aspect))
  width = Math.min(Math.max(width, Math.min(CROP_MIN_WIDTH, maxWidth)), maxWidth)
  const height = width / aspect
  return {
    x: sx > 0 ? anchorX : anchorX - width,
    y: sy > 0 ? anchorY : anchorY - height,
    width,
    height,
  }
}

/**
 * 以选框中心缩放选框（滚轮、键盘 +/-），保持封面比例，不出原图范围。
 *
 * @param start 当前选框
 * @param factor 宽度乘以的倍数；小于 1 是框得更小（放大画面）
 * @param imageWidth 原图宽
 * @param imageHeight 原图高
 * @param aspect 封面宽高比（宽 / 高）
 * @returns 新的选框
 */
export function zoomCrop(
  start: CropRect,
  factor: number,
  imageWidth: number,
  imageHeight: number,
  aspect: number,
): CropRect {
  const limit = maxCropSize(imageWidth, imageHeight, aspect).width
  const width = Math.min(Math.max(start.width * factor, Math.min(CROP_MIN_WIDTH, limit)), limit)
  const height = width / aspect
  const centerX = start.x + start.width / 2
  const centerY = start.y + start.height / 2
  return clampPosition({ x: centerX - width / 2, y: centerY - height / 2, width, height }, imageWidth, imageHeight)
}

/**
 * 导出图的尺寸：长边不超过上限，按比例缩小，不放大。
 *
 * @param rect 选框
 * @param maxEdge 长边上限
 * @returns 导出图的宽与高（整数，至少 1）
 */
export function cropOutputSize(rect: CropRect, maxEdge = CROP_MAX_EDGE): { width: number; height: number } {
  const scale = Math.min(1, maxEdge / Math.max(rect.width, rect.height))
  return {
    width: Math.max(1, Math.round(rect.width * scale)),
    height: Math.max(1, Math.round(rect.height * scale)),
  }
}

/**
 * 导出图的格式：可能带透明的 PNG、WebP、GIF 导出 PNG，其余导出 JPEG（体积小）。
 *
 * @param sourceType 原图的 MIME 类型
 * @returns 导出用的 MIME 类型
 */
export function cropOutputType(sourceType: string): 'image/png' | 'image/jpeg' {
  return /^image\/(png|webp|gif)$/i.test(sourceType) ? 'image/png' : 'image/jpeg'
}

/**
 * 封面比例的写法，例如 3:4。
 *
 * @param ratio 宽与高
 * @returns 比例文字
 */
export function ratioText(ratio: readonly [number, number]): string {
  return `${ratio[0]}:${ratio[1]}`
}

/**
 * 按选框把图片裁出来，导出成图片。
 *
 * 传入的应是页面里已经载入的 <img>（本地 blob 地址），画到画布上不会被跨域污染，
 * 方向也与用户看到的一致（浏览器已按 EXIF 摆正）。
 *
 * @param image 已载入的原图
 * @param rect 选框（原图像素坐标）
 * @param type 导出格式
 * @returns 裁好的图片；浏览器画不出来时为 null
 */
export function cropImage(image: CanvasImageSource, rect: CropRect, type: 'image/png' | 'image/jpeg'): Promise<Blob | null> {
  const { width, height } = cropOutputSize(rect)
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height
  const context = canvas.getContext('2d')
  if (!context) return Promise.resolve(null)
  if (type === 'image/jpeg') {
    // JPEG 没有透明通道：透明处铺白，不变成黑色
    context.fillStyle = '#ffffff'
    context.fillRect(0, 0, width, height)
  }
  context.imageSmoothingEnabled = true
  context.imageSmoothingQuality = 'high'
  context.drawImage(image, rect.x, rect.y, rect.width, rect.height, 0, 0, width, height)
  return new Promise(resolve => canvas.toBlob(blob => resolve(blob), type, 0.92))
}
