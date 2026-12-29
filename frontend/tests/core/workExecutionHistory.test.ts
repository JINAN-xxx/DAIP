import assert from 'node:assert/strict'
import { test } from 'node:test'
import type { WorkMessage, WorkStep } from '../../src/modules/work/api/index.ts'
import { executionTurns, recoveredSummary } from '../../src/modules/work/executionHistory.ts'

function reply(runId: string, resumed = false, stepCount = 0) {
  return { role: 'assistant', runId, resumed, stepCount } as WorkMessage
}

function summary(runId: string, status: string, result: Record<string, unknown> = {}) {
  return { runId, kind: 'model', name: 'summary', status, result } as WorkStep
}

void test('an unloaded approval and answer stay with the original request across the page boundary', () => {
  const previous = reply('separate', false, 10)
  const question = reply('question', false, 2)
  const approval = reply('approved', true, 3)
  const final = reply('final', true, 1)
  const latest = reply('new', false, 1)
  const groups = executionTurns(
    [previous, question, approval, final, latest],
    [summary('final', 'succeeded'), summary('new', 'running')],
    'new'
  )
  assert.deepEqual([...groups.keys()], ['separate', 'final', 'new'])
  assert.equal(groups.get('final')?.stepCount, 6)
  assert.deepEqual([...(groups.get('final')?.runs.keys() ?? [])], ['question', 'approved', 'final'])
  assert.equal(groups.get('separate')?.steps.length, 0)
  assert.equal(groups.get('new')?.stepCount, 1)
})

void test('only a completed automatic summary retry resolves a limit warning', () => {
  const limit = summary('a', 'failed', { limit: 'work_summary_output_limit' })
  const retry = summary('a', 'succeeded', { summary_retry: true })
  assert.equal(recoveredSummary([limit, retry], 0), true)
  for (const next of [
    { ...retry, runId: 'b' },
    { ...retry, status: 'running' },
    { ...retry, status: 'failed' },
    { ...retry, name: 'agent' },
    { ...retry, result: {} }
  ])
    assert.equal(recoveredSummary([limit, next], 0), false)
  assert.equal(recoveredSummary([limit], 0), false)
})
