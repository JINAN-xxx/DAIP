<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Button as AButton, Progress as AProgress, Spin as ASpin } from 'ant-design-vue'
import { DownOutlined, ExclamationCircleOutlined, LoadingOutlined } from '@ant-design/icons-vue'
import { RequestScope, errorMessage, isAborted } from '../../../shared/http.ts'
import { canUseCapability } from '../../identity/public.ts'
import { listDocuments } from '../api/index.ts'
import type { KnowledgeDocument, KnowledgeJob } from '../api/index.ts'
import { jobFinished } from '../composables/useKnowledgeJobObservation.ts'
import { jobStatus } from '../presentation.ts'

const props = defineProps<{
  jobs: KnowledgeJob[]
  documents: KnowledgeDocument[]
  busy: boolean
  canRetry: boolean
}>()
const emit = defineEmits<{ cancel: [job: KnowledgeJob]; retry: [document: KnowledgeDocument] }>()
const needsAttention = (job: KnowledgeJob) =>
  ['partial', 'failed', 'interrupted'].includes(job.status)
const current = computed(() => {
  const active = props.jobs.find((job) => !jobFinished(job))
  if (active) return active

  const latest = props.jobs[0]
  // A retry replaces one document's result without dismissing the rest of the import batch.
  const batchIndex = props.jobs.findIndex((job) => job.operation === 'import')
  const batch = props.jobs[batchIndex]
  if (batchIndex > 0 && batch && needsAttention(batch)) {
    const batchDocuments = new Set(batch.document_results.map((item) => item.document_id))
    const later = props.jobs.slice(0, batchIndex)
    if (
      later.every(
        (job) =>
          job.operation === 'rechunk' &&
          job.document_results.length > 0 &&
          job.document_results.every((item) => batchDocuments.has(item.document_id))
      )
    ) {
      return batch
    }
  }
  return latest && needsAttention(latest) ? latest : undefined
})

const resultsOpen = ref(false)
const documentsLoading = ref(false)
const documentsError = ref('')
const extraDocuments = ref<KnowledgeDocument[]>([])
const documentRequest = new RequestScope()
const documentsById = computed(
  () => new Map([...extraDocuments.value, ...props.documents].map((doc) => [doc.id, doc]))
)
const recoveryResults = computed(() => {
  const results = new Map<string, KnowledgeJob['document_results'][number]>()
  const selected = current.value
  if (!selected) return results
  for (const job of props.jobs) {
    if (job.id === selected.id) break
    for (const result of job.document_results) {
      if (!results.has(result.document_id)) results.set(result.document_id, result)
    }
  }
  return results
})
const failed = computed(() => !!current.value && needsAttention(current.value))
const failedDocuments = computed(() => {
  const job = current.value
  if (!job || !failed.value) return []
  return job.document_results.flatMap((result) => {
    const document = documentsById.value.get(result.document_id)
    const sameTask = document?.job_id === job.id
    const error = result.error ?? (sameTask ? document.error : null)
    if (!error && result.status !== 'failed' && !(sameTask && document.status === 'failed'))
      return []
    const recovery = recoveryResults.value.get(result.document_id)
    return [
      {
        ...result,
        document,
        recovered: recovery?.status === 'ready',
        error: recovery?.error ?? error ?? job.error
      }
    ]
  })
})
const failures = computed(() => failedDocuments.value.filter((item) => !item.recovered))
const recovered = computed(() => failedDocuments.value.length - failures.value.length)
const failureCount = computed(() =>
  Math.max(0, (current.value?.failed_documents ?? 0) - recovered.value, failures.value.length)
)
const showSummary = computed(
  () => !!current.value && !(recovered.value > 0 && failureCount.value === 0)
)

async function loadMissingDocuments(): Promise<void> {
  const job = current.value
  if (!job || failures.value.every((result) => result.document)) return
  const request = documentRequest.replace()
  documentsLoading.value = true
  documentsError.value = ''
  try {
    const wanted = new Set(failures.value.map((result) => result.document_id))
    const page = await listDocuments(job.base_id, request.signal)
    if (request.isCurrent()) extraDocuments.value = page.items.filter((doc) => wanted.has(doc.id))
  } catch (reason) {
    if (request.isCurrent() && !isAborted(reason)) documentsError.value = errorMessage(reason)
  } finally {
    if (request.isCurrent()) documentsLoading.value = false
  }
}
function toggleResults(): void {
  resultsOpen.value = !resultsOpen.value
  if (resultsOpen.value) void loadMissingDocuments()
}
watch(
  () => current.value?.id,
  () => {
    documentRequest.replace()
    resultsOpen.value = false
    extraDocuments.value = []
    documentsLoading.value = false
    documentsError.value = ''
  }
)
onBeforeUnmount(() => documentRequest.dispose())

const operations = {
  import: '导入文档',
  rechunk: '重新切片',
  rebuild: '重建索引',
  delete_document: '删除文档',
  delete_folder: '删除文件夹',
  delete_base: '删除知识库',
  gc: '清理索引'
}
</script>

