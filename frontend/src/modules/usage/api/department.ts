import { http } from '../../../shared/http.ts'
import { list, nullableNumber, number, object, string } from '../../../shared/validation.ts'

function parseRecord(value: unknown) {
  const row = object(value)
  return {
    id: string(row.run_id),
    model: typeof row.model_name === 'string' && row.model_name ? row.model_name : '模型不可用',
    input: nullableNumber(row.input_tokens),
    output: nullableNumber(row.output_tokens),
    time: new Date(string(row.created_at)).toLocaleString('zh-CN'),
    points: typeof row.points === 'string' ? row.points : '—',
    status: string(row.status)
  }
}
function parseSummary(value: unknown) {
  const data = object(value)
  return {
    total: number(data.total),
    input: number(data.input_tokens),
    output: number(data.output_tokens),
    unknown: number(data.unknown),
    points: string(data.points),
    records: list(parseRecord)(data.records)
  }
}
export const listDepartmentUsage = (query: URLSearchParams, signal: AbortSignal) =>
  http.request(`/usage/department?${query}`, { signal, decode: parseSummary })
export const getDepartmentUsage = (id: string, signal: AbortSignal) =>
  http.request(`/usage/department/${encodeURIComponent(id)}`, { signal, decode: parseRecord })
