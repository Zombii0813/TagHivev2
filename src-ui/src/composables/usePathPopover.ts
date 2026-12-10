import { onScopeDispose, ref } from 'vue'

/** 鼠标移出按钮与气泡后等这么久再收起，留出从按钮移进气泡选中文字的时间 */
export const PATH_HIDE_DELAY_MS = 150

/**
 * 详情栏路径一行的「展开路径」气泡（UI-09-04；目录详情 UI-09-07 同一套）。
 *
 * 点「展开路径」出现；鼠标移出按钮和气泡后稍等片刻收起。受控模式（:visible）下
 * el-popover 不会自己响应点外部，收起只走这几条路径：再点一次、鼠标移开、Esc、
 * 焦点移到别处，以及调用方在切换显示对象、滚动详情栏时主动调用 hidePathPopover。
 *
 * @returns pathPopoverVisible 气泡是否显示；pathPopoverBodyRef 气泡内容元素（绑到模板 ref）；
 *   togglePathPopover / cancelPathHide / schedulePathHide / hidePathPopover / handlePathFocusOut 交给模板事件
 */
export function usePathPopover() {
  const pathPopoverVisible = ref(false)
  const pathPopoverBodyRef = ref<HTMLElement | null>(null)
  let pathHideTimer: ReturnType<typeof setTimeout> | undefined

  /** 点「展开路径」：开着就收起，收着就展开 */
  function togglePathPopover() {
    clearTimeout(pathHideTimer)
    pathPopoverVisible.value = !pathPopoverVisible.value
  }

  /** 鼠标回到按钮或气泡上：取消正在等待的收起 */
  function cancelPathHide() {
    clearTimeout(pathHideTimer)
  }

  /** 鼠标离开按钮或气泡：稍等片刻再收起（从按钮移到气泡的途中不收） */
  function schedulePathHide() {
    clearTimeout(pathHideTimer)
    if (!pathPopoverVisible.value) return
    pathHideTimer = setTimeout(hidePathPopover, PATH_HIDE_DELAY_MS)
  }

  /** 立即收起气泡 */
  function hidePathPopover() {
    clearTimeout(pathHideTimer)
    pathPopoverVisible.value = false
  }

  /**
   * 按钮失焦：焦点移到气泡以外的元素（如 Tab 到下一个控件）时收起。
   * 点进气泡选中文字时焦点落在气泡上；点在不可聚焦的地方时 relatedTarget 为空，交给鼠标移开那条路径。
   */
  function handlePathFocusOut(event: FocusEvent) {
    const next = event.relatedTarget as Node | null
    if (next && !pathPopoverBodyRef.value?.contains(next)) hidePathPopover()
  }

  onScopeDispose(() => clearTimeout(pathHideTimer))

  return {
    pathPopoverVisible,
    pathPopoverBodyRef,
    togglePathPopover,
    cancelPathHide,
    schedulePathHide,
    hidePathPopover,
    handlePathFocusOut,
  }
}
