export const MIN_PASSWORD_LENGTH = 12
export const MAX_PASSWORD_LENGTH = 1024

const commonWeakFragments = [
  'password',
  'passwd',
  'passw0rd',
  'pssw0rd',
  'pssword',
  'p4ssw0rd',
  'qazwsx',
  'qwerty',
  'letmein',
  'welcome',
  'changeme',
  'iloveyou',
  'admin123',
  'abc123',
  '123456',
  'monkey',
  'dragon',
  'secret123',
  'test123',
  'login123',
  'default123'
]
const sequenceRows = [
  '0123456789',
  'abcdefghijklmnopqrstuvwxyz',
  'qwertyuiop',
  'asdfghjkl',
  'zxcvbnm'
]
const sequences = sequenceRows.flatMap((sequence) =>
  [sequence, [...sequence].reverse().join('')].flatMap((row) =>
    Array.from({ length: row.length - 4 }, (_, index) => row.slice(index, index + 5))
  )
)

function normalized(value: string): string {
  return value.toLowerCase().replace(/[^a-z0-9]/g, '')
}

function hasGuessablePattern(password: string, username: string): boolean {
  const value = normalized(password)
  const account = normalized(username)
  return (
    (account.length >= 4 && value.includes(account)) ||
    commonWeakFragments.some((fragment) => value.includes(fragment)) ||
    sequences.some((sequence) => value.includes(sequence)) ||
    [value, password.toLowerCase()].some((candidate) => /(.)\1{3,}|(.{2,4})\2{2,}/u.test(candidate))
  )
}

export interface PasswordRule {
  label: string
  met: boolean
  message: string
}

export function passwordRules(password: string, username = ''): PasswordRule[] {
  const length = [...password].length
  return [
    {
      label: '12–1024 个字符',
      met: length >= MIN_PASSWORD_LENGTH && length <= MAX_PASSWORD_LENGTH,
      message: '新密码需要 12–1024 个字符'
    },
    { label: '大写英文字母', met: /[A-Z]/.test(password), message: '密码缺少大写英文字母' },
    { label: '小写英文字母', met: /[a-z]/.test(password), message: '密码缺少小写英文字母' },
    { label: '数字', met: /[0-9]/.test(password), message: '密码缺少数字' },
    {
      label: '特殊字符（如 !、@、#）',
      met: /[\x21-\x2f\x3a-\x40\x5b-\x60\x7b-\x7e]/.test(password),
      message: '密码缺少特殊字符'
    },
    {
      label: '避免常见弱密码、连续或重复字符及用户名',
      met: password !== '' && !hasGuessablePattern(password, username),
      message: '请避免常见弱密码、连续或重复字符及用户名'
    }
  ]
}

export function passwordError(password: string, username = ''): string {
  return passwordRules(password, username).find((rule) => !rule.met)?.message ?? ''
}
