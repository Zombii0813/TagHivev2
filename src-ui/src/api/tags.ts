import { apiClient } from './client'
import { getApiBaseUrl, sessionHeaders } from './baseUrl'
import { useAppStore } from '../stores/app'
import type { Tag, CreateTagRequest, UpdateTagRequest } from '../types'

export const tagApi = {
  // 获取所有标签
  // root: 可选的工作目录路径，如果提供则只返回该目录下有关联文件的标签
  async getAll(root?: string): Promise<Tag[]> {
    const params = new URLSearchParams()
    if (root) params.set("root", root)
    else params.set("roots", JSON.stringify(useAppStore().workspaces))
    const config = { params }
    return apiClient.get<Tag[]>('/api/tags', config)
  },

  // 获取标签详情
  async getById(id: number): Promise<Tag> {
    return apiClient.get<Tag>(`/api/tags/${id}`)
  },

  // 创建标签
  async create(data: CreateTagRequest): Promise<Tag> {
    return apiClient.post<Tag>('/api/tags', data)
  },

  // 更新标签
  async update(id: number, data: UpdateTagRequest): Promise<Tag> {
    return apiClient.put<Tag>(`/api/tags/${id}`, data)
  },

  // 删除标签
  async delete(id: number): Promise<{ success: boolean }> {
    return apiClient.delete<{ success: boolean }>(`/api/tags/${id}`)
  },

  // merged：层级提升时子标签若与新的同级标签重名，会并入对方，
  // 每项为 [被并入的标签 id, 并入到的标签 id]
  async deleteMany(ids: number[], mode: 'promote' | 'descendants') {
    // renamed：提升的子标签与维度同名、合并会违反维度限制时，改名后提升，形如 [[标签 id, 新名字], ...]
    return apiClient.post<{
      success: boolean
      deleted_ids: number[]
      merged?: number[][]
      renamed?: [number, string][]
    }>('/api/tags/delete', { ids, mode })
  },

  // 把 sourceId 名下的文件与子标签并入 targetId，随后删除 sourceId
  async merge(sourceId: number, targetId: number): Promise<{ success: boolean; target_id: number; files: number }> {
    return apiClient.post<{ success: boolean; target_id: number; files: number }>(`/api/tags/${sourceId}/merge`, {
      target_id: targetId,
    })
  },

  // 检查不合浏览维度规则的历史数据：直接挂在维度上的文件关联、取值下面的子标签（只读）
  async facetIssues(): Promise<FacetIssues> {
    return apiClient.get<FacetIssues>('/api/tags/facets/issues')
  },

  // 一次性整理上面这些数据：单事务，不可撤销；重复执行结果为 0
  async tidyFacets(): Promise<FacetTidyResult> {
    return apiClient.post<FacetTidyResult>('/api/tags/facets/tidy')
  },

  // 批量分配标签；不可交叉维度的取值会替换文件在该维度下原有的取值，被替换的在 removed_tag_ids 里
  async batchAssign(fileIds: number[], tagIds: number[]): Promise<BatchAssignResult> {
    return apiClient.post<BatchAssignResult>('/api/tags/batch-assign', {
      file_ids: fileIds,
      tag_ids: tagIds,
    })
  },

  // 统计在这个维度下有两个及以上取值的文件数，供切换为不可交叉前提示
  async getMultiValueFiles(tagId: number): Promise<{ files: number }> {
    return apiClient.get<{ files: number }>(`/api/tags/${tagId}/multi-value-files`)
  },

  // 批量移除单个标签
  async batchUnassign(fileIds: number[], tagId: number): Promise<{ success: boolean; files: number; affected: number }> {
    return apiClient.post<{ success: boolean; files: number; affected: number }>('/api/tags/batch-unassign', {
      file_ids: fileIds,
      tag_id: tagId,
    })
  },

  // 导出指定 workspace 的标签树与文件标记关联（返回 .thpack 二进制）
  async exportPack(workspace: string, tagIds?: number[], includeThumbnails: boolean = false): Promise<Uint8Array> {
    const resp = await fetch(`${getApiBaseUrl()}/api/tags/export`, {
      method: 'POST',
      headers: { ...sessionHeaders(), 'Content-Type': 'application/json' },
      body: JSON.stringify({
        workspace,
        tag_ids: tagIds ?? null,
        include_thumbnails: includeThumbnails,
      }),
    })
    if (!resp.ok) {
      const text = await resp.text()
      throw new Error(`导出失败: ${resp.status} ${text}`)
    }
    const buf = await resp.arrayBuffer()
    return new Uint8Array(buf)
  },

  // 上传 .thpack 内容获取导入预览
  async importPreview(workspace: string, content: Uint8Array): Promise<ImportPreview> {
    const blob = new Blob([content as BlobPart], { type: 'application/octet-stream' })
    const resp = await fetch(
      `${getApiBaseUrl()}/api/tags/import/preview?workspace=${encodeURIComponent(workspace)}`,
      {
        method: 'POST',
        headers: { ...sessionHeaders(), 'Content-Type': 'application/octet-stream' },
        body: blob,
      },
    )
    if (!resp.ok) {
      const text = await resp.text()
      throw new Error(`预览失败: ${resp.status} ${text}`)
    }
    return resp.json()
  },

  async importRelocate(req: ImportRelocateRequest): Promise<ImportPreview> {
    return apiClient.post<ImportPreview>('/api/tags/import/relocate', req)
  },

  async importCommit(req: ImportCommitRequest): Promise<ImportSummary> {
    return apiClient.post<ImportSummary>('/api/tags/import/commit', req)
  },
}

