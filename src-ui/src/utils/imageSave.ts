// 把照片墙里的照片保存到本地：默认文件名的拼法，以及 Tauri 与浏览器 dev 模式两条保存路径。
// Tauri 里用系统保存对话框选路径，再由后端把原图复制过去（不经 JSON 传大文件字节）；
// 浏览器 dev 模式没有系统对话框，取回图片后用 <a download> 交给浏览器下载。
import { save } from '@tauri-apps/plugin-dialog'
import { fileApi } from '../api/files'
import type { MediaStill } from '../types'
import { fileStem } from './libraryDisplay'

/** 是否运行在 Tauri 容器里（与 api/baseUrl.ts 的判定一致） */
export function isTauriEnv(): boolean {
  return typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window
}

/**
 * 取图片路径的扩展名（小写、不带点）。
 *
 * @param path 图片路径，分隔符不限
 * @returns 扩展名；没有时为空串
 */
export function imageExtension(path: string): string {
  const name = path.replace(/\\/g, '/').split('/').pop() ?? ''
  const match = /\.([A-Za-z0-9]+)$/.exec(name)
  return match ? match[1].toLowerCase() : ''
}

/**
 * 照片保存到本地时的默认文件名：「主文件名-照片NN.扩展名」，例如「Inception-照片03.png」。
 *
 * 主文件名里 Windows 不允许出现在文件名里的字符换成下划线。
 *
 * @param fileName 照片所属文件的文件名
 * @param index 照片在照片墙里的序号（从 0 开始）
 * @param stillPath 照片图片的路径，用来取扩展名
 * @returns 默认文件名
 */
export function stillSaveName(fileName: string, index: number, stillPath: string): string {
  const stem = fileStem(fileName).replace(/[\\/:*?"<>|]/g, '_').trim() || '照片'
  const number = String(Math.max(0, index) + 1).padStart(2, '0')
  const ext = imageExtension(stillPath)
  return `${stem}-照片${number}${ext ? `.${ext}` : ''}`
}

/** saveStillToLocal 的结果：saved 为真时 path 是写入的位置（浏览器下载时为默认文件名） */
export interface StillSaveResult {
  saved: boolean
  path: string
}

/**
 * 浏览器 dev 模式的降级保存：取回原图，用 <a download> 交给浏览器下载。
 *
 * @param url 照片原图地址（已带凭据）
 * @param name 下载的默认文件名
 */
async function downloadInBrowser(url: string, name: string): Promise<void> {
  const response = await fetch(url, { cache: 'force-cache' })
  if (!response.ok) throw new Error(`下载失败 (${response.status})`)
  const blob = await response.blob()
  const objectUrl = URL.createObjectURL(blob)
  try {
    const link = document.createElement('a')
    link.href = objectUrl
    link.download = name
    link.rel = 'noopener'
    document.body.appendChild(link)
    link.click()
    link.remove()
  } finally {
    // 等浏览器接手下载后再释放地址
    setTimeout(() => URL.revokeObjectURL(objectUrl), 10_000)
  }
}

/**
 * 把一张照片保存到本地。
 *
 * Tauri 环境：弹出系统保存对话框，用户选定位置后由后端复制原图（POST save-as）；取消时 saved 为假。
 * 浏览器 dev 模式：下载到浏览器的默认下载目录。失败时抛出异常，由调用方提示。
 *
 * @param fileId 照片所属文件的 ID
 * @param still 要保存的照片
 * @param suggestedName 默认文件名（见 stillSaveName）
 * @returns 是否保存，以及保存到哪里
 */
export async function saveStillToLocal(fileId: number, still: MediaStill, suggestedName: string): Promise<StillSaveResult> {
  if (!isTauriEnv()) {
    await downloadInBrowser(fileApi.stillImageUrl(fileId, still.id), suggestedName)
    return { saved: true, path: suggestedName }
  }
  const ext = imageExtension(still.path)
  const target = await save({
    title: '保存照片',
    defaultPath: suggestedName,
    filters: ext ? [{ name: '图片', extensions: [ext] }] : undefined,
  })
  if (!target) return { saved: false, path: '' }
  const { path } = await fileApi.saveStillAs(fileId, still.id, target)
  return { saved: true, path }
}
