// 媒体库交叉筛选条（UI-08-14）的行与芯片：纯函数，不依赖任何 store，便于单独测试。
//
// 库的每个维度都出一行；一个芯片都列不出来时只有维度名，右侧空着，不写占位说明。
// 取值联动：取值页所在的取值是这一页的范围，收窄每一行，包括它自己所在的维度（「合作…」「兼属…」那一行）；
// 附加条件按标准分面语义，只收窄别的维度，不收窄自己所在的那一行，所以同一行里还能换一个取值。
// 没有要看的条件时列出维度的全部取值（含库里还没有文件的）；有条件时只列与它们共同标记过文件的取值，
// 本行已选的始终保留。搜索词与类型筛选不参与。
// 芯片上的数字与相对先后仍按整库计数，不随条件变化。
// 不可交叉的维度（一个文件只有一个取值）那一行是单选：点另一个取值替换本行已选的条件
// （见 toggleCrossFilterCond）；它的取值页上同一维度不可能「兼属」别的取值，这一行不列取值，
// 只列条件里属于它的标签，没有时右侧空着（标题就是维度名）。

import type { LibraryFacetCounts, LibrarySummary, LibraryView, Tag } from '../types'

// 中文按拼音排，数字按大小排
const collator = new Intl.Collator('zh-Hans-CN', { numeric: true })

/** 交叉筛选条上的一个芯片 */
export interface CrossFilterChip {
  tag: Tag
  /**
   * 库里一共有多少条目带这个取值（整库计数，与当前条件无关，没有就是 0）。
   * 整库计数还没取到、或者它不是维度的直接取值（历史深层标签、普通标签）时为 null，不显示数字
   */
  total: number | null
  /** 是否已作为条件选中 */
  on: boolean
  /** 是否是维度的直接取值；否则是条件里的历史深层标签或普通标签，只能去掉 */
  isValue: boolean
}

/** 交叉筛选条上的一行 */
export interface CrossFilterRow {
  key: string
  /** 行对应的维度 id；普通标签那一行为 null */
  facetId: number | null
  /** 行对应的维度取值不可交叉：这一行单选，点另一个取值替换本行已选的；普通标签那一行为 false */
  exclusive: boolean
  label: string
  /** 行的颜色：维度颜色，没有时用主题色 */
  color: string
  /** 可以为空：维度一个芯片都列不出来时这一行只有维度名 */
  chips: CrossFilterChip[]
}

/** 排出交叉筛选条所需的数据 */
export interface CrossFilterInput {
  /** 媒体库的维度，按维度条上的顺序 */
  facets: readonly Tag[]
  /** 取维度的全部取值（直接子标签） */
  valuesOf: (facetId: number) => readonly Tag[]
  /** 标签 id → 标签 */
  tagMap: ReadonlyMap<number, Tag>
  /** 标签 id → 它在这个库里属于哪个维度；与库的维度无关的标签不在其中 */
  places: ReadonlyMap<number, { facetId: number }>
  /** 标签页在库里的位置 */
  view: Pick<LibraryView, 'facetId' | 'valueId' | 'conds'>
  /** 整库计数（不带任何条件）；还没取到时为空，取值按名字排 */
  overview?: Pick<LibrarySummary, 'facets'> | null
  /**
   * 各维度在收窄条件下仍有文件的取值（见 buildCrossFilterScopes）；
   * 还没取到、或其中没有某个维度的键时，那一行照旧全列
   */
  matches?: Pick<LibraryFacetCounts, 'facets'> | null
}

/** 芯片悬停提示里的量词与称呼，见 utils/libraryDisplay.ts 的 libraryWording */
export interface CrossFilterWording {
  unit: string
  noun: string
}

/**
 * 维度取值在交叉筛选条上的先后：按库内总条目数从多到少，再按名字。
 *
 * 只看整库计数，与当前条件无关：点选芯片后一行里的取值可能变少，剩下的相对先后不变。
 *
 * @param values 维度的取值
 * @param counts 整库计数里这个维度的「取值 id → 条目数」；还没取到时为空，只按名字排
 * @returns 排好序的新数组，不改动传入的数组
 */
export function sortFacetValues(
  values: readonly Tag[],
  counts?: Readonly<Record<number, number>> | null
): Tag[] {
  const countOf = (tag: Tag) => counts?.[tag.id] ?? 0
  return [...values].sort((a, b) => countOf(b) - countOf(a) || collator.compare(a.name, b.name) || a.id - b.id)
}

