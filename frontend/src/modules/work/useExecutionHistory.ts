import { computed, onBeforeUnmount, ref, shallowRef, watch, type Ref } from 'vue'
import { getWorkSteps, type WorkStep } from './api/index.ts'
import type { ExecutionTurn } from './executionHistory.ts'

export function useExecutionHistory(
  props: { taskId: string; turn: ExecutionTurn },
  expanded: Ref<boolean>
) {
  const older = shallowRef<WorkStep[]>([])
  const loading = ref(false)
  const failed = ref(false)
  let request: AbortController | undefined
  const steps = computed(() => {
    if (!older.value.length) return props.turn.steps
    const ids = new Set(props.turn.steps.map((step) => step.id))
    return [...older.value.filter((step) => !ids.has(step.id)), ...props.turn.steps]
  })
  const missing = computed(() => props.turn.stepCount > steps.value.length)
  function cancel() {
    request?.abort()
    request = undefined
    loading.value = false
  }
  async function loadEarlier() {
    if (loading.value || !missing.value) return
    const controller = new AbortController()
    request = controller
    loading.value = true
    failed.value = false
    try {
      const counts = new Map<string, number>()
      for (const step of steps.value) counts.set(step.runId, (counts.get(step.runId) ?? 0) + 1)
      // Fill the gap immediately preceding the visible steps, one page per click.
      for (const [id, total] of [...props.turn.runs].reverse()) {
        if ((counts.get(id) ?? 0) >= total) continue
        const cursor = steps.value.find((step) => step.runId === id)?.id
        const page = await getWorkSteps(props.taskId, id, cursor, controller.signal)
        if (controller.signal.aborted) return
        if (!page.length || page.some((step) => step.runId !== id)) {
          failed.value = true
          return
        }
        older.value = [...page, ...older.value]
        return
      }
    } catch {
      if (!controller.signal.aborted) failed.value = true
    } finally {
      if (request === controller) {
        request = undefined
        loading.value = false
      }
    }
  }
  watch(expanded, (open) => {
    if (!open) cancel()
    else if (!older.value.length) void loadEarlier()
  })
  onBeforeUnmount(cancel)
  return { steps, loading, failed, missing, loadEarlier }
}
