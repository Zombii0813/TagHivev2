// 媒体信息里片名与年份的输入校验。

// 年份的允许范围，与后端的校验一致
export const MEDIA_YEAR_MIN = 1800
export const MEDIA_YEAR_MAX = 2200

/**
 * 校验用户填写的年份。
 *
 * @param text 输入框里的内容
 * @returns year 为 null 且 error 为空表示没填；error 非空表示填得不对
 */
export function parseMediaYear(text: string): { year: number | null; error: string } {
  const clean = text.trim()
  if (!clean) return { year: null, error: '' }
  if (!/^\d{4}$/.test(clean)) return { year: null, error: '年份写四位数字，比如 1994' }
  const year = Number(clean)
  if (year < MEDIA_YEAR_MIN || year > MEDIA_YEAR_MAX) {
    return { year: null, error: `年份要在 ${MEDIA_YEAR_MIN} 到 ${MEDIA_YEAR_MAX} 之间` }
  }
  return { year, error: '' }
}
