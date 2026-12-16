import { onUnmounted, shallowRef } from 'vue'
import type { Tag } from '../types'
import { EASE_OUT, prefersReducedMotion } from './motion'

export type TagDragMeta = Pick<Tag, 'id' | 'name' | 'color' | 'icon'>

// 同一窗口只有一个标签拖动。浏览区读取这两个值，文件与目录仍走原生拖放。
export const dragTagMeta = shallowRef<TagDragMeta | null>(null)
export const activeDropFileId = shallowRef<number | null>(null)

// 只有拖影组件订阅坐标，移动鼠标不触发文件网格重绘。
export const tagPointer = shallowRef({ x: 0, y: 0, dropped: false })

export function isTagDragInProgress(): boolean {
  return dragTagMeta.value !== null
}

// 指针捕获期间 event.target 始终是标签行。松手时按实际坐标重新命中，避免误用上次高亮。
function fileAt(target: Element | null) {
  return target?.closest<HTMLElement>('.browser-view [data-file-id]')
}

/** 松手时将目标的高亮扩散后淡出。避免缩放卡片，以免干扰网格重排动画。 */
function releaseHighlight(cell: HTMLElement, tag: TagDragMeta) {
  if (!cell.animate || prefersReducedMotion()) return
  const color = tag.color || 'var(--color-accent)'
  const ring = (width: number, strength: number) =>
    `inset 0 0 0 2px color-mix(in srgb, ${color} ${strength}%, transparent), ` +
    `0 0 0 ${width}px color-mix(in srgb, ${color} ${strength / 5}%, transparent)`
  cell.animate([
    { boxShadow: ring(4, 100), borderRadius: '14px' },
    { boxShadow: ring(8, 0), borderRadius: '14px' },
  ], { duration: 320, easing: EASE_OUT })
}

/** WebView2 原生拖放的复制、移动光标都带系统角标。标签改用指针捕获，保留普通点击和拖影。 */
export function useTagDrag(onDrop: (fileId: number, tagId: number) => void) {
  let cancel: (() => void) | undefined
  let draggedId: number | null = null
  onUnmounted(() => cancel?.())

  function start(down: PointerEvent, tag: TagDragMeta) {
    if (down.button !== 0 || !down.isPrimary) return
    cancel?.()
    draggedId = null
    const source = down.currentTarget as HTMLElement
    const { pointerId } = down
    source.setPointerCapture(pointerId)
    const controller = new AbortController()
    const { signal } = controller
    let frame = 0

    // 指针捕获不会触发浏览器的边缘滚动。仅在文件滚动区的上下边缘继续滚动、重算落点。
    function updateTarget(x: number, y: number) {
      const target = document.elementFromPoint(x, y)
      const cell = fileAt(target)
      activeDropFileId.value = cell ? Number(cell.dataset.fileId) : null
      const scroller = target?.closest<HTMLElement>('.browser-view .explorer-scroll, .browser-view .scroller')
      if (!scroller || scroller.scrollHeight <= scroller.clientHeight) return
      const { top, bottom } = scroller.getBoundingClientRect()
      const delta = Math.min(0, y - top - 32) + Math.max(0, y - bottom + 32)
      if (!delta) return
      frame = requestAnimationFrame(() => {
        const before = scroller.scrollTop
        scroller.scrollTop += Math.sign(delta) * Math.ceil(Math.abs(delta) / 3)
        if (scroller.scrollTop !== before) updateTarget(x, y)
      })
    }

    function finish() {
      controller.abort()
      cancelAnimationFrame(frame)
      cancel = undefined
      if (source.hasPointerCapture(pointerId)) source.releasePointerCapture(pointerId)
      document.body.classList.remove('tag-dragging')
      activeDropFileId.value = null
      dragTagMeta.value = null
    }

    function move(event: PointerEvent) {
      if (event.pointerId !== pointerId) return
      const { clientX: x, clientY: y } = event
      if (draggedId === null) {
        if (Math.hypot(x - down.clientX, y - down.clientY) < 5) return
        draggedId = tag.id
        dragTagMeta.value = tag
        document.body.classList.add('tag-dragging')
      }
      tagPointer.value = { x, y, dropped: false }
      cancelAnimationFrame(frame)
      updateTarget(x, y)
    }

    cancel = finish
    source.addEventListener('pointermove', move, { signal })
    source.addEventListener('pointerup', event => {
      if (event.pointerId !== pointerId) return
      const { clientX: x, clientY: y } = event
      const cell = draggedId !== null ? fileAt(document.elementFromPoint(x, y)) : null
      tagPointer.value = { x, y, dropped: !!cell }
      finish()
      if (cell) {
        onDrop(Number(cell.dataset.fileId), tag.id)
        releaseHighlight(cell, tag)
      }
    }, { signal })
    for (const type of ['pointercancel', 'lostpointercapture'] as const) {
      source.addEventListener(type, event => {
        if (event.pointerId === pointerId) finish()
      }, { signal })
    }
    window.addEventListener('blur', finish, { signal })
    window.addEventListener('keydown', event => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      event.stopImmediatePropagation()
      finish()
    }, { signal, capture: true })
  }

  // pointerup 后浏览器会补发 click，拖过的那次不能触发标签筛选。
  return { start, didDrag: (id: number) => draggedId === id }
}

// 兼容旧窗口发出的原生标签拖放，避免误作外部文件导入。
export const TAG_DRAG_MIME = 'application/x-taghive-tag'

export function hasTagDrag(event: DragEvent): boolean {
  const types = event.dataTransfer?.types
  return !!types && Array.from(types).includes(TAG_DRAG_MIME)
}

export function hasExternalFiles(event: DragEvent): boolean {
  const types = event.dataTransfer?.types
  return !!types && Array.from(types).includes('Files')
}
