import { http } from '../../../shared/http.ts'
import { list, nullableNumber, number, object, string } from '../../../shared/validation.ts'
export interface UsageRecord {
  version: number
  points_enforced: boolean
  id: string
  run_id: string
  model_id: string
  source: string
  status: string
  input_tokens: number | null
  output_tokens: number | null
  charged_tokens: number | null
  created_at: string
}
export interface UsageSummary {
  points_enabled: boolean
  total: number
  page: number
  page_size: number
  used_tokens: number
  reserved_tokens: number
  records: UsageRecord[]
  trend: DailyTokenUsage[]
}
export interface DailyTokenUsage {
  day: string
  input_tokens: number
  output_tokens: number
}
function parseRecord(value: unknown): UsageRecord {
  const data = object(value)
  return {
    version: data.version === undefined ? 1 : number(data.version),
    points_enforced: data.points_enforced === true,
    id: string(data.id),
    run_id: string(data.run_id),
    model_id: string(data.model_id),
    source: string(data.source),
    status: string(data.status),
    input_tokens: nullableNumber(data.input_tokens),
    output_tokens: nullableNumber(data.output_tokens),
    charged_tokens: nullableNumber(data.charged_tokens),
    created_at: string(data.created_at)
  }
}
export interface UsageQuery {
  page?: number
  pageSize?: number
  source?: string
  status?: string
  userId?: string | undefined
}
function parseSummary(value: unknown): UsageSummary {
  const data = object(value)
  return {
    used_tokens: number(data.used_tokens),
    reserved_tokens: number(data.reserved_tokens),
    points_enabled: data.points_enabled === true,
    total: data.total === undefined ? list(parseRecord)(data.records).length : number(data.total),
    page: data.page === undefined ? 1 : number(data.page),
    page_size: data.page_size === undefined ? 100 : number(data.page_size),
    records: list(parseRecord)(data.records),
    trend: list((value) => {
      const point = object(value)
      return {
        day: string(point.day),
        input_tokens: number(point.input_tokens),
        output_tokens: number(point.output_tokens)
      }
    })(data.trend ?? [])
  }
}
export const getUsage = (signal: AbortSignal, query: UsageQuery = {}) => {
  const params = new URLSearchParams({
    page: String(query.page ?? 1),
    page_size: String(query.pageSize ?? 20),
    include_trend: 'true'
  })
  if (query.source) params.set('source', query.source)
  if (query.status) params.set('status', query.status)
  if (query.userId) params.set('user_id', query.userId)
  return http.request(`/usage?${params}`, { signal, decode: parseSummary })
}
