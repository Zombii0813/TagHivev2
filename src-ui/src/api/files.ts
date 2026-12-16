import { apiClient, DELETE_TIMEOUT_MS } from './client'
import { mediaUrl } from './baseUrl'
import type { FileDetail, SearchQuery, SearchResult, FileTagsUpdate, ResolveFilesResult, FileSummary, FileBatchResult, MediaInfo, MediaMetaUpdate, MediaStill, ImportPlan, ImportMoveResult } from '../types'

/** 删除单个文件的结果（与后端 FileDeleteResultDTO 对应） */
export interface FileDeleteResult {
  success: boolean
  /** 被连带删除、且原已入库的同名封面图文件 ID */
  removed_cover_ids?: number[]
  /** 被连带删除的同名封面图路径（POSIX，含未入库的） */
  removed_covers?: string[]
  /** 移入回收站失败、仍留在原处的同名封面图路径 */
  cover_failures?: string[]
}

export const fileApi = {
  // 搜索文件
  async search(query: SearchQuery): Promise<SearchResult> {
    return apiClient.post<SearchResult>('/api/files', query, { retryOnNetworkError: true })
  },

  // 获取文件详情
  async getById(id: number): Promise<FileDetail> {
    return apiClient.get<FileDetail>(`/api/files/${id}`)
  },

  // 获取视频/音频的时长、分辨率、比特率（后端惰性探测并缓存）
  async getMediaInfo(id: number, refresh = false): Promise<MediaInfo> {
    const suffix = refresh ? '?refresh=true' : ''
    return apiClient.get<MediaInfo>(`/api/files/${id}/media-info${suffix}`)
  },

  // 按路径解析已扫描文件
  async resolvePaths(paths: string[]): Promise<ResolveFilesResult> {
    return apiClient.post<ResolveFilesResult>('/api/files/resolve', { paths }, { retryOnNetworkError: true })
  },

  // 拖入复制第一步：按拖入的目录结构在 targetDir 下建目录（含空目录）。
  // folders 是相对 targetDir 的路径（/ 分隔）；顶层目录重名时后端改名，roots 给出「原名 → 实际名」
  async createUploadFolders(rootPath: string, targetDir: string, folders: string[]): Promise<{ roots: Record<string, string> }> {
    return apiClient.post<{ roots: Record<string, string> }>('/api/files/upload/folders', {
      root_path: rootPath,
      target_dir: targetDir,
      folders,
    })
  },

  // 拖入复制第二步：把一个文件的内容写进 targetDir（必须已存在且在 rootPath 内）并入库。
  // 请求体是文件原始字节，浏览器边读边传，不会整个读进内存；同名时后端改名，不覆盖。
  // 不设超时：大文件要传多久取决于体积，取消走 signal
  async uploadFile(
    rootPath: string,
    targetDir: string,
    file: File,
    options: { signal?: AbortSignal; onProgress?: (sentBytes: number) => void } = {},
  ): Promise<FileSummary> {
    return apiClient.post<FileSummary>('/api/files/upload', file, {
      params: { root_path: rootPath, target_dir: targetDir, name: file.name, modified_ms: file.lastModified || undefined },
      headers: { 'Content-Type': 'application/octet-stream' },
      timeout: 0,
      signal: options.signal,
      onUploadProgress: event => options.onProgress?.(event.loaded),
    })
  },

  // 粘贴第一步：展开剪贴板里的文件与目录（只读）。目录很大时遍历要一会儿，不设超时。
  // workspaces 是全部工作区根目录：后端据此标出各项所在的工作区（只靠后端监听的目录会有缺项）
  async planImport(sources: string[], workspaces: string[]): Promise<ImportPlan> {
    return apiClient.post<ImportPlan>('/api/files/import/plan', { sources, workspaces }, { timeout: 0, retryOnNetworkError: true })
  },

  // 粘贴复制：把磁盘上的 source 文件复制进 targetDir（必须已存在且在 rootPath 内）并入库。
  // 同名时后端改名，不覆盖；大文件要复制多久取决于体积，不设超时，取消走 signal：
  // 请求断开后后端停止复制、清理临时文件，不改名也不入库（返回 499，前端已不再等这个响应）
  async copyFromDisk(
    rootPath: string,
    targetDir: string,
    source: string,
    options: { signal?: AbortSignal } = {},
  ): Promise<FileSummary> {
    return apiClient.post<FileSummary>('/api/files/import/copy', {
      root_path: rootPath,
      target_dir: targetDir,
      source,
    }, { timeout: 0, signal: options.signal })
  },

  // 剪切粘贴：把一个顶层项目（文件或目录）移进 targetDir；已入库的保留 id 与标签。
  // 不传 signal：移动开始后中途断开也不会撤销，取消只在两项之间生效。
  // workspaces 是全部工作区根目录：含工作区的目录后端拒绝移动
  async moveFromDisk(rootPath: string, targetDir: string, source: string, workspaces: string[]): Promise<ImportMoveResult> {
    return apiClient.post<ImportMoveResult>('/api/files/import/move', {
      root_path: rootPath,
      target_dir: targetDir,
      source,
      workspaces,
    }, { timeout: 0 })
  },

  // 更新文件标签
  // 响应的 tag_ids 是文件现在的全部标签，removed_tag_ids 是不可交叉维度里被替换掉的
  async updateTags(
    id: number,
    update: FileTagsUpdate,
  ): Promise<{ success: boolean; tag_ids?: number[]; removed_tag_ids?: number[] }> {
    return apiClient.put<{ success: boolean; tag_ids?: number[]; removed_tag_ids?: number[] }>(
      `/api/files/${id}/tags`,
      update,
    )
  },

  // 删除文件；withCover 为真且目标是视频时，同目录下同主文件名的封面图一并移入回收站
  async delete(id: number, options: { withCover?: boolean } = {}): Promise<FileDeleteResult> {
    return apiClient.delete<FileDeleteResult>(`/api/files/${id}`, {
      timeout: DELETE_TIMEOUT_MS,
      params: options.withCover ? { with_cover: true } : undefined,
    })
  },

  // 重命名文件
  async rename(id: number, newName: string, options: { withCover?: boolean } = {}): Promise<FileSummary> {
    return apiClient.put<FileSummary>(`/api/files/${id}/rename`, {
      new_name: newName,
      with_cover: options.withCover || undefined,
    })
  },

  // 移动文件（支持跨工作区）
  async move(fileIds: number[], targetDir: string, targetWorkspace?: string): Promise<FileBatchResult> {
    return apiClient.post<FileBatchResult>('/api/files/move', {
      file_ids: fileIds,
      target_dir: targetDir,
      target_workspace: targetWorkspace,
    })
  },

  // 复制文件（支持跨工作区）
  async copy(fileIds: number[], targetDir: string, targetWorkspace?: string): Promise<FileBatchResult> {
    return apiClient.post<FileBatchResult>('/api/files/copy', {
      file_ids: fileIds,
      target_dir: targetDir,
      target_workspace: targetWorkspace,
    })
  },

  // 修改片名、年份、封面：省略的字段不改，显式传 null 表示清空。
  // 返回带媒体信息的文件摘要，用它更新列表里的那一项
  async updateMediaMeta(fileId: number, body: MediaMetaUpdate): Promise<FileSummary> {
    return apiClient.put<FileSummary>(`/api/files/${fileId}/media-meta`, body)
  },

  // ── 媒体截图：图片存进应用数据目录 stills/，按文件登记 ──

  // 列出文件的全部截图（按 position 排序）
  async listStills(fileId: number): Promise<MediaStill[]> {
    return apiClient.get<MediaStill[]>(`/api/files/${fileId}/stills`)
  },

  // 上传一张截图：请求体是原始图片字节。同一张图重复上传时返回已登记的那一条（id 相同）
  async uploadStill(fileId: number, image: Blob): Promise<MediaStill> {
    return apiClient.post<MediaStill>(`/api/files/${fileId}/stills`, image, {
      headers: { 'Content-Type': image.type || 'application/octet-stream' },
      timeout: 60000,
    })
  },

  // 删除一张截图；图片没有别处引用（例如被设为封面）时服务端一并回收
  async deleteStill(fileId: number, stillId: number): Promise<{ success: boolean }> {
    return apiClient.delete<{ success: boolean }>(`/api/files/${fileId}/stills/${stillId}`)
  },

  // 重排截图：ids 必须恰好是该文件的全部截图
  async reorderStills(fileId: number, ids: number[]): Promise<MediaStill[]> {
    return apiClient.put<MediaStill[]>(`/api/files/${fileId}/stills/order`, { ids })
  },

  // 把截图原图复制到本机的 target（绝对路径，由保存对话框选定），返回实际写入的路径
  async saveStillAs(fileId: number, stillId: number, target: string): Promise<{ path: string }> {
    return apiClient.post<{ path: string }>(`/api/files/${fileId}/stills/${stillId}/save-as`, { target })
  },

  // 截图原图地址：以 /preview 结尾，<img> 与大图查看器可以用查询参数携带凭据
  stillImageUrl(fileId: number, stillId: number): string {
    return mediaUrl(`/api/files/${fileId}/stills/${stillId}/preview`)
  },
}
