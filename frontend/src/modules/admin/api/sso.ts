import { boolean, number, object, list, string } from '../../../shared/validation.ts'
import { http, decodeVoid } from '../../../shared/http.ts'
import { decodeUser, getCollection } from './index.ts'

const nullable = (value: unknown) => (value === null ? null : string(value))
function employee(value: unknown) {
  const r = object(value)
  return {
    uid: string(r.uid),
    name: string(r.name),
    department: nullable(r.department),
    active: boolean(r.active),
    user_id: nullable(r.user_id),
    username: nullable(r.username),
    allow_password: boolean(r.allow_password),
    version: number(r.version)
  }
}
function syncRun(value: unknown) {
  const r = object(value)
  return {
    started_at: string(r.started_at),
    finished_at: nullable(r.finished_at),
    full: boolean(r.full),
    manual: boolean(r.manual),
    organizations: number(r.organizations),
    people: number(r.people),
    error: nullable(r.error)
  }
}
function settings(value: unknown) {
  const r = object(value)
  return {
    mode: string(r.mode),
    version: number(r.version),
    auto_sync: boolean(r.auto_sync),
    ready: boolean(r.ready),
    sync_ready: boolean(r.sync_ready),
    force_local: boolean(r.force_local),
    callback: string(r.callback),
    pending: boolean(r.pending),
    running: boolean(r.running),
    history: list(syncRun)(r.history)
  }
}
export type SsoEmployee = ReturnType<typeof employee>
export type SsoSettings = ReturnType<typeof settings>
export const getSettings = (signal: AbortSignal) =>
  http.request('/admin/sso', { signal, decode: settings })
export const updateSettings = (policy: SsoSettings, mode: string, auto_sync: boolean) =>
  http.request('/admin/sso', {
    method: 'PUT',
    body: { expected_version: policy.version, mode, auto_sync },
    decode: decodeVoid
  })
export const requestSync = () =>
  http.request('/admin/sso/sync', {
    method: 'POST',
    body: {},
    decode: (v) => boolean(object(v).pending)
  })
export const getDirectory = (search: string, page: number, signal: AbortSignal) =>
  http.request(
    '/admin/sso/employees?' + new URLSearchParams({ search, page: String(page) }).toString(),
    {
      signal,
      decode: (value) => ({
        items: list(employee)(object(value).items),
        total: number(object(value).total)
      })
    }
  )
export const findAccounts = (search: string, signal: AbortSignal) =>
  getCollection('users', decodeUser, { search, page_size: 20 }, signal)
export const bindEmployee = (
  person: SsoEmployee,
  user_id: string | null,
  allow_password: boolean
) =>
  http.request('/admin/sso/binding', {
    method: 'PUT',
    body: { uid: person.uid, user_id, allow_password, expected_version: person.version },
    decode: decodeVoid
  })
