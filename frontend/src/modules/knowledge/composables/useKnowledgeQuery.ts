import { createRequestId } from '../../../shared/requestId.ts'
import { onBeforeUnmount, ref } from 'vue'
import type { Ref } from 'vue'
import { isDefiniteRejection, errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import { object, string } from '../../../shared/validation.ts'
import { identity } from '../../identity/public.ts'
import * as api from '../api/index.ts'
import { projectPreparation } from '../preparation.ts'
import type {
  KnowledgeBase,
  KnowledgeHit,
  KnowledgePreparation,
  RetrievalDiagnostics
} from '../api/index.ts'
import { useGraphQuery } from './useGraphQuery.ts'
import type { GraphSource } from '../api/graph.ts'

export type RetrievalPath = 'vector' | 'graph' | 'mixed'

export interface MixedPassage {
  chunk_id: string
  document_id: string
  file_id: string
  source_id: string
  knowledge_base_id: string
  index_revision: string
  title: string
  content: string
  origin: 'vector' | 'graph' | 'both'
}

export interface MixedResult {
  passages: MixedPassage[]
  diagnostics: RetrievalDiagnostics | null
  graph_diagnostics: RetrievalDiagnostics | null
}

interface QueryIntent {
  baseId: string
  query: string
  client_request_id: string
}

export function useKnowledgeQuery(
  baseId: Readonly<Ref<string>>,
  selected: Readonly<Ref<KnowledgeBase | null>>
) {
  const graphQuery = useGraphQuery(baseId)
  const graphTarget = ref(false)
  const retrieval = ref<RetrievalPath>('vector')
  const mixedResult = ref<MixedResult | null>(null)
  const mixedBusy = ref(false)
  const mixedError = ref('')
  const mixedScope = new RequestScope()
  const selectionScope = new RequestScope()
  async function submitSelectedQuery(
    text: string,
    target: RetrievalPath = 'vector'
  ): Promise<void> {
    if (target === 'graph') {
      if (queryBusy.value || queryRecoverable.value) return
      selectionScope.replace()
      mixedScope.replace()
      mixedResult.value = null
      retrieval.value = 'graph'
      graphTarget.value = true
      await graphQuery.submit(text, 'hybrid')
    } else if (target === 'mixed') {
      if (queryBusy.value || queryRecoverable.value) return
      if (graphQuery.busy.value || graphQuery.recoverable.value) return
      const ticket = selectionScope.replace()
      const id = baseId.value
      retrieval.value = 'mixed'
      graphTarget.value = false
      mixedResult.value = null
      mixedError.value = ''
      mixedBusy.value = true
      graphQuery.clear()
      const [kbDone, graphDone] = await Promise.all([
        submitQuery(text),
        graphQuery.submit(text, 'hybrid')
      ])
      if (!ticket.isCurrent() || id !== baseId.value) return
      mixedBusy.value = false
      if (kbDone || graphDone) buildMixedResult()
      else mixedError.value = queryError.value || graphQuery.error.value || '检索未完成'
    } else {
      if (graphQuery.busy.value || graphQuery.recoverable.value) return
      selectionScope.replace()
      mixedScope.replace()
      mixedResult.value = null
      retrieval.value = 'vector'
      graphTarget.value = false
      graphQuery.clear()
      await submitQuery(text)
    }
  }
  function buildMixedResult(): void {
    const kbItems = queryResult.value?.items ?? []
    const graphSources = graphQuery.result.value?.sources ?? []
    const passages: MixedPassage[] = []
    const seen = new Map<string, number>()
    for (const item of kbItems) {
      const index = passages.length
      seen.set(item.chunk_id, index)
      passages.push({
        chunk_id: item.chunk_id,
        document_id: item.document_id,
        file_id: item.file_id,
        source_id: item.source_id,
        knowledge_base_id: item.knowledge_base_id,
        index_revision: item.index_revision,
        title: item.title,
        content: item.content,
        origin: 'vector'
      })
    }
    for (const source of graphSources as GraphSource[]) {
      const existing = seen.get(source.chunk_id)
      if (existing !== undefined) {
        passages[existing] = { ...passages[existing]!, origin: 'both' }
        continue
      }
      seen.set(source.chunk_id, passages.length)
      passages.push({
        chunk_id: source.chunk_id,
        document_id: source.document_id,
        file_id: source.file_id,
        source_id: source.document_id,
        knowledge_base_id: baseId.value,
        index_revision: '',
        title: '图谱来源',
        content: source.content,
        origin: 'graph'
      })
    }
    mixedResult.value = {
      passages,
      diagnostics: queryResult.value?.diagnostics ?? null,
      graph_diagnostics: graphQuery.result.value?.diagnostics ?? null
    }
  }
  function selectRetrieval(path: RetrievalPath): void {
    if (mixedBusy.value || queryBusy.value) return
    retrieval.value = path
  }
  async function restoreSelectedQuery(id: string): Promise<void> {
    if (id !== baseId.value) return
    const ticket = selectionScope.replace()
    mixedScope.replace()
    mixedResult.value = null
    mixedBusy.value = false
    mixedError.value = ''
    graphTarget.value = graphQuery.hasSaved()
    const restored = await graphQuery.restore()
    if (!ticket.isCurrent() || id !== baseId.value) return
    graphTarget.value = restored
    retrieval.value = restored ? 'graph' : 'vector'
    if (!graphTarget.value) await restoreQuery(id)
  }
  const queryBusy = ref(false),
    queryRecoverable = ref(false),
    queryError = ref('')
  const queryResult = ref<{
    items: KnowledgeHit[]
    diagnostics?: RetrievalDiagnostics | null
  } | null>(null),
    preparation = ref<KnowledgePreparation | null>(null),
    elapsed = ref(0)
  const queryScope = new RequestScope()
  let queryIntent: QueryIntent | null = null
  let observationId: string | null = null
  const queryStorage = (id: string) => `daip:knowledge-query:${identity.value?.id ?? ''}:${id}`
  const requestStorage = (id: string) => `${queryStorage(id)}:request`
  function storeIntent(id: string): void {
    try {
      sessionStorage.setItem(requestStorage(id), JSON.stringify(queryIntent))
    } catch {
      /* The current page still retains the request key. */
    }
  }
  function storePreparation(value: KnowledgePreparation, id: string): void {
    observationId = value.id
    try {
      sessionStorage.setItem(queryStorage(id), value.id)
      sessionStorage.removeItem(requestStorage(id))
    } catch {
      /* The current page still retains the preparation ID. */
    }
  }
  async function followPreparation(initial: KnowledgePreparation, id: string): Promise<void> {
    const ticket = queryScope.replace(),
      started = performance.now()
    queryBusy.value = !api.preparationFinished(initial)
    queryRecoverable.value = false
    queryError.value = ''
    try {
      const final = await api.observePreparation(
        initial,
        (value) => {
          if (!ticket.isCurrent() || id !== baseId.value) return
          preparation.value = projectPreparation(preparation.value, value)
          storePreparation(preparation.value, id)
          return preparation.value
        },
        ticket.signal
      )
      if (!ticket.isCurrent() || id !== baseId.value) return
      elapsed.value = Math.round(performance.now() - started)
      if (final.status === 'completed')
        queryResult.value = { items: final.hits, diagnostics: final.diagnostics ?? null }
      else
        queryError.value =
          final.error?.message ?? (final.status === 'cancelled' ? '检索已取消' : '检索未完成')
      queryBusy.value = false
      queryIntent = null
    } catch (error) {
      if (ticket.isCurrent() && !isAborted(error)) {
        queryError.value = errorMessage(error)
        queryRecoverable.value = true
      }
    }
  }
  async function submitQuery(text: string, confirming = false, useGraph = false): Promise<boolean> {
    if (queryBusy.value || queryRecoverable.value || !selected.value || !text.trim()) return false
    const id = baseId.value,
      ticket = queryScope.replace()
    if (!queryIntent || queryIntent.baseId !== id || queryIntent.query !== text)
      queryIntent = { baseId: id, query: text, client_request_id: createRequestId() }
    queryBusy.value = true
    queryError.value = ''
    queryResult.value = null
    preparation.value = null
    observationId = null
    storeIntent(id)
    try {
      const initial = await api.queryBase(
        id,
        {
          query: queryIntent.query,
          top_k: 8,
          similarity_threshold: 0,
          use_graph: useGraph,
          client_request_id: queryIntent.client_request_id
        },
        ticket.signal
      )
      if (!ticket.isCurrent() || id !== baseId.value) return false
      preparation.value = initial
      storePreparation(initial, id)
      await followPreparation(initial, id)
      return queryResult.value != null
    } catch (error) {
      if (ticket.isCurrent() && !isAborted(error)) {
        queryError.value = errorMessage(error)
        queryBusy.value = false
        queryRecoverable.value = confirming || !isDefiniteRejection(error)
        if (!queryRecoverable.value) {
          queryIntent = null
          try {
            sessionStorage.removeItem(requestStorage(id))
          } catch {
            /* Optional persistence. */
          }
        }
      }
      return false
    }
  }
  async function recoverQuery(): Promise<void> {
    if (queryBusy.value && !queryRecoverable.value) return
    const id = baseId.value,
      ticket = queryScope.replace()
    queryRecoverable.value = false
    try {
      const knownId = preparation.value?.id ?? observationId
      if (knownId) {
        queryBusy.value = true
        const value = await api.getPreparation(knownId, ticket.signal)
        if (ticket.isCurrent() && id === baseId.value) await followPreparation(value, id)
      } else if (queryIntent) {
        queryRecoverable.value = false
        queryBusy.value = false
        await submitQuery(queryIntent.query, true)
      }
    } catch (error) {
      if (ticket.isCurrent() && !isAborted(error)) {
        queryError.value = errorMessage(error)
        queryRecoverable.value = true
      }
    }
  }
  async function stopQuery(): Promise<void> {
    const knownId = preparation.value?.id ?? observationId
    if (!knownId) return
    const id = baseId.value,
      ticket = queryScope.replace()
    queryBusy.value = true
    queryError.value = ''
    try {
      const value = await api.cancelPreparation(knownId, ticket.signal)
      if (ticket.isCurrent() && id === baseId.value) await followPreparation(value, id)
    } catch (error) {
      if (ticket.isCurrent() && !isAborted(error)) {
        queryError.value = errorMessage(error)
        queryRecoverable.value = true
      }
    }
  }
  function clearQuery(): void {
    if (queryBusy.value || queryRecoverable.value || mixedBusy.value) return
    queryScope.replace()
    mixedScope.replace()
    mixedResult.value = null
    mixedError.value = ''
    queryError.value = ''
    queryResult.value = null
    preparation.value = null
    elapsed.value = 0
    queryIntent = null
    observationId = null
    try {
      sessionStorage.removeItem(queryStorage(baseId.value))
      sessionStorage.removeItem(requestStorage(baseId.value))
    } catch {
      /* Optional browser persistence. */
    }
  }
  function resetQuery(): void {
    selectionScope.replace()
    graphQuery.reset()
    graphTarget.value = false
    mixedScope.replace()
    mixedResult.value = null
    mixedBusy.value = false
    mixedError.value = ''
    retrieval.value = 'vector'
    queryScope.replace()
    queryBusy.value = false
    queryRecoverable.value = false
    queryError.value = ''
    queryResult.value = null
    preparation.value = null
    elapsed.value = 0
    queryIntent = null
    observationId = null
  }
  async function restoreQuery(id: string): Promise<void> {
    const ticket = queryScope.replace()
    let request: string | null = null,
      preparationId: string | null = null
    try {
      request = sessionStorage.getItem(requestStorage(id))
      preparationId = sessionStorage.getItem(queryStorage(id))
    } catch {
      /* Optional browser persistence. */
    }
    if (request) {
      try {
        const data = object(JSON.parse(request) as unknown)
        const query = string(data.query),
          key = string(data.client_request_id)
        if (!query.trim() || query.length > 8000 || !key) throw new Error('Invalid saved query')
        queryIntent = { baseId: id, query, client_request_id: key }
        queryRecoverable.value = true
        queryError.value = '上次检索接纳结果待确认，请恢复查看'
      } catch {
        queryError.value = '无法恢复上次检索，请重新输入问题'
        try {
          sessionStorage.removeItem(requestStorage(id))
        } catch {
          /* Optional persistence. */
        }
      }
      return
    }
    if (!preparationId) return
    observationId = preparationId
    queryBusy.value = true
    try {
      const value = await api.getPreparation(preparationId, ticket.signal)
      if (!ticket.isCurrent() || id !== baseId.value) return
      preparation.value = value
      await followPreparation(value, id)
    } catch (error) {
      if (ticket.isCurrent() && !isAborted(error)) {
        queryError.value = errorMessage(error)
        queryBusy.value = false
        queryRecoverable.value = !isDefiniteRejection(error)
      }
    }
  }
  onBeforeUnmount(() => {
    selectionScope.dispose()
    queryScope.dispose()
    mixedScope.dispose()
  })
  return {
    graphQuery,
    graphTarget,
    retrieval,
    mixedResult,
    mixedBusy,
    mixedError,
    selectRetrieval,
    submitSelectedQuery,
    restoreSelectedQuery,
    queryBusy,
    queryRecoverable,
    queryError,
    queryResult,
    preparation,
    elapsed,
    submitQuery,
    recoverQuery,
    stopQuery,
    clearQuery,
    resetQuery,
    restoreQuery
  }
}