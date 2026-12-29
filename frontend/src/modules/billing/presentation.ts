/// <reference lib="es2023.intl" />
import { hasPermission } from '../../shared/platformAccess.ts'
import type { CreditRateInput } from './api/types.ts'

export function validPoints(value: string, positive = false): boolean {
  return /^(0|[1-9]\d*)(\.\d{1,18})?$/.test(value) && (!positive || /[1-9]/.test(value))
}

const pointsFormatter = new Intl.NumberFormat('zh-CN', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2
})

export function formatPoints(value: string): string {
  // Preserve the decimal string through rounding, even above Number.MAX_SAFE_INTEGER.
  const amount = pointsFormatter.format(value as `${number}`)
  return amount === '-0.00' ? '0.00' : amount
}

export function formatCurrencyAmount(value: string): string {
  const [integer = '0', fraction = ''] = value.split('.')
  const trimmed = fraction.replace(/0+$/, '')
  return `${integer.replace(/\B(?=(\d{3})+(?!\d))/g, ',')}${trimmed ? `.${trimmed}` : ''}`
}

export function creditAccess(user: { is_admin: boolean; permissions?: readonly string[] } | null) {
  return {
    read: hasPermission(user, 'ai:credits:read'),
    adjust: hasPermission(user, 'ai:credits:adjust'),
    configure: hasPermission(user, 'ai:credits:configure'),
    reconcile: hasPermission(user, 'ai:credits:reconcile'),
    switchMode: Boolean(user?.is_admin)
  }
}

export function rateError(rate: CreditRateInput): string {
  const values = [rate.input_points, rate.output_points, rate.cache_points, rate.search_points]
  if (values.some((value) => !validPoints(value))) return '积分单价须为非负十进制数，最多 18 位小数'
  if (rate.is_free)
    return values.some((value) => /[1-9]/.test(value)) ? '免费模型的所有积分单价须为零' : ''
  const relevant = rate.billing_mode === 'search_unit' ? [rate.search_points] : values.slice(0, 3)
  return relevant.some((value) => /[1-9]/.test(value)) ? '' : '零价格必须明确标记为免费'
}
export function normalizeCreditPrices(rate: CreditRateInput): CreditRateInput {
  const normalize = (value: string): string => {
    const trimmed = value.trim()
    if (!validPoints(trimmed)) return trimmed
    const [whole = '0', fraction = ''] = trimmed.split('.')
    const digits = fraction.replace(/0+$/, '')
    return digits ? `${whole}.${digits}` : whole
  }
  return {
    billing_mode: rate.billing_mode,
    is_free: rate.is_free,
    input_points: normalize(rate.input_points),
    output_points: normalize(rate.output_points),
    cache_points: normalize(rate.cache_points),
    search_points: normalize(rate.search_points)
  }
}
export function sameCreditPrices(left: CreditRateInput, right: CreditRateInput): boolean {
  return (
    JSON.stringify(normalizeCreditPrices(left)) === JSON.stringify(normalizeCreditPrices(right))
  )
}
export const ledgerKind = (kind: string): string =>
  ({
    grant: '发放',
    reclaim: '回收',
    reserve: '预占',
    settle: '消费结算',
    release: '释放预占',
    reconcile: '人工核对',
    failure_waive: '异常免计',
    unknown: '用量待核对',
    adjustment: '调整'
  })[kind] ?? '其他积分记录'
export const usageStatus = (status: string): string =>
  ({ reserved: '预占中', unknown: '待核对', settled: '已结算' })[status] ?? '状态未知'
export const creditTime = (value: string): string =>
  new Date(value).toLocaleString('zh-CN', { hour12: false })
export function monthlyPointsLimit(value: string): string | null {
  const trimmed = value.trim()
  if (!trimmed) return null
  if (!validPoints(trimmed)) throw new Error('月积分上限须为非负十进制数，最多 18 位小数')
  return trimmed
}

export const creditSource = (source: string): string =>
  ({
    chat: '对话',
    chat_summary: '会话摘要',
    agent_summary: '助手摘要',
    connection_test: '模型测试',
    public: '开发接入',
    agent_preview: '助手调试',
    agent_chat: '助手对话',
    agent_invocation: '智能体 API',
    work_turn: '工作执行',
    knowledge: '知识处理',
    knowledge_embedding: '知识索引',
    knowledge_retrieval: '知识检索',
    knowledge_graph: '知识图谱',
    embedding: '向量处理',
    rerank: '重排序'
  })[source] ?? '其他调用'
