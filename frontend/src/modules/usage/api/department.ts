import { http } from '../../../shared/http.ts'
import { list, nullableNumber, number, object, string } from '../../../shared/validation.ts'

function parseRecord(value: unknown) {
  const row = object(value)
  return {
    id: string(row.run_id),
    caller: typeof row.user_name === 'string' ? row.user_name : '账号不可用',
    model: typeof row.model_name === 'string' && row.model_name ? row.model_name : '模型不可用',
    input: nullableNumber(row.input_tokens),
    output: nullableNumber(row.output_tokens),
    time: new Date(string(row.created_at)).toLocaleString('zh-CN'),
    points: typeof row.points === 'string' ? row.points : '—',
    status: string(row.status)
  }
}
const parseMembers = list((value) => {
  const item = object(value)
  return {
    id: string(item.user_id),
    name: typeof item.user_name === 'string' ? item.user_name : '账号不可用',
    calls: number(item.calls),
    input: number(item.input_tokens),
    output: number(item.output_tokens)
  }
})
function parseSummary(value: unknown) {
  const data = object(value)
  return {
    total: number(data.total),
    input: number(data.input_tokens),
    output: number(data.output_tokens),
    unknown: number(data.unknown),
    points: string(data.points),
    records: list(parseRecord)(data.records),
    membersTotal: number(data.members_total ?? 0),
    members: parseMembers(data.members ?? []),
    chartMembers: parseMembers(data.chart_members ?? [])
  }
}
export const listDepartmentUsage = (query: URLSearchParams, signal: AbortSignal) =>
  http.request(`/usage/department?${query}`, { signal, decode: parseSummary })
export const getDepartmentUsage = (id: string, signal: AbortSignal) =>
  http.request(`/usage/department/${encodeURIComponent(id)}`, { signal, decode: parseRecord })
