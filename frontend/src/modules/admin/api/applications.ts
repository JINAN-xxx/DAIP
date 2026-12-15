import { http } from '../../../shared/http.ts'
import { object, string, number, boolean, list } from '../../../shared/validation.ts'

export interface GovernedApplication {
  id: string
  name: string
  ownerId: string
  ownerName: string | null
  ownerEnabled: boolean
  platformEnabled: boolean
  version: number
  sourceFileLimit: number
  sourceByteLimit: number
  sourceCount: number
  sourceBytes: number
}
export interface GovernedApplicationPage {
  items: GovernedApplication[]
  total: number
}
function decode(value: unknown): GovernedApplication {
  const row = object(value)
  return {
    id: string(row.id),
    name: string(row.name),
    ownerId: string(row.owner_id),
    ownerName: row.owner_name == null ? null : string(row.owner_name),
    ownerEnabled: boolean(row.owner_enabled),
    platformEnabled: boolean(row.platform_enabled),
    version: number(row.version),
    sourceFileLimit: number(row.source_file_limit),
    sourceByteLimit: number(row.source_byte_limit),
    sourceCount: number(row.source_count),
    sourceBytes: number(row.source_bytes)
  }
}
export function listGovernedApplications(page: number, signal: AbortSignal, ownerSearch = '') {
  const query = new URLSearchParams({ page: String(page), page_size: '20' })
  if (ownerSearch) query.set('owner_search', ownerSearch)
  return http.request(`/admin/applications?${query}`, {
    signal,
    decode(value): GovernedApplicationPage {
      const row = object(value)
      if (!Array.isArray(row.items)) throw new Error('应用列表格式无效')
      return { items: row.items.map(decode), total: number(row.total) }
    }
  })
}
export interface LimitRange {
  minimum: string
  maximum: string
  configuredKeys: number
}

interface AuthorizationItem {
  id: string
  name: string | null
  model: string | null
  status: 'available' | 'unavailable' | 'not_granted'
  actions: string[]
}

interface AuthorizationTotal {
  configured: number
  unavailable: number
  items: AuthorizationItem[]
}

function decodeLimit(value: unknown): LimitRange | null {
  if (value == null) return null
  const row = object(value)
  return {
    minimum: string(row.minimum),
    maximum: string(row.maximum),
    configuredKeys: number(row.configured_keys)
  }
}

function decodeAuthorization(value: unknown): AuthorizationTotal {
  const row = object(value)
  return {
    configured: number(row.configured),
    unavailable: number(row.unavailable),
    items:
      row.items == null
        ? []
        : list((value): AuthorizationItem => {
            const item = object(value)
            const status = item.status
            if (status !== 'available' && status !== 'unavailable' && status !== 'not_granted')
              throw new Error('授权资源状态格式不正确')
            return {
              id: string(item.id),
              name: item.name == null ? null : string(item.name),
              model: item.model == null ? null : string(item.model),
              status,
              actions: list(string)(item.actions)
            }
          })(row.items)
  }
}

function decodeDetail(value: unknown) {
  const row = object(value)
  const limits = object(row.limits)
  const requests = object(row.requests)
  const usage = object(row.usage)
  const authorizations = object(row.authorizations)
  return {
    application: decode(row.application),
    lastCalledAt: row.last_called_at == null ? null : string(row.last_called_at),
    ownerAccountActive: boolean(row.owner_account_active),
    ownerCanInvoke: boolean(row.owner_can_invoke),
    usableKeys: number(row.usable_keys),
    expiredKeys: number(row.expired_keys),
    revokedKeys: number(row.revoked_keys),
    limits: {
      resourceRpm: decodeLimit(limits.resource_rpm),
      rpm: decodeLimit(limits.rpm),
      tpm: decodeLimit(limits.tpm),
      concurrency: decodeLimit(limits.concurrency),
      monthlyPoints: decodeLimit(limits.monthly_points),
      monthlyBudgets: Object.entries(object(limits.monthly_budgets)).map(([currency, value]) => ({
        currency,
        limit: decodeLimit(value)
      }))
    },
    requests: {
      recorded: number(requests.recorded_requests),
      failed: number(requests.failed_requests),
      limitRejections: number(requests.limit_rejections),
      pointsRejections: number(requests.points_rejections)
    },
    usage: {
      executions: number(usage.executions),
      completed: number(usage.completed),
      failed: number(usage.failed),
      unconfirmed: number(usage.unconfirmed_usage),
      inputTokens: number(usage.input_tokens),
      outputTokens: number(usage.output_tokens),
      chargedPoints: string(usage.charged_points)
    },
    authorizations: {
      models: decodeAuthorization(authorizations.models),
      assistants: decodeAuthorization(authorizations.assistants),
      knowledgeBases: decodeAuthorization(authorizations.knowledge_bases),
      mcpTools: decodeAuthorization(authorizations.mcp_tools)
    }
  }
}

export type GovernedApplicationDetail = ReturnType<typeof decodeDetail>
export const getGovernedApplication = (id: string, signal: AbortSignal) =>
  http.request('/admin/applications/' + encodeURIComponent(id), { signal, decode: decodeDetail })

export const setApplicationPlatformState = (
  row: GovernedApplication,
  enabled: boolean,
  signal: AbortSignal
) =>
  http.request(`/admin/applications/${encodeURIComponent(row.id)}/state`, {
    method: 'PATCH',
    body: { enabled, expected_version: row.version },
    signal,
    decode
  })
export const setApplicationResourceQuota = (
  row: GovernedApplication,
  count: number,
  bytes: number,
  signal: AbortSignal
) =>
  http.request(`/admin/applications/${encodeURIComponent(row.id)}/resource-quota`, {
    method: 'PATCH',
    body: { source_file_limit: count, source_byte_limit: bytes, expected_version: row.version },
    signal,
    decode(value) {
      return number(object(value).version)
    }
  })
