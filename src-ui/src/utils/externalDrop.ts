// 从系统文件管理器拖入或粘贴文件、目录：识别这类拖拽、读出拖入或粘贴的内容。
//
// 主窗口关掉了 Tauri 原生拖放（否则页面里的标签、文件拖放在 WebView2 上用不了），
// 页面拿不到拖入项目的磁盘路径，只能通过 File 对象读内容，所以拖入一律是复制。
// 粘贴（Ctrl+V）时 Rust 端能读出剪贴板里的磁盘路径，由后端按路径复制或移动。

import { hasExternalFiles, hasTagDrag, isTagDragInProgress } from './drag'
import { getItemDrag, hasItemDrag } from './dragItems'
import type { ImportPlan, ImportPlanItem } from '../types'

/** 拖入的一个文件（页面只拿得到内容），以及它在拖入内容里的位置 */
export interface DroppedLocalFile {
  file: File
  /** 所在目录相对拖入位置的路径，用 / 分隔；直接拖入的文件为空串 */
  dir: string
}

/** 粘贴的一个磁盘文件（知道路径，由后端直接复制） */
export interface DroppedDiskFile {
  /** 磁盘上的绝对路径 */
  source: string
  name: string
  size: number
  modified_ms: number
  /** 所在目录相对粘贴位置的路径，用 / 分隔；顶层文件为空串 */
  dir: string
}

/** 拖入或粘贴的一个文件 */
export type DroppedFile = DroppedLocalFile | DroppedDiskFile

/** 一次拖入或粘贴的全部内容 */
export interface DroppedItems {
  files: DroppedFile[]
  /** 全部目录的相对路径（含空目录、各级子目录），用 / 分隔 */
  folders: string[]
  /** 读不出来而跳过的项目数（没有权限、读取中被删除等） */
  unreadable: number
  /** 粘贴的顶层项目；剪切粘贴按它们逐个移动，拖入时为空 */
  entries?: ImportPlanItem[]
  /**
   * 顶层来源本身读不了（没有权限、是链接、被拒绝）而跳过的个数，已计入 unreadable。
   * 剪切粘贴按顶层项目移动，目录内部读不了的不影响移动，只有这些项目没有被移动。拖入时为空
   */
  topUnreadable?: number
  /**
   * 读剪贴板时的剪贴板序列号（Windows GetClipboardSequenceNumber）。
   * 剪切粘贴完成后带着它清空剪贴板：期间剪贴板被换过内容（序列号变了）就不清空。拖入时为空
   */
  clipboardSequence?: number
}

/**
 * 导入来源：拖入、粘贴复制的、粘贴剪切的。
 * 决定选目录弹窗的文案，以及剪切时按顶层项目移动而不是复制。
 */
export type ImportSource = 'drop' | 'paste' | 'cut'

/** 是不是粘贴来的磁盘文件（有路径，没有 File 对象） */
export function isDiskFile(item: DroppedFile): item is DroppedDiskFile {
  return 'source' in item
}

/** 文件名 */
export function droppedFileName(item: DroppedFile): string {
  return isDiskFile(item) ? item.name : item.file.name
}

/** 文件大小（字节） */
export function droppedFileSize(item: DroppedFile): number {
  return isDiskFile(item) ? item.size : item.file.size
}

/**
 * 把后端展开的粘贴内容换成与拖入同口径的结构，复制时共用同一套流程。
 *
 * @param plan /api/files/import/plan 的响应
 * @returns 文件、目录、跳过数（含顶层跳过数）与顶层项目
 */
export function planToDroppedItems(plan: ImportPlan): DroppedItems {
  return {
    files: plan.files.map(file => ({
      source: file.source, name: file.name, size: file.size, modified_ms: file.modified_ms, dir: file.dir,
    })),
    folders: [...plan.folders],
    unreadable: plan.unreadable,
    topUnreadable: plan.top_unreadable ?? 0,
    entries: [...plan.items],
  }
}

/**
 * 粘贴事件里的文件（浏览器开发模式的兜底：拿不到目录，只有文件）。
 *
 * @param clipboardData paste 事件的 clipboardData
 * @returns 有文件时的粘贴内容，没有时为空
 */
