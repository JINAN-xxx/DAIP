import { http } from '../../../shared/http.ts'
import { boolean, list, object, string } from '../../../shared/validation.ts'
export interface User {
  id: string
  username: string
  display_name: string
  is_admin: boolean
  permissions?: readonly string[]
}
function parseUser(value: unknown): User {
  const user = object(value)
  return {
    id: string(user.id),
    username: string(user.username),
    display_name: user.display_name === undefined ? '' : string(user.display_name),
    is_admin: boolean(user.is_admin),
    permissions: user.permissions === undefined ? [] : list(string)(user.permissions)
  }
}
export const getCurrentUser = () =>
  http.request('/auth/me', { checkAccount: false, decode: parseUser })
export const authenticate = (username: string, password: string, signal: AbortSignal) =>
  http.request('/auth/login', {
    method: 'POST',
    body: { username, password },
    signal,
    decode: (value) => parseUser(object(value).user)
  })
export const endSession = () =>
  http.request('/auth/logout', {
    method: 'POST',
    body: {},
    decode: (_, response) => response.headers.get('X-DAIP-Logout')
  })
export const loginMode = (signal: AbortSignal) =>
  http.request('/auth/sso/options', {
    signal,
    checkAccount: false,
    decode: (v) => {
      const mode = string(object(v).mode)
      if (mode !== 'mixed' && mode !== 'local' && mode !== 'sso')
        throw new Error('登录方式配置无效')
      return mode
    }
  })
