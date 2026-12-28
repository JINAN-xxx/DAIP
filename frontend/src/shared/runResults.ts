import { inject, onBeforeUnmount, provide, shallowRef, watch, watchEffect } from 'vue'
import type { InjectionKey } from 'vue'
import { waitForBackgroundObservation } from './backgroundObservation.ts'
import { decodeVoid, http, RequestScope } from './http.ts'
import type { ContextTicket } from './http.ts'
import { list, object, string } from './validation.ts'

const resultModules = ['chat', 'work'] as const
const MAX_DISPLAYED_RUNS = 1000
type ResultModule = (typeof resultModules)[number]
type ResultReference = { resourceId: string; runId: string }
type UnreadResults = Record<ResultModule, ResultReference[]>

function emptyResults(): UnreadResults {
  return { chat: [], work: [] }
}

const decodeReferences = list((value): ResultReference => {
  const row = object(value)
  return { resourceId: string(row.resource_id), runId: string(row.run_id) }
})

function loadResults(signal: AbortSignal) {
  return http.request('/runs/unread', {
    signal,
    decode(value): UnreadResults {
      const row = object(value)
      return { chat: decodeReferences(row.chat), work: decodeReferences(row.work) }
    }
  })
}

function createRunResults(ownerId: () => string | null) {
  const scope = new RequestScope()
  const visible = shallowRef(!document.hidden)
  const results = shallowRef(emptyResults())
  const displayed = new Set<string>()
  let pending = new Set<string>()
  let revision = 0

  async function observe(ticket: ContextTicket): Promise<void> {
    while (ticket.isCurrent()) {
      if (document.hidden) {
        await waitForBackgroundObservation(ticket.signal)
        if (!ticket.isCurrent()) return
      }
      try {
        const before = revision
        const value = await loadResults(ticket.signal)
        if (ticket.isCurrent() && before === revision) {
          results.value = value
          for (const module of resultModules) void acknowledgeDisplayed(module)
        }
      } catch {
        // Keep the last successful badge state until a later refresh succeeds.
      }
      await waitForBackgroundObservation(ticket.signal, 4000)
    }
  }

  watch(
    ownerId,
    (owner) => {
      const ticket = scope.replace()
      results.value = emptyResults()
      displayed.clear()
      pending = new Set()
      revision++
      if (owner) void observe(ticket).catch(() => undefined)
    },
    { immediate: true, flush: 'sync' }
  )

  const visibility = () => {
    visible.value = !document.hidden
  }
  document.addEventListener('visibilitychange', visibility)
  onBeforeUnmount(() => {
    document.removeEventListener('visibilitychange', visibility)
    scope.dispose()
  })

  function hasUnread(module: ResultModule, resourceId?: string): boolean {
    return results.value[module].some(
      (item) => (!resourceId || item.resourceId === resourceId) && !displayed.has(item.runId)
    )
  }

  function markDisplayed(module: ResultModule, resourceId: string, runIds: string[]): void {
    if (!visible.value || !ownerId() || !resourceId || !runIds.length) return
    for (const id of runIds) displayed.add(id)
    // A user can see a result and leave before the next unread poll completes.
    while (displayed.size > MAX_DISPLAYED_RUNS) {
      displayed.delete(displayed.values().next().value!)
    }
    void acknowledgeDisplayed(module)
  }

  async function acknowledgeDisplayed(module: ResultModule): Promise<void> {
    const inFlight = pending
    const ids = results.value[module]
      .filter((item) => displayed.has(item.runId) && !inFlight.has(item.runId))
      .map((item) => item.runId)
    if (!ids.length) return

    const ticket = scope.current()
    for (const id of ids) inFlight.add(id)
    try {
      for (let index = 0; index < ids.length; index += 100) {
        const batch = ids.slice(index, index + 100)
        const marked = new Set(batch)
        await http.request('/runs/unread/read', {
          method: 'POST',
          body: { run_ids: batch },
          signal: ticket.signal,
          decode: decodeVoid
        })
        if (!ticket.isCurrent()) return
        revision++
        results.value = {
          ...results.value,
          [module]: results.value[module].filter((item) => !marked.has(item.runId))
        }
      }
    } catch {
      // A later successful poll can retry acknowledgement.
    } finally {
      for (const id of ids) inFlight.delete(id)
    }
  }

  return { hasUnread, markDisplayed }
}

type RunResults = ReturnType<typeof createRunResults>
const runResultsKey: InjectionKey<RunResults> = Symbol('run results')

export function provideRunResults(ownerId: () => string | null): void {
  provide(runResultsKey, createRunResults(ownerId))
}

export function useRunResults(): RunResults {
  return inject(runResultsKey, { hasUnread: () => false, markDisplayed: () => {} })
}

export function useReadDisplayedResults(
  module: ResultModule,
  getDisplayed: () => { resourceId: string; runIds: string[] }
): void {
  const results = useRunResults()
  watchEffect(
    () => {
      const { resourceId, runIds } = getDisplayed()
      results.markDisplayed(module, resourceId, runIds)
    },
    { flush: 'post' }
  )
}
