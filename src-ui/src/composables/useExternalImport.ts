// 把从系统文件管理器拖入或粘贴的文件与目录放进工作区。
// 复制：先按原结构建目录，再逐个上传文件内容（拖入）或让后端按路径复制（粘贴）。
// 移动（剪切粘贴）：逐个顶层项目交给后端移动，已入库的保留 id 与标签。

import { reactive, ref } from 'vue'
import { fileApi } from '../api/files'
import { useAppStore } from '../stores/app'
import { writeErrorMessage } from '../api/client'
import { droppedFileName, droppedFileSize, isDiskFile, type DroppedFile, type DroppedItems } from '../utils/externalDrop'
import type { ImportPlanItem } from '../types'

/** 同时上传的文件数：小文件多时省往返，大文件时不至于互相抢磁盘 */
const CONCURRENCY = 3
/** 连续这么多个文件都没有得到响应，判定本机服务不可用，不再继续 */
const MAX_SILENT_FAILURES = 3
/** 遇到这些状态码不再继续：工作区或目标目录没了（404）、磁盘已满（507） */
const FATAL_STATUS = new Set([404, 507])
/** 后端发现客户端已断开（取消）时的状态码：复制已停止并丢弃，按取消处理，不算失败 */
const CLIENT_CLOSED_STATUS = 499

export interface ImportFailure {
  /** 文件在拖入内容里的相对路径（移动时是顶层项目名） */
  name: string
  reason: string
}

export interface ImportOutcome {
  /** 复制成功的文件数 */
  copied: number
  failures: ImportFailure[]
  /** 用户中途取消 */
  cancelled: boolean
  /** 因故中断时的原因（建目录失败、磁盘已满、服务不可用等）；正常跑完为空 */
  stopped: string
}

/** 剪切粘贴的移动结果 */
export interface MoveOutcome {
  /** 移动成功的顶层项目数（不含跳过的） */
  moved: number
  /** 已在目标目录、没有移动的顶层项目数 */
  skipped: number
  failures: ImportFailure[]
  /** 用户中途取消 */
  cancelled: boolean
  /** 因故中断时的原因；正常跑完为空 */
  stopped: string
}

interface RequestFailure {
  response?: { status?: number }
}

/** 文件在拖入内容里的相对路径，用于失败列表 */
function relativeName(item: DroppedFile): string {
  const name = droppedFileName(item)
  return item.dir ? `${item.dir}/${name}` : name
}

/**
 * 拖入、粘贴的执行与进度。
 *
 * @returns running 是否正在进行；mode 正在复制还是移动；progress 进度（复制按文件数与字节数，移动按顶层项目数）；
 *   run 开始复制；runMove 开始移动；cancel 取消
 */
