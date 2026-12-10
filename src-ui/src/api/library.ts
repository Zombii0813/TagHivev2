import { apiClient } from './client'
import type {
  AssignValuesRequest,
  AssignValuesResult,
  CoverUploadResult,
  FacetWall,
  LibraryDeletePreview,
  LibraryDeleteResult,
  LibraryFacetCounts,
  LibraryFacetCountsRequest,
  LibrarySummary,
  LibrarySummaryRequest,
  MediaLibrary,
  MediaLibraryCreate,
  MediaLibraryUpdate,
} from '../types'

// 媒体库接口。媒体库只是标签的浏览视图：除上传封面图（只写应用数据目录的 covers/）外，
// 这里的接口不写文件系统，文件与取值的关联仍只存在标签关联里。
export const libraryApi = {
  // 列出全部媒体库，按侧栏顺序（媒体库不属于任何工作区）
  async list(): Promise<MediaLibrary[]> {
    return apiClient.get<MediaLibrary[]>('/api/library')
  },

  async create(body: MediaLibraryCreate): Promise<MediaLibrary> {
    return apiClient.post<MediaLibrary>('/api/library', body)
  },

  // 只修改 body 里出现的字段；facet_ids 整体替换维度列表，顺序即显示顺序
  async update(id: number, body: MediaLibraryUpdate): Promise<MediaLibrary> {
    return apiClient.put<MediaLibrary>(`/api/library/${id}`, body)
  },

  // 删除媒体库。只有这个库在用的维度连同它们下面的全部标签一并删除（文件上的这些标签随之移除）；
  // 与其他媒体库共用的维度保留，只移除这个库范围里的文件关联，被清空的共用取值随之删除；
  // 文件本身不动。库不存在时为 404
  async remove(id: number): Promise<LibraryDeleteResult> {
    return apiClient.delete<LibraryDeleteResult>(`/api/library/${id}`)
  },

  // 删除前的预览：会删掉哪些维度、多少个取值，多少个文件会失去相关标签，哪些共用维度保留。
  // 只读，与实际删除按同一份计划算；库不存在时为 404
  async deletePreview(id: number): Promise<LibraryDeletePreview> {
    return apiClient.get<LibraryDeletePreview>(`/api/library/${id}/delete-preview`)
  },

  // 取值墙：一个维度下有内容的全部取值及各自的条目数
  async wall(libraryId: number, facetId: number): Promise<FacetWall> {
    return apiClient.get<FacetWall>(`/api/library/${libraryId}/wall`, {
      params: { facet_id: facetId },
    })
  },

  // 当前条件下的条目数、未整理的条目数、各维度各取值的条目数
  async summary(libraryId: number, body: LibrarySummaryRequest): Promise<LibrarySummary> {
    return apiClient.post<LibrarySummary>(`/api/library/${libraryId}/summary`, body, { retryOnNetworkError: true })
  },

  // 交叉筛选条的收窄：不同维度按各自的条件统计各取值的条目数。只读，可重发
  async facetCounts(libraryId: number, body: LibraryFacetCountsRequest): Promise<LibraryFacetCounts> {
    return apiClient.post<LibraryFacetCounts>(`/api/library/${libraryId}/facet-counts`, body, { retryOnNetworkError: true })
  },

  // 按名称给一批文件加上某个维度的取值：已有同名取值就复用，没有就新建
  async assignValues(body: AssignValuesRequest): Promise<AssignValuesResult> {
    return apiClient.post<AssignValuesResult>('/api/library/assign-values', body)
  },

  // 上传一张封面图：请求体是图片原始字节，后端校验是图片后存进应用数据目录的 covers/
  // （按内容命名，同一张只存一份），返回它的路径；拿到路径后照常写进文件或标签的 cover_path。
  // 空图 400、超过 20 MB 413、不是支持的图片 415
  async uploadCover(image: Blob): Promise<CoverUploadResult> {
    return apiClient.post<CoverUploadResult>('/api/library/cover-upload', image, {
      headers: { 'Content-Type': image.type || 'application/octet-stream' },
      timeout: 60000,
    })
  },
}