export function pastedFileItems(clipboardData: DataTransfer | null): DroppedItems | null {
  const files = Array.from(clipboardData?.files ?? [])
  if (!files.length) return null
  return { files: files.map(file => ({ file, dir: '' })), folders: [], unreadable: 0 }
}

/**
 * 是不是从应用外面拖进来的文件。
 *
 * 应用内的标签拖拽、文件与文件夹拖拽不算，哪怕浏览器给它们的拖拽数据里带了 Files。
 */
export function isExternalFileDrag(event: DragEvent): boolean {
  return hasExternalFiles(event)
    && !isTagDragInProgress() && !hasTagDrag(event)
    && !getItemDrag() && !hasItemDrag(event)
}

function readFile(entry: FileSystemFileEntry): Promise<File> {
  return new Promise((resolve, reject) => entry.file(resolve, reject))
}

function readBatch(reader: FileSystemDirectoryReader): Promise<FileSystemEntry[]> {
  return new Promise((resolve, reject) => reader.readEntries(resolve, reject))
}

async function walkEntry(entry: FileSystemEntry, dir: string, result: DroppedItems): Promise<void> {
  try {
    if (entry.isFile) {
      // 原工作区自己的标签数据，不是用户的文件
      if (entry.name.toLowerCase().endsWith('.thepack')) return
      result.files.push({ file: await readFile(entry as FileSystemFileEntry), dir })
      return
    }
    const path = dir ? `${dir}/${entry.name}` : entry.name
    result.folders.push(path)
    const reader = (entry as FileSystemDirectoryEntry).createReader()
    for (;;) {
      // readEntries 一次最多给 100 项，要一直读到返回空数组
      const batch = await readBatch(reader)
      if (!batch.length) break
      for (const child of batch) await walkEntry(child, path, result)
    }
  } catch {
    result.unreadable += 1
  }
}

/**
 * 读出一次拖入的全部文件与目录结构（目录递归展开）。
 *
 * 必须在 drop 事件处理函数里同步调用：取条目的那一步在事件结束后就读不到了，
 * 所以本函数先同步取完全部顶层条目，再异步遍历目录。
 *
 * @param dataTransfer drop 事件的 dataTransfer
 * @returns 拖入的文件、目录与跳过的项目数
 */
export function collectDroppedItems(dataTransfer: DataTransfer | null): Promise<DroppedItems> {
  const entries: FileSystemEntry[] = []
  const looseFiles: File[] = []
  const items = dataTransfer?.items
  if (items?.length) {
    for (const item of Array.from(items)) {
      if (item.kind !== 'file') continue
      const entry = typeof item.webkitGetAsEntry === 'function' ? item.webkitGetAsEntry() : null
      if (entry) {
        entries.push(entry)
      } else {
        const file = item.getAsFile()
        if (file) looseFiles.push(file)
      }
    }
  } else if (dataTransfer?.files) {
    looseFiles.push(...Array.from(dataTransfer.files))
  }

  const result: DroppedItems = {
    files: looseFiles.map(file => ({ file, dir: '' })),
    folders: [],
    unreadable: 0,
  }
  return (async () => {
    for (const entry of entries) await walkEntry(entry, '', result)
    return result
  })()
}

/**
 * 安装窗口级兜底：外部文件拖到没有落点的区域（侧栏、工具栏、详情栏等）时拒收。
 *
 * 不拦的话，WebView 会按浏览器默认行为直接打开拖入的文件，整个界面被替换掉。
 * 挂在冒泡阶段：文件浏览区等落点先处理，已经处理过的（defaultPrevented）这里不动。
 * 应在应用启动时调用一次。
 */
export function installExternalDropGuard() {
  window.addEventListener('dragover', event => {
    if (event.defaultPrevented || !isExternalFileDrag(event)) return
    event.preventDefault()
    if (event.dataTransfer) event.dataTransfer.dropEffect = 'none'
  })
  window.addEventListener('drop', event => {
    if (isExternalFileDrag(event)) event.preventDefault()
  })
}
