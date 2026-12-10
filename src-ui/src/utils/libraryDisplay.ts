// 媒体库界面用到的展示小函数：纯字符串与数字处理，不依赖任何 store。

import type { CardStyle, FacetValue, LibraryDeletePreview, ThumbnailSource } from '../types'

/**
 * 字符串哈希（FNV-1a，32 位无符号）。
 *
 * 只用来从名字派生稳定的颜色偏转，同一个名字每次得到同一个值；不用于任何安全用途。
 *
 * @param text 任意字符串
 * @returns 0 到 2^32-1 之间的整数
 */
export function hashName(text: string): number {
  let hash = 0x811c9dc5
  for (let i = 0; i < text.length; i++) {
    hash ^= text.charCodeAt(i)
    hash = Math.imul(hash, 0x01000193)
  }
  return hash >>> 0
}

/**
 * 头像上显示的字。
 *
 * 西文名取前两个字母；带间隔号的译名取最后一段（姓氏）的前两个字；
 * 中文名取末两个字（单名时去掉姓，双名时就是名字）。
 *
 * @param name 人物的名字
 * @returns 最多两个字
 */
export function initials(name: string): string {
  const text = name.trim()
  if (!text) return ''
  if (/^[A-Za-z]/.test(text)) return text.slice(0, 2)
  if (text.includes('·')) return [...(text.split('·').pop() || text)].slice(0, 2).join('')
  const chars = [...text]
  return chars.length <= 2 ? text : chars.slice(-2).join('')
}

/**
 * 头像底色相对维度颜色的色相偏转。
 *
 * 同一个维度下的人物共用维度的颜色，再按名字偏转一点，墙上才不会是一整片同色。
 *
 * @param name 人物的名字
 * @returns -18 到 18 之间的角度
 */
export function hueShift(name: string): number {
  return (hashName(name) % 37) - 18
}

// ── 卡片样式（封面比例） ──

/** 一种卡片样式的固定参数 */
export interface CardStyleSpec {
  value: CardStyle
  /** 封面宽与高的比例分子、分母，如 2:3 为 [2, 3] */
  ratio: readonly [number, number]
  /** 比例的写法，如「2:3」 */
  ratioText: string
  /** 样式名，只作悬停提示 */
  label: string
  /**
   * 卡片宽度相对卡片大小滑块的倍数。滑块给的是 2:3 海报的宽度；越横的封面同样的宽度下越矮，
   * 要放宽一些，否则一行里挤满又矮又小的封面
   */
  widthFactor: number
  /**
   * 信息行的写法：poster 是「年份 · 时长 · 分辨率」，时长不压在封面上；
   * frame 把时长压在封面右下角，信息行先写人物
   */
  layout: 'poster' | 'frame'
}

/** 全部卡片样式，按设置弹窗里的顺序：2:3、16:9、3:4、4:3、1:1 */
export const CARD_STYLE_SPECS: readonly CardStyleSpec[] = [
  { value: 'poster', ratio: [2, 3], ratioText: '2:3', label: '海报', widthFactor: 1, layout: 'poster' },
  { value: 'frame', ratio: [16, 9], ratioText: '16:9', label: '画面', widthFactor: 1.55, layout: 'frame' },
  { value: 'portrait', ratio: [3, 4], ratioText: '3:4', label: '竖版', widthFactor: 1.1, layout: 'poster' },
  { value: 'landscape', ratio: [4, 3], ratioText: '4:3', label: '横版', widthFactor: 1.4, layout: 'frame' },
  { value: 'square', ratio: [1, 1], ratioText: '1:1', label: '方形', widthFactor: 1.25, layout: 'frame' },
]

/**
 * 取卡片样式的固定参数。
 *
 * @param style 媒体库的卡片样式；不认识的取值（如更新的版本写入的）按 2:3 海报处理
 * @returns 该样式的参数
 */
export function cardStyleSpec(style: CardStyle | null | undefined): CardStyleSpec {
  return CARD_STYLE_SPECS.find(spec => spec.value === style) ?? CARD_STYLE_SPECS[0]
}

