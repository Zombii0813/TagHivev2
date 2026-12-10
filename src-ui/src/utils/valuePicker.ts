// 取值选择器的候选逻辑：纯函数，不依赖任何 store，便于单独测试。
//
// 详情栏按维度添加、多选后一起添加、取值合并时挑目标，三处共用这一套：
// 输入框里的字筛出候选，已有的直接选，没有的新建（合并时不能新建）。

import type { Tag } from '../types'

/** 候选列表最多显示多少项 */
export const VALUE_OPTION_LIMIT = 50

const collator = new Intl.Collator('zh-Hans-CN', { numeric: true, sensitivity: 'base' })

/** 候选列表里的一项：一个已有的取值，或者「新建」 */
export interface ValueOption {
  /** 列表渲染用的键 */
  key: string
  /** 显示的名字；新建项是输入的名字 */
  name: string
  /** 已有的取值标签；新建项为空 */
  tag: Tag | null
  /** 已有取值挂着的文件数（给了 countOf 时是库内条目数）；计数还没取到时为 null，新建项为 0 */
  count: number | null
  /** 更深层级的取值所属的上级名字，例如「枪战」的「动作」；直接取值为空串 */
  parentName: string
}

/** 选择器添加成功后带出去的结果 */
export interface AssignedPayload {
  /** 本次用到的取值标签（复用的或新建的） */
  tags: Tag[]
  /** 实际处理的文件数 */
  files: number
  /** 提交的名字 */
  name: string
  /** 是否新建了取值 */
  created: boolean
  /** 原有取值被替换掉的文件数：只有不可交叉的维度会替换，其余为 0 */
  replaced: number
  /** 不可交叉维度里被替换掉的标签 id */
  removedTagIds: number[]
}

/** 候选的计算结果 */
export interface ValueOptionResult {
  options: ValueOption[]
  /**
   * 输入的名字已经存在、但因为已经加过而没有列出时，那个取值。
   * 界面据此提示「已经加过了」，而不是「没有这个名字」。
   */
  alreadyAdded: Tag | null
}

/**
 * 维度下可以当候选的标签，按层级由浅到深。
 *
 * 维度下只有一层取值，后端按名字找取值时也只看维度的直接子标签（同名取 id 最小的），
 * 所以默认只要直接子标签；这里按同样的规则去重，保证列表里选中的就是后端会用到的那一个。
 *
 * @param facetId 维度标签 id
 * @param childrenOf 取某个标签的直接子标签
 * @param deep 为真时连同更深的后代（历史数据里取值下面的子标签）一起列出
 * @returns 去重后的候选标签
 */
export function collectFacetValues(
  facetId: number,
  childrenOf: (parentId: number) => Tag[],
  deep = false
): Tag[] {
  const result: Tag[] = []
  const seenNames = new Set<string>()
  const visited = new Set<number>([facetId])
  let level = [...childrenOf(facetId)]
  while (level.length) {
    level.sort((a, b) => a.id - b.id)
    const next: Tag[] = []
    for (const tag of level) {
      // 防御：历史数据里若有环，不至于死循环
      if (visited.has(tag.id)) continue
      visited.add(tag.id)
      if (!seenNames.has(tag.name)) {
        seenNames.add(tag.name)
        result.push(tag)
      }
      if (deep) next.push(...childrenOf(tag.id))
    }
    level = next
  }
  return result
}

/**
 * 按输入的字给出候选。
 *
 * 排序：与输入完全相同（不分大小写）的最前，其次是以它开头的，再其次是包含它的；
 * 同一档里挂的文件多的在前。「新建」放在最后：只打了半个名字就回车时，
 * 选中的是已有的那个，而不是新建一个半截的名字。
 *
 * @param values 候选标签（collectFacetValues 的结果）
 * @param query 输入框里的字
 * @param options.exclude 不列出的标签 id（已经加过的、合并时的自己）
 * @param options.allowCreate 输入的名字不存在时是否给出「新建」
 * @param options.parentNameOf 取更深层级标签的上级名字
 * @param options.limit 最多列出多少个已有取值
 * @param options.countOf 取候选标签的文件数，排序与显示都用它；不给时用标签的 file_count。
 *   媒体库里传整库计数（只算库的范围与收录类型），计数还没取到时返回 null：不显示数字，同一档里按名字排
 * @returns 候选项，以及「输入的名字已经加过」时的那个取值
 */
export function buildValueOptions(
  values: Tag[],
  query: string,
  options: {
    exclude?: ReadonlySet<number>
    allowCreate?: boolean
    parentNameOf?: (tag: Tag) => string
    limit?: number
    countOf?: (tag: Tag) => number | null
  } = {}
): ValueOptionResult {
  const exclude = options.exclude ?? new Set<number>()
  const countOf = options.countOf ?? ((tag: Tag) => tag.file_count ?? 0)
  const name = query.trim()
  const lower = name.toLowerCase()

  // 后端按名字精确匹配（区分大小写）：完全同名的已有取值决定了「新建」该不该出现
  const exact = name ? values.find(tag => tag.name === name) ?? null : null
  const alreadyAdded = exact && exclude.has(exact.id) ? exact : null

  const rank = (tag: Tag) => {
    const text = tag.name.toLowerCase()
    if (text === lower) return 0
    return text.startsWith(lower) ? 1 : 2
  }
  const matched = values
    .filter(tag => !exclude.has(tag.id) && (!lower || tag.name.toLowerCase().includes(lower)))
    .sort((a, b) =>
      rank(a) - rank(b)
      || (countOf(b) ?? 0) - (countOf(a) ?? 0)
      || collator.compare(a.name, b.name)
    )
    .slice(0, options.limit ?? VALUE_OPTION_LIMIT)

  const list: ValueOption[] = matched.map(tag => ({
    key: `tag-${tag.id}`,
    name: tag.name,
    tag,
    count: countOf(tag),
    parentName: options.parentNameOf?.(tag) ?? '',
  }))
  if (options.allowCreate && name && !exact) {
    list.push({ key: `new-${name}`, name, tag: null, count: 0, parentName: '' })
  }
  return { options: list, alreadyAdded }
}
