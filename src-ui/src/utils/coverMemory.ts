// 网格卡片封面的跨实例记忆。
//
// 文件区按行虚拟化：滚动回收、列数变化（详情栏开合、窗口缩放、卡片大小滑块）时卡片会卸载重建，
// 列表刷新还会把文件换成内容相同的新对象。封面状态如果只放在卡片实例里，每次重建都要从占位重新来一遍，
// 已经显示过的封面就会“占位→图”闪一下。这里记下“哪个地址已经出过真图”，重建的卡片沿用同一地址直接显示。

/** 记忆条目上限：超过时丢掉最久没用过的一条，长时间浏览也不会无限增长 */
export const COVER_MEMORY_LIMIT = 5000

/** 带上限的最近使用记忆 */
export interface LruMemory<V> {
  /** 取一条记忆；取到时把它挪到“最近用过”的一端 */
  get(key: string): V | undefined
  /** 记下（或更新）一条 */
  remember(key: string, value: V): void
  /** 删掉一条 */
  forget(key: string): void
  /** 清空（测试用） */
  reset(): void
  /** 当前条数 */
  readonly size: number
}

/**
 * 建一份带上限的最近使用记忆。
 *
 * @param limit 条目上限，默认 COVER_MEMORY_LIMIT
 * @returns 记忆对象；超过上限时丢掉最久没用过的一条
 */
export function createLruMemory<V>(limit = COVER_MEMORY_LIMIT): LruMemory<V> {
  const entries = new Map<string, V>()
  return {
    get(key) {
      if (!entries.has(key)) return undefined
      const value = entries.get(key) as V
      // Map 按插入顺序迭代：删掉再插回去就挪到了“最近用过”的一端
      entries.delete(key)
      entries.set(key, value)
      return value
    },
    remember(key, value) {
      entries.delete(key)
      entries.set(key, value)
      if (entries.size > limit) entries.delete(entries.keys().next().value as string)
    },
    forget(key) {
      entries.delete(key)
    },
    reset() {
      entries.clear()
    },
    get size() {
      return entries.size
    },
  }
}

/**
 * 媒体卡片自定义封面（cover_path）的记忆：封面身份 → 载入成功时地址上的重试序号。
 *
 * 封面身份用 customCoverKey 计算。卡片重建时取到记忆就沿用同一地址并直接就绪，
 * 浏览器从内存缓存出图，不再经过占位。
 */
export const coverMemory = createLruMemory<number>()

/**
 * 自定义封面的身份：同一张封面图、同一取图规格才算同一张。
 *
 * @param path 封面图路径（文件的 cover_path）
 * @param size 取图规格
 * @returns 记忆键
 */
export function customCoverKey(path: string, size: string): string {
  return `path:${size}:${path}`
}