/**
 * 媒体库的量词与称呼。
 *
 * 先看收录类型：不收视频的库，只收图片说「N 张图片」，只收音频说「N 首音频」，图片与音频都收说「N 个作品」。
 * 收视频的库再看卡片样式：2:3 海报样式放的是成片，说「N 部影片」；其余样式放的多是自己拍的素材，说「N 个视频」。
 *
 * @param style 媒体库的卡片样式
 * @param types 媒体库收录的类型；不给时只按卡片样式（当作收视频）
 * @returns unit 是量词，noun 是称呼
 */
export function libraryWording(
  style: CardStyle | null | undefined,
  types?: readonly string[] | null,
): { unit: string; noun: string } {
  if (types?.length && !types.includes('video')) {
    if (!types.includes('audio')) return { unit: '张', noun: '图片' }
    if (!types.includes('image')) return { unit: '首', noun: '音频' }
    return { unit: '个', noun: '作品' }
  }
  return !style || style === 'poster' ? { unit: '部', noun: '影片' } : { unit: '个', noun: '视频' }
}
/**
 * 时长的写法：40 分钟以上写成「N 分钟」，更短的写成「分:秒」。
 *
 * @param seconds 时长（秒）；没探测过的文件为空
 * @returns 文案；没有时长时为空串
 */
