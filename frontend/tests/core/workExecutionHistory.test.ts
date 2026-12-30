import assert from 'node:assert/strict'
import { test } from 'node:test'
import { createRenderer, ref, shallowReactive } from 'vue'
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

void test('refreshing the latest 200 steps while paging keeps the old turn contiguous', async (t) => {
  const all = Array.from({ length: 8 }, (_, index) => ({
    ...summary('a', 'succeeded'),
    id: 'a' + (index + 1)
  }))
  const window = (start: number) =>
    executionTurns([reply('a', false, all.length)], all.slice(start), null).get('a')!
  const props = shallowReactive({ taskId: 'task', turn: window(4) })
  const requests: string[] = []
  let finish!: (response: Response) => void
  t.mock.method(globalThis, 'fetch', (input: string) => {
    requests.push(input)
    if (requests.length === 1) return Promise.resolve(new Response('{}', { status: 503 }))
    return new Promise<Response>((resolve) => {
      finish = resolve
    })
  })
  const { useExecutionHistory } = await import('../../src/modules/work/useExecutionHistory.ts')
  let panel!: ReturnType<typeof useExecutionHistory>
  const app = createRenderer({
    patchProp() {},
    insert() {},
    remove() {},
    createElement: () => ({}),
    createText: () => ({}),
    createComment: () => ({}),
    setText() {},
    setElementText() {},
    parentNode: () => null,
    nextSibling: () => null
  }).createApp({
    setup() {
      panel = useExecutionHistory(props, ref(false))
      return () => null
    }
  })
  app.mount({})
  t.after(() => app.unmount())
  await panel.loadEarlier()
  assert.equal(panel.failed.value, true)
  const retry = panel.loadEarlier()
  props.turn = window(7)
  finish(
    Response.json(
      all.slice(0, 4).map((step) => ({
        ...step,
        run_id: step.runId,
        action_id: step.id,
        summary: '',
        details: {},
        created_at: '',
        updated_at: ''
      }))
    )
  )
  await retry
  const ids = () => panel.steps.value.map((step) => step.id)
  assert.deepEqual(
    ids(),
    all.map((step) => step.id)
  )
  props.turn = window(8)
  assert.deepEqual(
    ids(),
    all.map((step) => step.id)
  )
  assert.equal(panel.failed.value, false)
  assert.equal(panel.missing.value, false)
  await panel.loadEarlier()
  assert.deepEqual(requests, Array(2).fill('/api/work/tasks/task/runs/a/steps?before=a5'))
})
