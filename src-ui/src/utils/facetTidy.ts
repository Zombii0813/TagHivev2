// 「工具 → 整理浏览维度数据…」的文案：纯字符串拼装，不依赖任何 store。
//
// 要整理的是加上维度约束之前留下的两类数据：直接挂在维度上的文件关联、取值下面的子标签。

import type { FacetIssues, FacetTidyResult } from '../api/tags'

/**
 * 检查结果里有没有需要整理的数据。
 *
 * @param issues 检查接口的返回值
 * @returns 有直接挂在维度上的文件关联，或有取值下面的子标签时为真
 */
export function hasFacetIssues(issues: FacetIssues): boolean {
  return issues.facet_links > 0 || issues.deep_tags > 0
}

/**
 * 把示例拼成正文里的括号部分。
 *
 * @param items 已经写好的各个示例
 * @param partial 示例没有列全时为真，末尾加「等」
 * @returns 形如「（A、B等）」；没有示例时为空串
 */
function sampleNote(items: string[], partial: boolean): string {
  return items.length ? `（${items.join('、')}${partial ? '等' : ''}）` : ''
}

/**
 * 确认框的正文：每个元素一段。
 *
 * 只写确实有数据的类别，最后固定加一段结尾。整理不能撤销，所以每一类都写明
 * 数量、示例、会怎么处理，以及想保留时该怎么办。
 *
 * @param issues 检查接口的返回值
 * @returns 各段文字，按显示顺序
 */
export function describeFacetIssues(issues: FacetIssues): string[] {
  const lines: string[] = []

  if (issues.facet_links > 0) {
    const samples = issues.facet_link_samples
    const listed = samples.reduce((sum, sample) => sum + sample.count, 0)
    const note = sampleNote(
      samples.map(sample => `「${sample.name}」${sample.count} 条`),
      listed < issues.facet_links,
    )
    // 不再引导「回到工作区视角点这个维度」：媒体库与工作区分开浏览后，工作区视角不列维度，
    // 媒体库视角点标签树也不筛选文件，那条路已经走不通
    lines.push(
      `有 ${issues.facet_links} 条文件关联直接挂在维度上${note}。`
      + '维度本身不能加给文件，这些关联会被移除；文件本身和它带的取值不受影响。',
    )
  }

  if (issues.deep_tags > 0) {
    const samples = issues.deep_tag_samples
    const note = sampleNote(
      samples.map(sample => `「${sample.name}」`),
      samples.length < issues.deep_tags,
    )
    lines.push(
      `有 ${issues.deep_tags} 个标签挂在取值下面${note}，带着 ${issues.deep_links} 条文件关联。`
      + '维度下只有一层取值，它们会并入所属的取值：文件改挂到取值上，这些子标签连同颜色、图标和描述一起删除。'
      + '想保留某个子标签，可以取消，在标签面板里编辑它，把父标签改成别的标签或「无（顶级标签）」之后再来整理。',
    )
  }

  lines.push('整理后媒体库里各取值的数量不变。这一步不能撤销。')
  return lines
}

/**
 * 整理完成后的提示。
 *
 * 只写实际处理了的部分。两项都是 0 时说明执行时已经没有数据可整理
 * （检查之后数据变了，或者请求被自动重发、数据已由前一次整理完）。
 *
 * @param result 整理接口的返回值
 * @returns 一句提示
 */
export function describeFacetTidy(result: FacetTidyResult): string {
  const parts: string[] = []
  if (result.facet_links_removed > 0) {
    parts.push(`移除了 ${result.facet_links_removed} 条挂在维度上的文件关联`)
  }
  if (result.deep_tags_merged > 0) {
    const moved = result.deep_links_moved > 0 ? `（${result.deep_links_moved} 条文件关联改挂过去）` : ''
    parts.push(`${result.deep_tags_merged} 个子标签并入了所属取值${moved}`)
  }
  return parts.length ? `整理完成：${parts.join('，')}` : '没有需要整理的数据'
}