<template>
  <section v-if="current && showSummary" class="knowledge-jobs" aria-label="当前索引任务">
    <div class="knowledge-job__heading">
      <div class="knowledge-job__status" role="status">
        <ExclamationCircleOutlined
          v-if="failed"
          class="knowledge-job__warning"
          aria-hidden="true"
        />
        <LoadingOutlined v-else spin aria-hidden="true" />
        <strong>{{
          failed && current.operation === 'import' ? '导入结果' : operations[current.operation]
        }}</strong>
        <span>{{ jobStatus(current.status) }}</span>
        <span v-if="!failed && current.total_documents > 0" class="knowledge-job__count">
          {{ current.completed_documents }}/{{ current.total_documents }} 个文档
          <template v-if="current.failed_documents">
            · {{ current.failed_documents }} 个失败</template
          >
        </span>
      </div>
      <a-progress
        v-if="!failed && current.total_documents > 0"
        class="knowledge-job__progress"
        size="small"
        :show-info="false"
        :percent="
          Math.min(100, Math.round((current.completed_documents / current.total_documents) * 100))
        "
      />
      <div v-if="failed && current.total_documents > 0" class="knowledge-job__outcome">
        <span class="knowledge-job__success"
          >{{ current.completed_documents + recovered }} 份成功</span
        >
        <button
          v-if="failures.length"
          class="knowledge-job__failure-toggle"
          type="button"
          :aria-label="'查看失败文档（' + failureCount + '）'"
          :aria-expanded="resultsOpen"
          aria-controls="knowledge-job-results"
          @click="toggleResults"
        >
          {{ failureCount }} 份失败 <DownOutlined aria-hidden="true" />
        </button>
        <span v-else-if="failureCount" class="knowledge-job__warning"
          >{{ failureCount }} 份失败</span
        >
      </div>
      <a-button
        v-if="current.cancel_allowed && canUseCapability('knowledge', 'import')"
        class="knowledge-job__cancel"
        type="link"
        size="small"
        :disabled="busy"
        @click="emit('cancel', current)"
        >取消任务</a-button
      >
    </div>
    <p v-if="failed && current.error" class="knowledge-job__error">{{ current.error.message }}</p>
    <div
      v-if="failed && failures.length"
      v-show="resultsOpen"
      id="knowledge-job-results"
      class="knowledge-job__results"
    >
      <a-spin v-if="documentsLoading" size="small" aria-label="正在加载失败资料" />
      <div v-if="documentsError" class="knowledge-job__error" role="alert">
        {{ documentsError }}
        <a-button size="small" type="link" @click="loadMissingDocuments">重新读取</a-button>
      </div>
      <ul>
        <li v-for="result in failures" :key="result.document_id" class="knowledge-job__result">
          <div>
            <strong>{{ result.document?.file_name ?? '资料详情暂不可用' }}</strong>
            <p>{{ result.error?.message || jobStatus(result.status) }}</p>
          </div>
          <a-button
            v-if="
              canRetry &&
              result.document?.status === 'failed' &&
              canUseCapability('knowledge', 'import')
            "
            size="small"
            type="link"
            :disabled="busy"
            :aria-label="'重试处理：' + result.document.file_name"
            @click="emit('retry', result.document)"
            >重试处理</a-button
          >
        </li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
.knowledge-jobs {
  margin-bottom: 16px;
  padding: 10px 14px;
  border: 1px solid var(--workspace-border);
  border-radius: var(--workspace-radius-panel);
  background: var(--bg-container);
  color: var(--color-text-secondary);
  font-size: 13px;
}
.knowledge-job__heading,
.knowledge-job__status,
.knowledge-job__outcome {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 10px;
}
.knowledge-job__heading strong,
.knowledge-job__result strong {
  color: var(--color-text);
  font-weight: 500;
}
.knowledge-job__status :deep(.anticon-loading) {
  color: var(--main-color);
}
.knowledge-job__progress {
  flex: 0 1 160px;
  margin: 0 0 0 auto;
}
.knowledge-job__outcome,
.knowledge-job__cancel {
  margin-left: auto;
}
.knowledge-job__success {
  color: var(--color-success-700);
}
.knowledge-job__warning,
.knowledge-job__error,
.knowledge-job__failure-toggle {
  color: var(--color-error);
}
.knowledge-job__failure-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 27px;
  padding: 3px 8px;
  border: 0;
  border-radius: 6px;
  background: var(--color-error-50);
  color: var(--color-error-700);
  font: inherit;
  cursor: pointer;
}
.knowledge-job__failure-toggle:hover {
  background: color-mix(in srgb, var(--color-error-50), var(--color-error-500) 9%);
}
.knowledge-job__failure-toggle[aria-expanded='true'] :deep(.anticon) {
  transform: rotate(180deg);
}
.knowledge-job__error,
.knowledge-job__results {
  margin: 6px 0 0;
  overflow-wrap: anywhere;
}
.knowledge-job__results ul {
  list-style: none;
  margin: 0;
  padding: 0;
}
.knowledge-job__result {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 8px;
  padding: 8px 0 0;
  margin-top: 8px;
  border-top: 1px solid var(--workspace-border);
}
.knowledge-job__result p {
  margin: 2px 0 0;
  color: var(--color-text-secondary);
}
</style>
