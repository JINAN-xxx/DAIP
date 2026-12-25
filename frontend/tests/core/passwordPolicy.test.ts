import assert from 'node:assert/strict'
import { test } from 'node:test'
import { passwordError, passwordRules } from '../../src/shared/passwordPolicy.ts'

void test('password strength rules reject missing categories, weak patterns and account names', () => {
  const rejected: [string, string][] = [
    ['short7!M', '12–1024'],
    ['silvermosaic7!', '大写'],
    ['MOSAICVELVET7!', '小写'],
    ['Mosaic!VelvetHill', '数字'],
    ['Mosaic7 VelvetHill', '特殊字符'],
    ['Welcome!Mosaic7', '常见弱密码'],
    ['P@ssw0rd!Mosaic7', '常见弱密码'],
    ['Mosaic!87654Z', '常见弱密码'],
    ['Mosaic7!aaaaZ', '常见弱密码'],
    ['Mn7!Mn7!Mn7!', '常见弱密码'],
    ['Mosaic7!memberZ', '用户名'],
    ['Mosaic7!青青青青Z', '常见弱密码']
  ]
  for (const [password, message] of rejected) {
    assert.ok(passwordError(password, 'member').includes(message))
    assert.ok(passwordRules(password, 'member').some((rule) => !rule.met))
  }
  for (const password of [' R7!m青岚落叶湖泊山谷 ', 'Quartz7!RiverTide']) {
    assert.equal(passwordError(password, 'member'), '')
    assert.ok(passwordRules(password, 'member').every((rule) => rule.met))
  }
})
void test('length validation counts Unicode code points', () => {
  const password =
    'Z7!m' + Array.from({ length: 1020 }, (_, i) => String.fromCodePoint(0x4e00 + i)).join('')
  assert.equal(passwordError(password), '')
  assert.ok(passwordError(password + '字').includes('12–1024'))
})
