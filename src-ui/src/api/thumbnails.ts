import { apiClient } from './client'
import { mediaUrl } from './baseUrl'

/**
 * 缩略图规格。
 *
 * small / medium / large / xl 是方形规格：画面等比缩放后居中铺在深色方形画布上，
 * 目前仍用于目录卡片、取值墙拼图、头像与文件选择器；
 * medium-fit / large-fit / xl-fit 是原比例规格：边界与同名方形规格相同，只等比缩放、不铺底，
 * 输出保持原画面比例（透明图保留透明）。文件卡片与媒体卡片的封面取 large-fit
 * （utils/cardLayout.ts 的 GRID_COVER_SIZE），前端 object-fit: cover 填满封面框并居中裁剪；
 * 详情栏预览（UI-09-01）取 xl-fit（800px），横向铺满详情栏、按画面比例完整显示，高 DPR 下也清晰。
 */
export type ThumbnailSize = 'small' | 'medium' | 'large' | 'xl' | 'medium-fit' | 'large-fit' | 'xl-fit'

export const thumbnailApi = {
  // 获取缩略图 URL
  getThumbnailUrl(fileId: number, size: ThumbnailSize = 'medium'): string {
    return mediaUrl(`/api/thumbnails/${fileId}?size=${size}`)
  },

  // 按任意本地文件路径获取缩略图 URL（用于 explorer 目录自定义封面）
  getThumbnailUrlByPath(path: string, size: ThumbnailSize = 'medium'): string {
    const params = new URLSearchParams({ path, size })
    return mediaUrl(`/api/thumbnails/by-path?${params.toString()}`)
  },

  // 工作区的文件列表没有媒体库封面信息，由后端按视频 ID 解析
  getVideoPosterUrl(fileId: number): string {
    return mediaUrl(`/api/thumbnails/${fileId}/poster`)
  },

  // 获取原始文件 URL（用于原生可播放视频，如 mp4/webm）
  getFileUrl(fileId: number): string {
    return mediaUrl(`/api/files/${fileId}/preview`)
  },

  // 获取转码流 URL（用于 ts/rmvb 等非原生格式，服务端转封装/转码为 fMP4）
  getTranscodeUrl(fileId: number): string {
    return mediaUrl(`/api/files/${fileId}/transcode`)
  },

  // 清理过期缩略图
  async cleanup(maxAgeDays: number = 30): Promise<{ cleaned: number }> {
    return apiClient.post<{ cleaned: number }>(`/api/thumbnails/cleanup?max_age_days=${maxAgeDays}`)
  },

  // 获取缓存统计
  async getStats(): Promise<{ file_count: number; total_size_bytes: number; total_size_mb: number }> {
    return apiClient.get('/api/thumbnails/stats')
  },
}