export function formatDuration(seconds: number | null | undefined): string {
  if (!seconds || seconds <= 0) return ''
  const total = Math.round(seconds)
  if (total >= 2400) return `${Math.round(total / 60)} 分钟`
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`
}

/**
 * 分辨率的写法：高度 2160 及以上写 4K，其余写「高度p」。
 *
 * @param height 画面高度（像素）；没探测过的文件为空
 * @returns 文案；没有高度时为空串
 */
export function formatResolution(height: number | null | undefined): string {
  if (!height || height <= 0) return ''
  return height >= 2160 ? '4K' : `${height}p`
}

/**
 * 没有片名时卡片上显示的名字：文件名去掉扩展名。
 *
 * @param fileName 文件名
 * @returns 去掉最后一个扩展名后的名字；整个名字就是扩展名（如 .gitignore）时原样返回
 */
export function fileStem(fileName: string): string {
  const stem = fileName.replace(/\.[^.]+$/, '')
  return stem || fileName
}

// ── 网格里媒体卡片的尺寸 ──
//
// 文件区是按行虚拟化的，每行的高度必须事先算得出来，所以卡片各部分的高度
// 都在这里定死，MediaCard.vue 的样式与 BrowserView 的行高计算共用这一份。

// 卡片大小滑块给出的是 2:3 海报卡片的宽度；其他比例按 CARD_STYLE_SPECS 的 widthFactor 放宽
/** 卡片四周的内边距：选中时的底色从封面四周露出来这么宽 */
export const MEDIA_CARD_PADDING = 6
/** 封面与文字区之间的间隔 */
export const MEDIA_CARD_GAP = 8
/** 文字区的高度：片名最多两行（36），间隔 4，再加一行年份、时长等信息（18） */
export const MEDIA_CARD_INFO_HEIGHT = 58
/** 未整理清单里卡片多出来的一行「还缺……」的高度 */
export const MEDIA_CARD_NOTE_HEIGHT = 20

/**
 * 媒体卡片的宽度。
 *
 * @param style 媒体库的卡片样式
 * @param size 卡片大小滑块的值（像素）
 * @returns 卡片宽度（像素）
 */
export function mediaCardWidth(style: CardStyle, size: number): number {
  const factor = cardStyleSpec(style).widthFactor
  return factor === 1 ? size : Math.round(size * factor)
}

/**
 * 媒体卡片封面的高度：按卡片样式的比例（2:3、16:9、3:4、4:3、1:1）由封面宽度算出。
 *
 * @param style 媒体库的卡片样式
 * @param cardWidth 卡片宽度（像素），含四周的内边距
 * @returns 封面高度（像素）
 */
export function mediaCoverHeight(style: CardStyle, cardWidth: number): number {
  const coverWidth = Math.max(0, cardWidth - MEDIA_CARD_PADDING * 2)
  const [w, h] = cardStyleSpec(style).ratio
  return Math.round(coverWidth * h / w)
}

/**
 * 媒体卡片的总高度。
 *
 * @param style 媒体库的卡片样式
 * @param cardWidth 卡片宽度（像素）
 * @param withNote 是否带「还缺……」那一行（未整理清单里才有）
 * @returns 卡片高度（像素）
 */
export function mediaCardHeight(style: CardStyle, cardWidth: number, withNote = false): number {
  return MEDIA_CARD_PADDING * 2 + mediaCoverHeight(style, cardWidth) + MEDIA_CARD_GAP
    + MEDIA_CARD_INFO_HEIGHT + (withNote ? MEDIA_CARD_NOTE_HEIGHT : 0)
}

/**
 * 路径的统一写法：正斜杠、去掉末尾斜杠。比较前再转小写（Windows 路径不分大小写）。
 *
 * @param path 任意写法的路径
 * @returns 正斜杠写法
 */
export function toPosixPath(path: string): string {
  const posix = path.replace(/\\/g, '/')
  // 盘符根（D:/）保留末尾的斜杠，否则就成了「D: 盘的当前目录」
  return /^[A-Za-z]:\/$/.test(posix) ? posix : posix.replace(/\/+$/, '')
}

/**
 * 路径是否等于某个目录或位于其下（不分大小写）。
 *
 * @param path 待判断的路径
 * @param root 目录
 * @returns 等于或位于其下时为真
 */
export function isPathWithin(path: string, root: string): boolean {
  const p = toPosixPath(path).toLowerCase()
  const r = toPosixPath(root).toLowerCase().replace(/\/$/, '')
  return p === r || p.startsWith(r + '/')
}

/**
 * 标签是否属于文件所在工作区以外的工作区。
 *
 * 媒体库视角下 tagStore 装着全部工作区的标签，详情栏的「其他标签」一行与编辑弹窗都只列
 * 文件所在工作区与全局的标签，两处共用这一个判定。全局标签（workspace 为空）不算；
 * 文件落在嵌套工作区里时，上级工作区的标签也包含它，同样不算。
 *
 * @param tag 标签；不认识的标签（undefined）不算
 * @param filePath 文件路径（任意分隔符写法，不分大小写）
 * @returns 标签属于别的工作区时为真
 */
export function isOutsideFileWorkspace(tag: { workspace?: string | null } | null | undefined, filePath: string): boolean {
  return !!tag?.workspace && !isPathWithin(filePath, tag.workspace)
}

/**
 * 路径落在哪个工作区里。
 *
 * @param path 文件或目录路径
 * @param workspaces 已添加的工作区（前端自己的写法）
 * @returns 包含它的工作区；嵌套时取最里层的那个，都不包含时为 undefined
 */
export function workspaceOfPath(path: string, workspaces: readonly string[]): string | undefined {
  let best: string | undefined
  for (const ws of workspaces) {
    if (isPathWithin(path, ws) && (!best || toPosixPath(ws).length > toPosixPath(best).length)) best = ws
  }
  return best
}

/**
 * 媒体库的范围目录落在哪些工作区里，按侧栏顺序。
 *
 * @param roots 媒体库的范围目录
 * @param workspaces 已添加的工作区
 * @returns 包含某个范围目录的工作区
 */
export function workspacesOfRoots(roots: readonly string[], workspaces: readonly string[]): string[] {
  const owners = new Set(roots.map(root => workspaceOfPath(root, workspaces)).filter((ws): ws is string => !!ws))
  return workspaces.filter(ws => owners.has(ws))
}

/**
 * 范围目录的简短说明：「工作区名」或「工作区名 / 相对路径」；不在任何工作区里时是完整路径。
 *
 * @param root 范围目录
 * @param workspaces 已添加的工作区
 * @returns 说明文字
 */
export function describeRoot(root: string, workspaces: readonly string[]): string {
  const ws = workspaceOfPath(root, workspaces)
  if (!ws) return toPosixPath(root)
  const base = toPosixPath(ws)
  const name = base.split('/').filter(Boolean).pop() || base
  const rest = toPosixPath(root).slice(base.length).replace(/^\/+/, '')
  return rest ? `${name} / ${rest}` : name
}

/**
 * 去掉被别的已选目录包住的目录（范围取并集，内层的是多余的），同一目录只留第一次出现的写法，保持选择的先后。
 *
 * @param roots 已选的范围目录
 * @returns 整理后的范围目录
 */
export function outermostRoots(roots: readonly string[]): string[] {
  const unique = roots.filter((root, index) =>
    roots.findIndex(other => isPathWithin(other, root) && isPathWithin(root, other)) === index
  )
  return unique.filter(root => !unique.some(other => other !== root && isPathWithin(root, other)))
}

/** 范围树里一个目录的选中状态，见 rootState */
export type RootState = 'checked' | 'inherited' | 'partial' | 'none'

/**
 * 范围树里一个目录的选中状态。
 *
 * - checked：它本身就是已选的范围目录
 * - inherited：它在某个已选目录里面，随上级一起被选中
 * - partial：它自己没选，但它里面有已选的目录（部分子目录被选）
 * - none：与已选范围无关
 *
 * @param path 目录路径
 * @param roots 已选的范围目录
 * @returns 选中状态，按上面的先后判定
 */
export function rootState(path: string, roots: readonly string[]): RootState {
  let inherited = false
  let partial = false
  for (const root of roots) {
    const inside = isPathWithin(path, root)
    const contains = isPathWithin(root, path)
    if (inside && contains) return 'checked'
    if (inside) inherited = true
    else if (contains) partial = true
  }
  return inherited ? 'inherited' : partial ? 'partial' : 'none'
}

/**
 * 一串名字的写法：「甲」「乙」「丙」；超过 max 个时只点名前 max 个，写成「甲」「乙」「丙」等 N 个。
 *
 * @param names 名字
 * @param max 最多点名几个
 * @param unit 超过时「等 N 个」后面跟的称呼，如「维度」；为空时不跟
 * @returns 文字；没有名字时为空串
 */
export function quoteNames(names: readonly string[], max = 3, unit = ''): string {
  const named = names.slice(0, max).map(name => `「${name}」`).join('')
  return names.length > max ? `${named}等 ${names.length} 个${unit}` : named
}

/**
 * 删除媒体库确认条上的文字，按后端给的删除预览写。
 *
 * 取值分两部分写：只有这个库在用的维度连同它们的取值删除；与别的库共用的维度保留，
 * 其下只在这个库范围里用到的取值（解除关联后已没有文件）也删除。后端的 deleted_values
 * 是两者之和，独占维度的那部分是 deleted_facets[].values 之和，差值就是共用维度下的。
 *
 * @param name 媒体库名称
 * @param preview 删除预览；取不到时传 null，给一句兜底的说明（独占维度与共用维度两种情况都要写到）
 * @returns 确认文字
 */
export function describeLibraryDeletion(name: string, preview: LibraryDeletePreview | null): string {
  const head = `删除“${name}”这个媒体库？`
  if (!preview) {
    return `${head}只有它在用的维度连同取值一并删除；共用维度保留，但只在本库范围内的文件会失去这些维度的标签，`
      + '因此没有文件的取值一并删除。文件本身不会被删除。'
  }

  const ownValues = preview.deleted_facets.reduce((sum, facet) => sum + facet.values, 0)
  const clearedValues = Math.max(0, preview.deleted_values - ownValues)
  const facets = preview.deleted_facets.map(facet => facet.name)
  const kept = preview.kept_facets.map(facet => facet.name)
  const parts: string[] = []
  if (facets.length) {
    const facetText = facets.length > 3 ? quoteNames(facets, 3, '维度') : `维度${quoteNames(facets)}`
    parts.push(`将删除${facetText}` + (ownValues > 0 ? `及其 ${ownValues} 个取值` : ''))
  }
  if (kept.length) {
    parts.push(`共用维度${quoteNames(kept, 3, '')}保留`
      + (clearedValues > 0 ? `，其下 ${clearedValues} 个只用于本库的取值将删除` : ''))
  } else if (clearedValues > 0) {
    parts.push(`将删除 ${clearedValues} 个取值`)
  }
  if (preview.unlinked_files > 0) parts.push(`${preview.unlinked_files} 个文件将失去相关标签`)

  const body = parts.length ? `${parts.join('；')}。` : '标签不受影响。'
  return `${head}${body}文件本身不会被删除。`
}

/**
 * 取值的封面拼图文件。
 *
 * 新接口带着路径、大小与修改时间（缩略图生成好之后按路径自动换上）；
 * 旧缓存里只有 id 时退回只按 id 取图，仍会按退避重试等到缩略图生成。
 *
 * @param value 取值墙上的一个取值
 * @returns 拼图用的文件
 */
export function wallCoverFiles(value: FacetValue): ThumbnailSource[] {
  if (value.cover_files?.length) return value.cover_files
  return value.cover_file_ids.map(id => ({ id, path: '', size: 0 }))
}