export function useExternalImport() {
  const appStore = useAppStore()
  const running = ref(false)
  const mode = ref<'copy' | 'move'>('copy')
  const progress = reactive({ total: 0, done: 0, bytesTotal: 0, bytesDone: 0 })
  let controller: AbortController | null = null

  /** 开始一次任务：重置进度，返回本次的取消控制器 */
  function begin(kind: 'copy' | 'move', total: number, bytesTotal: number): AbortController {
    const abort = new AbortController()
    controller = abort
    running.value = true
    mode.value = kind
    progress.total = total
    progress.done = 0
    progress.bytesTotal = bytesTotal
    progress.bytesDone = 0
    return abort
  }

  /**
   * 复制一次拖入或粘贴的内容。
   *
   * @param items 拖入（File 对象）或粘贴（磁盘路径）的文件与目录
   * @param rootPath 目标所在的工作区根目录
   * @param targetDir 目标目录
   * @returns 复制结果；已经复制成功的文件不会因为取消或中断而撤销
   */
  async function run(items: DroppedItems, rootPath: string, targetDir: string): Promise<ImportOutcome> {
    const outcome: ImportOutcome = { copied: 0, failures: [], cancelled: false, stopped: '' }
    const abort = begin('copy', items.files.length, items.files.reduce((sum, item) => sum + droppedFileSize(item), 0))

    try {
      // 顶层目录在目标目录里重名时后端会改名，文件要写进改名后的目录
      let roots: Record<string, string> = {}
      if (items.folders.length) {
        try {
          roots = (await fileApi.createUploadFolders(rootPath, targetDir, items.folders)).roots
        } catch (error) {
          outcome.stopped = writeErrorMessage(error, '创建目录失败')
          return outcome
        }
      }

      const base = targetDir.replace(/[\\/]+$/, '')
      const resolveDir = (dir: string) => {
        if (!dir) return base
        const [top, ...rest] = dir.split('/')
        return [base, roots[top] ?? top, ...rest].join('/')
      }

      let next = 0
      let silentFailures = 0
      const worker = async () => {
        while (!abort.signal.aborted) {
          const item = items.files[next++]
          if (!item) return
          const size = droppedFileSize(item)
          let loaded = 0
          try {
            if (isDiskFile(item)) {
              // 后端按路径复制，没有字节级进度：完成一个算一个
              await fileApi.copyFromDisk(rootPath, resolveDir(item.dir), item.source, { signal: abort.signal })
            } else {
              await fileApi.uploadFile(rootPath, resolveDir(item.dir), item.file, {
                signal: abort.signal,
                onProgress: (sent) => {
                  progress.bytesDone += sent - loaded
                  loaded = sent
                },
              })
            }
            outcome.copied += 1
            silentFailures = 0
            progress.bytesDone += size - loaded
          } catch (error) {
            // 这个文件没写成，已计入的字节退回去
            progress.bytesDone -= loaded
            // 取消：请求被断开（ERR_CANCELED），或后端已察觉断开而回 499；两种都不计入失败
            if (abort.signal.aborted) return
            const status = (error as RequestFailure | null)?.response?.status
            if (status === CLIENT_CLOSED_STATUS) {
              abort.abort()
              return
            }
            const reason = writeErrorMessage(error, '复制失败')
            outcome.failures.push({ name: relativeName(item), reason })
            silentFailures = status ? 0 : silentFailures + 1
            if ((status && FATAL_STATUS.has(status)) || silentFailures >= MAX_SILENT_FAILURES) {
              outcome.stopped = status ? reason : '本机服务没有响应'
              abort.abort()
              return
            }
          } finally {
            progress.done += 1
          }
        }
      }
      await Promise.all(Array.from({ length: Math.min(CONCURRENCY, items.files.length) }, worker))
      outcome.cancelled = abort.signal.aborted && !outcome.stopped
      return outcome
    } finally {
      running.value = false
      controller = null
    }
  }

  /**
   * 把剪切的顶层项目逐个移进目标目录（顺序执行，取消在两项之间生效）。
   *
   * @param entries 剪切的顶层文件与目录
   * @param rootPath 目标所在的工作区根目录
   * @param targetDir 目标目录
   * @returns 移动结果；已经移动的项目不会因为取消或中断而撤回
   */
  async function runMove(entries: ImportPlanItem[], rootPath: string, targetDir: string): Promise<MoveOutcome> {
    const outcome: MoveOutcome = { moved: 0, skipped: 0, failures: [], cancelled: false, stopped: '' }
    const abort = begin('move', entries.length, 0)
    let silentFailures = 0
    try {
      for (const entry of entries) {
        if (abort.signal.aborted) break
        try {
          const result = await fileApi.moveFromDisk(rootPath, targetDir, entry.source, appStore.workspaces)
          if (result.skipped) outcome.skipped += 1
          else outcome.moved += 1
          silentFailures = 0
        } catch (error) {
          const reason = writeErrorMessage(error, '移动失败')
          outcome.failures.push({ name: entry.name, reason })
          const status = (error as RequestFailure | null)?.response?.status
          silentFailures = status ? 0 : silentFailures + 1
          if ((status && FATAL_STATUS.has(status)) || silentFailures >= MAX_SILENT_FAILURES) {
            outcome.stopped = status ? reason : '本机服务没有响应'
            break
          }
        } finally {
          progress.done += 1
        }
      }
      outcome.cancelled = abort.signal.aborted && !outcome.stopped
      return outcome
    } finally {
      running.value = false
      controller = null
    }
  }

  /**
   * 取消正在进行的复制或移动。
   *
   * 复制时断开进行中的请求：拖入的上传与粘贴的按路径复制都由后端在连接断开后停下，
   * 传到一半（复制到一半）的文件连同临时文件丢弃，不改名、不入库；已经完成的保留。
   * 移动时当前这一项做完后停下。
   */
  function cancel() {
    controller?.abort()
  }

  return { running, mode, progress, run, runMove, cancel }
}
