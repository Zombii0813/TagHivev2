import { apiClient } from './client'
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

  // 取手工排好的标签顺序；root 为空是全局视图与媒体库共用的那份，没有排过时为 null
  async getOrder(root?: string): Promise<number[] | null> {
    const { tag_ids } = await apiClient.get<{ tag_ids: number[] | null }>('/api/tags/order', { params: { root } })
    return tag_ids
  },

  // 保存手工排好的标签顺序
  async setOrder(root: string | undefined, tagIds: number[]): Promise<void> {
    await apiClient.put('/api/tags/order', { root: root ?? null, tag_ids: tagIds })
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
