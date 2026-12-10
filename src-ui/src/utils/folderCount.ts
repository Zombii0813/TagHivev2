import type { FolderNode } from '../types'

/**
 * 目录当前层级的文件数（不含子目录及其下文件）。
 *
 * 接口带 direct_file_count 时直接用；没带时（例如 sidecar 还是改动前启动的旧进程）
 * 由累计数推出：file_count 含各级子目录，减去各直接子目录的累计数就是当前层级。
 *
 * @param node 目录树节点
 * @returns 当前层级的文件数
 */
export function directFileCount(node: Pick<FolderNode, 'file_count' | 'children'> & { direct_file_count?: number }): number {
  if (typeof node.direct_file_count === 'number') return node.direct_file_count
  const childTotal = (node.children ?? []).reduce((sum, child) => sum + (child.file_count || 0), 0)
  return Math.max(0, (node.file_count || 0) - childTotal)
}
