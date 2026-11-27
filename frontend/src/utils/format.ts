/**
 * 展示格式化工具：截止时间友好倒计时、金额/数字千分位
 * 所有页面共用，禁止各页自行拼 ISO 日期字符串
 */
import { t, getLocale } from '../i18n'

const fmtLocale = () => (getLocale() === 'en' ? 'en-US' : 'zh-CN')

/** 金额：¥1,000（千分位） */
export function formatMoney(n: number | string | null | undefined): string {
  const num = Number(n)
  if (!Number.isFinite(num) || num <= 0) return ''
  return `¥${num.toLocaleString(fmtLocale())}`
}

/** 参与人数等数字：千分位（不补零） */
export function formatCount(n: number | null | undefined): string {
  const num = Number(n)
  if (!Number.isFinite(num)) return '0'
  return num.toLocaleString(fmtLocale())
}

/**
 * 报名截止时间：友好倒计时
 * - 今天 HH:MM 截止 / 明天 HH:MM 截止 / 还剩 N 天（≤30 天）
 * - 超过 30 天或已截止 → 展示日期（已截止附加文案）
 *
 * 按本地日历日判断今天/明天（修复：Math.ceil(剩余/24h) 会把"今天稍晚截止"
 * 误报成"明天截止"——不到 24 小时 ≠ 明天）。
 */
export function formatDeadline(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return ''
  const now = new Date()
  const time = d.toLocaleTimeString(fmtLocale(), { hour: '2-digit', minute: '2-digit' })
  if (d.getTime() < now.getTime()) {
    return t('已截止（{date}）', { date: d.toLocaleString(fmtLocale()) })
  }
  // 本地日历日零点差：今天 23:00 的截止 = 今天（dayDiff 0），不是"明天"
  const dayStart = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime()
  const dayDiff = Math.round((dayStart(d) - dayStart(now)) / 86400000)
  if (dayDiff === 0) return t('今天 {time} 截止', { time })
  if (dayDiff === 1) return t('明天 {time} 截止', { time })
  if (dayDiff <= 30) return t('还剩 {days} 天', { days: dayDiff })
  return d.toLocaleDateString(fmtLocale())
}

/** 礼物评分等级文案：从「夯」到「拉完了」（1 星→拉完了，5 星→夯爆了） */
export const RATING_LEVELS: Record<number, string> = {
  1: '拉完了',
  2: 'NPC',
  3: '人上人',
  4: '顶级',
  5: '夯',
}

/** 把 1-5 星映射成等级文案（0/空 → 空串） */
export function ratingLabel(n: number | null | undefined): string {
  const v = Math.max(0, Math.min(5, Number(n) || 0))
  return v >= 1 ? RATING_LEVELS[v] : ''
}

/** 注册日期等历史日期：zh-CN 日期 */
export function formatDate(iso: string | null | undefined): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return '—'
  return d.toLocaleDateString(fmtLocale())
}