/** 批量分配标签的结果 */
export interface BatchAssignResult {
  success: boolean
  files: number
  tags: number
  /** 不可交叉维度里被替换掉的标签 */
  removed_tag_ids?: number[]
  /** 原有取值被替换掉的文件数 */
  replaced_files?: number
}

// ===== 导入导出相关类型 =====

export interface ExportedTagPreview {
  export_id: string
  name: string
  color?: string | null
  icon?: string | null
  description?: string | null
  parent_export_id?: string | null
  /** 浏览维度类型（person / category）；普通标签为空 */
  facet_kind?: string | null
  /** 维度的取值能否交叉；v4 之前的包缺省为可交叉 */
  facet_multi?: boolean
  conflict: boolean
  existing_tag_id?: number | null
  /** 维度下第二层及更深的标签：导入时并入所属取值，不单独建 */
  merged_into_value?: boolean
}

export interface FileMatchEntryPreview {
  rel_path: string
  name: string
  size: number
  mtime?: number | null
  tag_export_ids: string[]
  candidate_file_ids: number[]
  thumbnail?: string | null  // base64(small 缩略图)，导出包未携带时为 null
}

export interface ImportPreview {
  token: string
  schema_version: number
  exported_at: string
  source_workspace: string
  target_workspace: string
  tags: ExportedTagPreview[]
  unique: FileMatchEntryPreview[]
  multiple: FileMatchEntryPreview[]
  unmatched: FileMatchEntryPreview[]
}

export interface ImportRelocateRequest {
  token: string
  mode: 'manual' | 'skip_all'
  rel_path?: string | null
  file_id?: number | null
}

export interface ImportTagDecision {
  export_id: string
  strategy: 'skip' | 'merge' | 'rename'
  new_name?: string | null
}

export interface ImportFileDecision {
  rel_path: string
  file_ids: number[]
}

export interface ImportCommitRequest {
  token: string
  tag_decisions: ImportTagDecision[]
  file_decisions: ImportFileDecision[]
}

export interface ImportSummary {
  tags_created: number
  tags_reused: number
  files_linked: number
  files_skipped: number
  /** 随标签包一起建出来的媒体库数量；旧版本的包里没有媒体库，为 0 */
  libraries_created: number
  /** 补写了片名或年份的文件数量（只填本地为空的字段） */
  meta_written: number
  /** 因指向浏览维度本身而没有导入的文件关联数（本地文件 × 维度）；维度不能直接加给文件 */
  facet_links_dropped: number
  /** 不可交叉维度里没有写入的关联数：本地已有别的取值的保留本地，同一条记录的第二个取值不写 */
  single_value_skipped?: number
}

// ===== 浏览维度历史数据的检查与整理 =====

/** 历史违规数据的一条示例 */
export interface FacetIssueSample {
  /** 维度名，或「维度 › 取值 › 子标签」（取值是它将并入的那一个） */
  name: string
  /** 它直接挂着的文件关联数 */
  count: number
}

/** 不合浏览维度规则的历史数据检查结果 */
export interface FacetIssues {
  /** 直接挂在维度上的文件关联数 */
  facet_links: number
  /** 取值下面的子标签数（含更深的） */
  deep_tags: number
  /** 这些子标签上的文件关联数 */
  deep_links: number
  /** 挂着文件的维度，按关联数降序，最多 5 个 */
  facet_link_samples: FacetIssueSample[]
  /** 取值下面的子标签，按标签 id 升序，最多 5 个 */
  deep_tag_samples: FacetIssueSample[]
}

/** 整理历史违规数据的结果 */
export interface FacetTidyResult {
  /** 移除的、直接挂在维度上的文件关联数 */
  facet_links_removed: number
  /** 并入所属取值的子标签数 */
  deep_tags_merged: number
  /** 这些子标签上原有的文件关联数 */
  deep_links_moved: number
  /** 每项为 [被并入的标签 id, 取值 id] */
  merged: [number, number][]
}
