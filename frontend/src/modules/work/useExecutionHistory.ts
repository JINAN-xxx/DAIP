import { computed, onBeforeUnmount, ref, shallowRef, watch, type Ref } from 'vue'
import { getWorkSteps, type WorkStep } from './api/index.ts'
import type { ExecutionTurn } from './executionHistory.ts'

export function useExecutionHistory(
  props: { taskId: string; turn: ExecutionTurn },
  expanded: Ref<boolean>
) {
  const cached = shallowRef<WorkStep[]>([])
  const loading = ref(false)
  const failed = ref(false)
  let request: AbortController | undefined
  const steps = computed(() => {
    if (!cached.value.length) return props.turn.steps
    const ids = new Set(props.turn.steps.map((step) => step.id))
    return [...cached.value.filter((step) => !ids.has(step.id)), ...props.turn.steps]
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
      // A task refresh can move the 200-step window while this page is in flight.
      // Keep the entire suffix from which the cursor was chosen, including the overlap.
      const visible = steps.value
      const counts = new Map<string, number>()
      for (const step of visible) counts.set(step.runId, (counts.get(step.runId) ?? 0) + 1)
      // Fill the gap immediately preceding the visible steps, one page per click.
      for (const [id, total] of [...props.turn.runs].reverse()) {
        if ((counts.get(id) ?? 0) >= total) continue
        const cursor = visible.find((step) => step.runId === id)?.id
        const page = await getWorkSteps(props.taskId, id, cursor, controller.signal)
        if (controller.signal.aborted) return
        if (!page.length || page.some((step) => step.runId !== id)) {
          failed.value = true
          return
        }
        cached.value = [...page, ...visible]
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
    else if (!cached.value.length) void loadEarlier()
  })
  onBeforeUnmount(cancel)
  return { steps, loading, failed, missing, loadEarlier }
}
