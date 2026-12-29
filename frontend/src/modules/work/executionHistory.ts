import type { WorkMessage, WorkStep } from './api/index.ts'

export interface ExecutionTurn {
  runs: Map<string, number>
  steps: WorkStep[]
  stepCount: number
  toolCount: number
}

// Only an explicit continuation joins two runs. Two independent user messages
// can be adjacent to a failed run, and a clarification can have its own user row.
export function executionTurns(messages: WorkMessage[], steps: WorkStep[], current: string | null) {
  const parent = new Map<string, string>()
  const groups = new Map<string, ExecutionTurn>()
  const byRun = new Map<string, WorkStep[]>()
  for (const step of steps) {
    const next = step.result?.resume_run_id
    if ((step.kind === 'approval' || step.kind === 'question') && typeof next === 'string')
      parent.set(next, step.runId)
    const list = byRun.get(step.runId) ?? []
    list.push(step)
    byRun.set(step.runId, list)
  }
  let previous: string | undefined
  function add(run: string, message?: WorkMessage) {
    const source = parent.get(run) ?? (message?.resumed ? previous : undefined)
    const turn = source && groups.get(source)
    const group: ExecutionTurn = turn || { runs: new Map(), steps: [], stepCount: 0, toolCount: 0 }
    if (source) groups.delete(source)
    // The beginning of a linked chain may precede the visible messages.
    const chain = [run]
    const seen = new Set([run])
    let id = source
    while (id && !group.runs.has(id) && !seen.has(id)) {
      chain.push(id)
      seen.add(id)
      id = parent.get(id)
    }
    for (const key of chain.reverse()) {
      const batch = byRun.get(key) ?? []
      const size = Math.max(batch.length, key === run ? (message?.stepCount ?? 0) : 0)
      const tools = batch.filter((step) => step.kind === 'tool').length
      group.runs.set(key, size)
      group.steps.push(...batch)
      group.stepCount += size
      group.toolCount += Math.max(tools, key === run ? (message?.toolCount ?? 0) : 0)
    }
    groups.set(run, group)
    previous = run
  }
  for (const message of messages) {
    if (message.role === 'assistant' && message.runId) add(message.runId, message)
  }
  if (current && !groups.has(current)) add(current)
  return groups
}

export function recoveredSummary(steps: WorkStep[], index: number): boolean {
  const first = steps[index],
    retry = steps[index + 1]
  if (
    !first ||
    !retry ||
    first.kind !== 'model' ||
    first.name !== 'summary' ||
    first.status !== 'failed' ||
    retry.runId !== first.runId ||
    retry.kind !== 'model' ||
    retry.name !== 'summary' ||
    retry.status !== 'succeeded'
  )
    return false
  // Before retry metadata was introduced, only this specific failure retried inline.
  return (
    retry.result?.summary_retry === true ||
    (!first.result?.limit && first.summary === '历史摘要达到输出上限，原文已保留')
  )
}