/**
 * 收窄一行的条件：取值页所在的取值，加上附加条件里不属于这个维度的那些。
 *
 * 取值页所在的取值对每个维度都算，包括它自己的维度：那一行只列与它共同标记过文件的取值。
 * 普通标签没有归属，对每个维度都算；取值下面的历史深层标签算所属维度自己的。
 *
 * @param view 标签页在库里的位置
 * @param places 标签 id → 它在这个库里属于哪个维度
 * @param facetId 这一行的维度 id
 * @returns 条件的标签 id，去重、按 id 升序（先后不同的同一组条件得到同一个结果）
 */
export function crossFilterNarrowing(
  view: Pick<LibraryView, 'valueId' | 'conds'>,
  places: ReadonlyMap<number, { facetId: number }>,
  facetId: number,
): number[] {
  const picked = new Set(view.conds.filter(id => places.get(id)?.facetId !== facetId))
  if (view.valueId !== null) picked.add(view.valueId)
  return [...picked].sort((a, b) => a - b)
}

/** 一组要一起统计的维度：它们的取值都按同一组条件收窄 */
export interface CrossFilterScope {
  facetIds: number[]
  conds: number[]
}

/**
 * 哪些维度要按哪组条件收窄。
 *
 * 条件相同的维度并成一组，按维度条顺序；没有条件要看的维度照旧全列，不在其中；
 * 不可交叉维度的取值页上那一行不列取值，也不在其中。
 *
 * @param input 维度、位置索引与标签页在库里的位置
 * @returns 各组；没有任何维度需要收窄时为空数组
 */
export function buildCrossFilterScopes(
  input: Pick<CrossFilterInput, 'facets' | 'places' | 'view'>,
): CrossFilterScope[] {
  const { facets, places, view } = input
  const byKey = new Map<string, CrossFilterScope>()
  for (const facet of facets) {
    // 不可交叉维度的取值页：这一行不列取值，不用算
    if (view.valueId !== null && facet.id === view.facetId && facet.facet_multi === false) continue
    const conds = crossFilterNarrowing(view, places, facet.id)
    if (!conds.length) continue
    const key = conds.join(',')
    const scope = byKey.get(key)
    if (scope) scope.facetIds.push(facet.id)
    else byKey.set(key, { facetIds: [facet.id], conds })
  }
  return [...byKey.values()]
}

/**
 * 排出交叉筛选条的各行。
 *
 * - 每个维度一行，按维度条顺序；在取值页上，所在的维度排到最后并换个说法
 *   （人物是「合作…」，分类是「兼属…」；不可交叉的维度谈不上兼属，仍用维度名），
 *   这一行不列当前取值本身（就是这一页）。
 * - 行里先列维度的直接取值（见 sortFacetValues）：没有条件要看（见 crossFilterNarrowing）时全列；
 *   有条件时只列 matches 里这个维度下仍有文件的取值，已选的不论命中与否都留在原位，
 *   只是选中态；matches 还没取到（没有这个维度的键）时照旧全列。数字始终是整库计数。
 *   条件里属于这个维度、但不是它直接取值的历史深层标签，作为选中芯片排在后面，
 *   保证选中的条件永远看得见。
 * - 库的每个维度都出一行，行的有无只取决于库的维度列表；一个芯片都列不出来时
 *   （还没有取值、除这一页外没有别的取值、取值都被条件收窄掉）右侧空着，不写占位说明。
 * - 取值页所在的维度不可交叉时，同一维度不可能「兼属」别的取值，这一行不列取值，
 *   只列条件里属于它的标签（历史深层标签、切换前留下的同维度取值，保证选中的条件看得见）；
 *   一个都没有时右侧空着。
 * - 条件里不属于任何维度的普通标签，单独一行「标签」，只能去掉。
 *
 * @param input 维度、取值、标签、位置、整库计数与收窄结果
 * @returns 各行；没有任何行时为空数组
 */
