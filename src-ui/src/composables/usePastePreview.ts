// 粘贴图片「先预览、再确认」的状态：DLG-19 封面选择弹窗与媒体截图行共用。
// 粘贴得到的图片先生成本地 blob: 预览地址，确认后才交给调用方上传；
// 预览地址在替换、取消、确认成功、清理（关窗）与组件卸载时统一释放，避免泄漏。
import { getCurrentScope, onScopeDispose, ref, shallowRef } from 'vue'
import { makePreviewUrl, previewMetaText, revokePreviewUrl } from '../utils/coverUpload'

/** 一张待确认的图片 */
export interface PastePreviewItem {
  /** 粘贴得到的图片本身，确认时原样上传 */
  blob: Blob
  /** 本地预览地址；生成不了（环境不支持）时为空串 */
  url: string
}

/**
 * 粘贴预览确认的状态与操作。
 *
 * 在组件 setup 里调用时，组件卸载会自动释放预览地址；不在 effect scope 里调用时需要调用方自己 clear。
 *
 * @returns 待确认的图片、预览说明与操作函数
 */
export function usePastePreview() {
  /** 待确认的图片；为空表示没有在预览 */
  const pending = shallowRef<PastePreviewItem | null>(null)
  /** 预览图下方的说明（尺寸与大小） */
  const previewMeta = ref('')
  /** 预览图解码失败：仍可确认，交给后端判定 */
  const previewBroken = ref(false)
  /** 正在执行确认（上传）：期间不接受取消与重复确认 */
  const confirming = ref(false)

  /** 释放当前预览并清空状态；关窗、卸载时无条件调用 */
  function clear(): void {
    const current = pending.value
    pending.value = null
    previewMeta.value = ''
    previewBroken.value = false
    if (current) revokePreviewUrl(current.url)
  }

  /**
   * 把一张图片放进预览；已有预览时直接替换（旧地址随即释放）。确认（上传）进行中不替换。
   *
   * @param blob 粘贴得到的图片
   */
  function stage(blob: Blob): void {
    if (confirming.value) return
    clear()
    const url = makePreviewUrl(blob)
    pending.value = { blob, url }
    previewBroken.value = !url
    previewMeta.value = previewMetaText(blob.size)
  }

  /** 取消预览，回到选图；确认进行中不响应 */
  function cancel(): void {
    if (confirming.value) return
    clear()
  }

  /**
   * 预览图载入完成：补上解码后的尺寸。
   *
   * @param event 预览 <img> 的 load 事件
   */
  function onPreviewLoad(event: Event): void {
    const img = event.target as HTMLImageElement | null
    const current = pending.value
    if (!img || !current) return
    previewBroken.value = false
    previewMeta.value = previewMetaText(current.blob.size, img.naturalWidth, img.naturalHeight)
  }

  /** 预览图解码失败 */
  function onPreviewError(): void {
    if (pending.value) previewBroken.value = true
  }

  /**
   * 确认当前预览：交给调用方处理（通常是上传），成功后释放预览。
   *
   * 失败时保留预览，方便重试；处理期间预览被清掉（例如关窗）或换了一张时不再动新的状态。
   *
   * @param action 处理待确认图片的函数，成功返回真
   * @returns 是否处理成功；没有预览或正在确认时为假
   */
  async function confirm(action: (blob: Blob) => Promise<boolean>): Promise<boolean> {
    const current = pending.value
    if (!current || confirming.value) return false
    confirming.value = true
    try {
      const ok = await action(current.blob)
      if (ok && pending.value === current) clear()
      return ok
    } finally {
      confirming.value = false
    }
  }

  // 组件卸载（或所在 effect scope 停止）时释放预览地址
  if (getCurrentScope()) onScopeDispose(clear)

  return { pending, previewMeta, previewBroken, confirming, stage, cancel, clear, confirm, onPreviewLoad, onPreviewError }
}
