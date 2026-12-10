// 上传封面图用到的纯函数：从剪贴板数据里找图片、判断一次粘贴该不该按文字处理、上传前的初步检查、错误转成一句话，
// 以及粘贴后「先预览再确认」用到的本地预览地址。具体是不是支持的图片由后端最终判定（POST /api/library/cover-upload）。

/** 可以用作封面的图片类型（与后端 cover_store.ALLOWED_FORMATS 对应） */
export const COVER_IMAGE_TYPES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif', 'image/bmp']
/** 本地选择图片时 <input type="file"> 的 accept */
export const COVER_ACCEPT = COVER_IMAGE_TYPES.join(',')
/** 单张上传图的大小上限（与后端 MAX_COVER_BYTES 一致） */
export const MAX_COVER_BYTES = 20 * 1024 * 1024
/** 裁剪素材的大小上限：只是用来裁的原图，上传的是裁好的图 */
export const MAX_CROP_SOURCE_BYTES = 200 * 1024 * 1024

/** 剪贴板条目里用得到的那几项（DataTransferItem 的子集，方便测试构造） */
interface ClipboardItemLike {
  kind: string
  type: string
  getAsFile: () => File | null
}

/**
 * 从粘贴事件的剪贴板数据里取出一张图片。
 *
 * 先看 files（从资源管理器复制的图片文件、部分截图工具），再看 items 里的图片条目
 * （截图、浏览器里「复制图片」）。只有文字时返回 null，调用方不拦截这次粘贴。
 *
 * @param data 粘贴事件的 clipboardData
 * @returns 找到的图片；没有时为 null
 */
export function imageFromClipboardData(
  data: { files?: ArrayLike<File> | null; items?: ArrayLike<ClipboardItemLike> | null } | null | undefined,
): File | null {
  if (!data) return null
  const files = Array.from(data.files ?? [])
  const file = files.find(item => item.type.startsWith('image/'))
  if (file) return file
  for (const item of Array.from(data.items ?? [])) {
    if (item.kind === 'file' && item.type.startsWith('image/')) {
      const found = item.getAsFile()
      if (found) return found
    }
  }
  return null
}

/** 不接受文字输入的 <input> 类型：焦点在这些控件上时粘贴不会落进文字里 */
const NON_TEXT_INPUT_TYPES = new Set([
  'button', 'checkbox', 'color', 'file', 'hidden', 'image', 'radio', 'range', 'reset', 'submit',
])

/**
 * 粘贴事件的目标是否是可以输入文字的元素（文本类 input、textarea、contenteditable）。
 *
 * 只看 tagName、type 与 isContentEditable，不依赖 DOM 类型，方便测试构造。
 *
 * @param target 粘贴事件的 target（焦点所在的元素）
 * @returns 可以输入文字时为真
 */
export function isTextEditableTarget(target: unknown): boolean {
  if (!target || typeof target !== 'object') return false
  const el = target as { isContentEditable?: boolean; tagName?: string; type?: string }
  if (el.isContentEditable) return true
  const tag = el.tagName?.toUpperCase()
  if (tag === 'TEXTAREA') return true
  return tag === 'INPUT' && !NON_TEXT_INPUT_TYPES.has((el.type || 'text').toLowerCase())
}

/**
 * 这次粘贴是否应当按文字处理、不当作上传封面拦截。
 *
 * Windows 上的 WebView2 只要剪贴板里有位图，就会在粘贴事件里多给一个图片条目：
 * 从 Excel、OneNote 复制的单元格或文字同时带着文字和一张位图。焦点在输入框里、
 * 剪贴板又有非空文字时，用户想粘的是文字；只有位图（如截图）或焦点不在输入框里时才按图片上传。
 *
 * @param target 粘贴事件的 target
 * @param data 粘贴事件的 clipboardData
 * @returns 应当按文字粘贴（调用方直接返回、不 preventDefault）时为真
 */
export function isTextPaste(
  target: unknown,
  data: { getData?: (format: string) => string } | null | undefined,
): boolean {
  if (!isTextEditableTarget(target)) return false
  return !!data?.getData?.('text/plain')?.trim()
}

/**
 * 上传前的初步检查。
 *
 * @param blob 要上传的图片
 * @returns 不能上传的原因；没问题时为空串
 */
export function checkCoverImage(blob: Pick<Blob, 'type' | 'size'>): string {
  if (blob.type && !blob.type.startsWith('image/')) return '只能用图片做封面'
  if (blob.size <= 0) return '图片是空的'
  if (blob.size > MAX_COVER_BYTES) return '图片太大，不能超过 20 MB'
  return ''
}

/**
 * 裁剪前的检查：只能是图片、不能是空的，大小上限放宽到 200 MB（上传的是裁好的图）。
 *
 * @param blob 要裁剪的原图
 * @returns 不能裁剪的原因；没问题时为空串
 */
export function checkCropSource(blob: Pick<Blob, 'type' | 'size'>): string {
  if (blob.type && !blob.type.startsWith('image/')) return '只能用图片做封面'
  if (blob.size <= 0) return '图片是空的'
  if (blob.size > MAX_CROP_SOURCE_BYTES) return '图片太大，不能超过 200 MB'
  return ''
}

/**
 * 把上传接口的错误转成给用户看的一句话。
 *
 * @param error 接口抛出的错误
 * @returns 服务端给的原因；取不到时给一句通用的
 */
export function uploadErrorText(error: unknown): string {
  const response = (error as { response?: { status?: number; data?: { detail?: unknown } } })?.response
  const detail = response?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  if (response?.status === 413) return '图片太大，不能超过 20 MB'
  return '上传失败，请稍后重试'
}

/**
 * 给待确认的图片生成本地预览地址（blob: URL），不走网络、即时显示。
 *
 * 用完必须交给 revokePreviewUrl 释放。拿到的不是真正的 Blob（测试里的普通对象）
 * 或运行环境不支持时返回空串，调用方按「无法预览」处理。
 *
 * @param blob 粘贴得到的图片
 * @returns 预览地址；生成不了时为空串
 */
export function makePreviewUrl(blob: Blob): string {
  try {
    if (typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') return ''
    return URL.createObjectURL(blob)
  } catch {
    return ''
  }
}

/**
 * 释放 makePreviewUrl 生成的预览地址；空串或释放失败时什么也不做。
 *
 * @param url 预览地址
 */
export function revokePreviewUrl(url: string): void {
  if (!url) return
  try {
    if (typeof URL !== 'undefined' && typeof URL.revokeObjectURL === 'function') URL.revokeObjectURL(url)
  } catch {
    // 已经释放过或环境不支持：不影响后续流程
  }
}

/**
 * 预览图下方的一行说明：尺寸与大小，例如「1920 × 1080 · 245 KB」。
 *
 * @param bytes 图片字节数
 * @param width 解码后的宽；还没解码时不传
 * @param height 解码后的高；还没解码时不传
 * @returns 说明文字
 */
export function previewMetaText(bytes: number, width?: number, height?: number): string {
  const parts: string[] = []
  if (width && height) parts.push(`${width} × ${height}`)
  if (bytes > 0) {
    parts.push(bytes >= 1024 * 1024
      ? `${(bytes / 1024 / 1024).toFixed(1)} MB`
      : `${Math.max(1, Math.round(bytes / 1024))} KB`)
  }
  return parts.join(' · ')
}