export function buildCrossFilterRows(input: CrossFilterInput): CrossFilterRow[] {
  const { facets, valuesOf, tagMap, places, view, overview, matches } = input
  const selected = new Set(view.conds)
  const rows: CrossFilterRow[] = []

  const own = view.valueId !== null ? facets.find(facet => facet.id === view.facetId) : undefined
  const ordered = own ? [...facets.filter(facet => facet !== own), own] : facets

  for (const facet of ordered) {
    const counts = overview ? overview.facets[facet.id] ?? {} : null
    const exclusive = facet.facet_multi === false
    // 不可交叉维度的取值页：一个文件在这个维度下只有当前这一个取值，不列别的
    const ownExclusive = facet === own && exclusive
    const all = ownExclusive ? [] : valuesOf(facet.id).filter(value => facet !== own || value.id !== view.valueId)
    // 按这一页的取值与别的维度（和普通标签）上的条件收窄；结果还没取到（没有这个维度的键）时照旧全列
    const hits = crossFilterNarrowing(view, places, facet.id).length ? matches?.facets[facet.id] : undefined
    const values = sortFacetValues(
      hits ? all.filter(value => selected.has(value.id) || (hits[value.id] ?? 0) > 0) : all,
      counts
    )
    const chips: CrossFilterChip[] = values.map(tag => ({
      tag,
      total: counts ? counts[tag.id] ?? 0 : null,
      on: selected.has(tag.id),
      isValue: true,
    }))

    // 条件里属于这个维度、但不在上面的标签（取值下面的历史深层标签等），按条件的先后排在后面
    const listed = new Set(chips.map(chip => chip.tag.id))
    for (const id of view.conds) {
      if (listed.has(id) || places.get(id)?.facetId !== facet.id) continue
      const tag = tagMap.get(id)
      if (!tag) continue
      listed.add(id)
      chips.push({ tag, total: null, on: true, isValue: false })
    }

    // 一个芯片都没有也出这一行：只有维度名，右侧空着
    rows.push({
      key: `facet:${facet.id}`,
      facetId: facet.id,
      exclusive,
      // 不可交叉的维度谈不上「兼属」「合作」，取值页上仍用维度名
      label: facet !== own || ownExclusive ? facet.name : `${facet.facet_kind === 'person' ? '合作' : '兼属'}${facet.name}`,
      color: facet.color || 'var(--color-accent)',
      chips,
    })
  }

  // 不属于任何维度的普通标签条件：单独一行，只能去掉
  const plainIds = [...new Set(view.conds.filter(id => !places.has(id)))]
  const plain = plainIds.map(id => tagMap.get(id)).filter((tag): tag is Tag => !!tag)
  if (plain.length) {
    rows.push({
      key: 'plain',
      facetId: null,
      exclusive: false,
      label: '标签',
      color: 'var(--color-accent)',
      chips: plain.map(tag => ({ tag, total: null, on: true, isValue: false })),
    })
  }
  return rows
}

/**
 * 加上或去掉一个条件。
 *
 * 已选的点一下去掉；没选的加上。不可交叉的维度里点选是替换：同一维度原有的条件
 * （含历史深层标签）先去掉，再加上这一个。
 *
 * @param conds 当前条件
 * @param tagId 点的标签
 * @param facetOf 标签 id → 它在库里所属的维度 id；不属于任何维度时为 undefined
 * @param isExclusive 维度 id → 它的取值是否不可交叉
 * @returns 新的条件，不改动传入的数组
 */
export function toggleCrossFilterCond(
  conds: readonly number[],
  tagId: number,
  facetOf: (id: number) => number | undefined,
  isExclusive: (facetId: number) => boolean,
): number[] {
  if (conds.includes(tagId)) return conds.filter(id => id !== tagId)
  const facetId = facetOf(tagId)
  if (facetId !== undefined && isExclusive(facetId)) {
    return [...conds.filter(id => facetOf(id) !== facetId), tagId]
  }
  return [...conds, tagId]
}

/**
 * 芯片的悬停提示：库里一共有多少，以及点击是加上还是去掉条件。
 *
 * @param chip 芯片
 * @param wording 量词与称呼，例如 { unit: '部', noun: '影片' }
 * @param exclusive 芯片所在的维度不可交叉：没选的芯片点击是替换本行已选的条件
 * @returns 提示文字
 */
export function describeCrossFilterChip(
  chip: CrossFilterChip,
  wording: CrossFilterWording,
  exclusive = false,
): string {
  const name = chip.tag.name
  const action = chip.on
    ? `点击去掉“${name}”这个条件`
    : exclusive
      ? `点击改为只看带“${name}”的${wording.noun}（这一维度只能选一个）`
      : `点击只看同时带“${name}”的${wording.noun}`
  if (chip.total === null) return action
  const amount = chip.total > 0
    ? `库里共有 ${chip.total} ${wording.unit}${wording.noun}带“${name}”`
    : `库里还没有带“${name}”的${wording.noun}`
  return `${amount}。${action}`
}
