import { boolean, list, number, object, string } from '../../../shared/validation.ts'

export interface Entity {
  id: string
  version: number
  created_at?: string | undefined
  updated_at?: string | undefined
}
export interface Page<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}
export interface AdminUser extends Entity {
  directory_managed?: boolean
  username: string
  display_name: string
  email: string
  phone: string
  department_id: string | null
  department_name: string | null
  role_ids: string[]
  role_names: string[]
  is_active: boolean
  is_admin: boolean
  remark: string
}
export interface Role extends Entity {
  code: string
  name: string
  system_key: string | null
  member_count: number
  permissions: string[]
  is_active: boolean
  remark: string
}
export interface Department extends Entity {
  directory_managed?: boolean
  parent_id: string | null
  name: string
  sort_order: number
  leader: string
  phone: string
  email: string
  is_active: boolean
}
export interface Notice extends Entity {
  title: string
  content: string
  kind: 'notice' | 'announcement'
  status: 'draft' | 'published'
  remark: string
}
export interface Permission {
  code: string
  label: string
  group: string
  section?: string | undefined
  description?: string | undefined
  module?: string | undefined
  action?: string | undefined
  kind?: string | undefined
  parent?: string | undefined
}
export interface Option {
  id: string
  name: string
}
export interface RoleOption extends Option {
  system_key: string | null
}
export interface DepartmentOption extends Option {
  parent_id: string | null
}
export interface UserOptions {
  departments: DepartmentOption[]
  roles: RoleOption[]
}
export interface Session {
  version: number
  session_id: string
  user_id: string
  username: string
  created_at: string | null
  expires_at: string
  is_current: boolean
}
export interface AdminLog {
  id: string
  kind: 'login' | 'operation'
  action: string
  action_label: string
  username: string
  resource_type: string
  resource_label: string
  resource_id: string | null
  outcome: 'success' | 'failed'
  message: string
  created_at: string
}
export type Decoder<T> = (value: unknown) => T
const optionalTime = (value: unknown): string | undefined =>
  value === undefined || value === null ? undefined : string(value)
const nullableString = (value: unknown): string | null => (value === null ? null : string(value))
function base(row: Record<string, unknown>): Entity {
  const version = number(row.version)
  if (!Number.isInteger(version) || version < 1) throw new Error('服务器返回的版本不正确')
  return {
    id: string(row.id),
    version,
    created_at: optionalTime(row.created_at),
    updated_at: optionalTime(row.updated_at)
  }
}
export function decodePage<T>(decode: Decoder<T>): Decoder<Page<T>> {
  return (value) => {
    const row = object(value)
    return {
      items: list(decode)(row.items),
      total: number(row.total),
      page: number(row.page),
      page_size: number(row.page_size)
    }
  }
}
export const decodeUser: Decoder<AdminUser> = (value) => {
  const r = object(value)
  return {
    ...base(r),
    ...(r.directory_managed === true ? { directory_managed: true } : {}),
    username: string(r.username),
    display_name: string(r.display_name),
    email: string(r.email),
    phone: string(r.phone),
    department_id: nullableString(r.department_id),
    department_name: nullableString(r.department_name ?? null),
    role_ids: list(string)(r.role_ids),
    role_names: r.role_names === undefined ? [] : list(string)(r.role_names),
    is_active: boolean(r.is_active),
    is_admin: boolean(r.is_admin),
    remark: string(r.remark)
  }
}
export const decodeRole: Decoder<Role> = (value) => {
  const r = object(value)
  return {
    ...base(r),
    code: string(r.code),
    name: string(r.name),
    system_key: r.system_key === undefined ? null : nullableString(r.system_key),
    member_count: r.member_count === undefined ? 0 : number(r.member_count),
    permissions: list(string)(r.permissions),
    is_active: boolean(r.is_active),
    remark: string(r.remark)
  }
}
export const decodeDepartment: Decoder<Department> = (value) => {
  const r = object(value)
  return {
    ...base(r),
    ...(r.directory_managed === true ? { directory_managed: true } : {}),
    parent_id: nullableString(r.parent_id),
    name: string(r.name),
    sort_order: number(r.sort_order),
    leader: string(r.leader),
    phone: string(r.phone),
    email: string(r.email),
    is_active: boolean(r.is_active)
  }
}
export const decodeNotice: Decoder<Notice> = (value) => {
  const r = object(value)
  const kind = string(r.kind),
    status = string(r.status)
  if (!['notice', 'announcement'].includes(kind) || !['draft', 'published'].includes(status))
    throw new Error('服务器返回的公告状态不正确')
  return {
    ...base(r),
    title: string(r.title),
    content: string(r.content),
    kind: kind as Notice['kind'],
    status: status as Notice['status'],
    remark: string(r.remark)
  }
}
export const decodePermission: Decoder<Permission> = (value) => {
  const r = object(value)
  return {
    code: string(r.code),
    label: string(r.label),
    group: string(r.group),
    section: r.section === undefined ? undefined : string(r.section),
    description: r.description === undefined ? undefined : string(r.description),
    module: r.module === undefined ? undefined : string(r.module),
    action: r.action === undefined ? undefined : string(r.action),
    kind: r.kind === undefined ? undefined : string(r.kind),
    parent: r.parent === undefined ? undefined : string(r.parent)
  }
}
export const decodeUserOptions: Decoder<UserOptions> = (value) => {
  const r = object(value)
  const option = (value: unknown): Option => {
    const r = object(value)
    return { id: string(r.id), name: string(r.name) }
  }
  return {
    departments: list((value): DepartmentOption => {
      const department = object(value)
      return { ...option(department), parent_id: nullableString(department.parent_id ?? null) }
    })(r.departments),
    roles: list((value): RoleOption => {
      const r = object(value)
      return {
        ...option(r),
        system_key: r.system_key === undefined ? null : nullableString(r.system_key)
      }
    })(r.roles)
  }
}
export const decodeSession: Decoder<Session> = (value) => {
  const r = object(value)
  return {
    session_id: string(r.session_id),
    version: number(r.version),
    user_id: string(r.user_id),
    username: string(r.username),
    created_at: nullableString(r.created_at),
    expires_at: string(r.expires_at),
    is_current: boolean(r.is_current)
  }
}
export const decodeLog: Decoder<AdminLog> = (value) => {
  const r = object(value),
    kind = string(r.kind),
    outcome = string(r.outcome)
  if (!['login', 'operation'].includes(kind) || !['success', 'failed'].includes(outcome))
    throw new Error('服务器返回的日志类型不正确')
  return {
    id: string(r.id),
    kind: kind as AdminLog['kind'],
    action: string(r.action),
    action_label: string(r.action_label),
    username: string(r.username),
    resource_type: string(r.resource_type),
    resource_label: string(r.resource_label),
    resource_id: nullableString(r.resource_id),
    outcome: outcome as AdminLog['outcome'],
    message: string(r.message),
    created_at: string(r.created_at)
  }
}

export type UserPayload = Omit<
  AdminUser,
  keyof Entity | 'username' | 'is_admin' | 'department_name' | 'role_names' | 'role_ids'
> & {
  role_ids?: string[]
  username?: string
  password?: string
  is_admin?: boolean
}
export type RolePayload = Omit<Role, keyof Entity | 'code' | 'system_key' | 'member_count'> & {
  code?: string
}
export type DepartmentPayload = Omit<Department, keyof Entity>
export type NoticePayload = Omit<Notice, keyof Entity>
