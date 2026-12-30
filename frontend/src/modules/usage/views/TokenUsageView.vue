<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import {
  Alert as AAlert,
  Button as AButton,
  Pagination as APagination,
  Select as ASelect,
  Tag as ATag
} from 'ant-design-vue'
import WorkspaceState from '../../../shared/components/WorkspaceState.vue'
import ResourceTable from '../../../shared/components/ResourceTable.vue'
import RefreshButton from '../../../shared/components/RefreshButton.vue'
import { identity, hasAnyPermission } from '../../identity/public.ts'
import { errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import { getUsage } from '../api/index.ts'
import type { UsageSummary } from '../api/index.ts'
import { InvocationTraceDialog, acceptedAge } from '../../billing/public.ts'
import UsageMetrics from '../components/UsageMetrics.vue'
import TokenTrend from '../components/TokenTrend.vue'
const props = defineProps<{ accountId?: string | undefined; accountName?: string | undefined }>()
const canWrite = computed(() => hasAnyPermission(identity.value, 'ai:credits:reconcile'))
const summary = ref<UsageSummary | null>(null),
  error = ref(''),
  loading = ref(false),
  page = ref(1)
const source = ref(''),
  status = ref('')
const scope = new RequestScope()
const selectedRun = ref<string | null>(null),
  reconcileOnOpen = ref(false)
const sourceNames: Record<string, string> = {
  chat: '对话',
  chat_summary: '会话摘要',
  agent_summary: '助手摘要',
  connection_test: '模型测试',
  public: '开发接入',
  agent_preview: '助手调试',
  agent_chat: '助手对话',
  agent_invocation: '智能体 API',
  work_turn: '工作执行',
  knowledge_embedding: '知识索引',
  knowledge_retrieval: '知识检索',
  knowledge_graph: '知识图谱'
}
const sourceOptions = [
  { value: '', label: '全部类型' },
  ...Object.entries(sourceNames).map(([value, label]) => ({ value, label }))
]
const statusNames: Record<string, string> = {
  known: '已核算',
  unknown: '待核对',
  pending: '待核算'
}
const statusOptions = [
  { value: '', label: '全部状态' },
  ...Object.entries(statusNames).map(([value, label]) => ({ value, label }))
]
const columns = [
  { title: '时间', key: 'created_at', width: 180 },
  { title: '调用类型', key: 'source', width: 120 },
  { title: '运行', key: 'run', width: 170 },
  { title: '输入 / 输出 Token', key: 'tokens' },
  { title: '状态', key: 'status', width: 100 },
  { title: '操作', key: 'actions', width: 170 }
]
const count = (value: number | null) => (value === null ? '待核对' : value.toLocaleString())
const trendTotals = computed(() =>
  (summary.value?.trend ?? []).reduce(
    (total, point) => ({
      input: total.input + point.input_tokens,
      output: total.output + point.output_tokens
    }),
    { input: 0, output: 0 }
  )
)
async function load() {
  const ticket = scope.replace()
  loading.value = true
  error.value = ''
  try {
    const value = await getUsage(ticket.signal, {
      page: page.value,
      pageSize: 20,
      source: source.value,
      status: status.value,
      userId: props.accountId
    })
    if (ticket.isCurrent()) summary.value = value
  } catch (reason) {
    if (ticket.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  } finally {
    if (ticket.isCurrent()) loading.value = false
  }
}
watch(
  () => [props.accountId, identity.value?.id],
  () => {
    selectedRun.value = null
    summary.value = null
    page.value = 1
    void load()
  },
  { immediate: true }
)
watch([source, status], () => changePage(1))
function changePage(value: number) {
  // A new page or filter must never display another query's rows while loading or on failure.
  summary.value = null
  page.value = value
  void load()
}
function openTrace(runId: string, reconcile = false) {
  selectedRun.value = runId
  reconcileOnOpen.value = reconcile
}
onBeforeUnmount(() => {
  scope.dispose()
})
</script>
<template>
  <section class="token-ledger" aria-label="Token 用量记录">
    <header class="ledger-heading">
      <div class="ledger-title">
        <h2>
          {{
            accountName
              ? `${accountName}的 Token 用量`
              : accountId
                ? '用户 Token 用量'
                : '我的 Token 用量'
          }}
        </h2>
      </div>
      <div class="ledger-actions">
        <RefreshButton label="刷新用量记录" :loading="loading" @click="load" />
      </div>
    </header>
    <div class="ledger-filters">
      <ASelect
        :value="source"
        :options="sourceOptions"
        aria-label="调用类型"
        @update:value="source = typeof $event === 'string' ? $event : ''"
      /><ASelect
        :value="status"
        :options="statusOptions"
        aria-label="调用状态"
        @update:value="status = typeof $event === 'string' ? $event : ''"
      /><span v-if="summary">共 {{ summary.total }} 条</span>
    </div>
    <AAlert v-if="error && summary" :message="error" type="warning" show-icon />
    <WorkspaceState v-if="loading && !summary" kind="loading" />
    <WorkspaceState v-else-if="error && !summary" kind="error" :message="error" @retry="load" />
    <template v-else>
      <section
        v-if="summary"
        class="token-summary"
        aria-label="Token 用量统计"
        :aria-busy="loading"
      >
        <UsageMetrics
          :items="[
            { label: '累计使用 Token', value: count(summary.used_tokens) },
            { label: '近 14 天输入 Token', value: count(trendTotals.input) },
            { label: '近 14 天输出 Token', value: count(trendTotals.output) }
          ]"
        />
        <div class="trend-panel">
          <div class="trend-heading">
            <div>
              <h3>近 14 天 Token 趋势</h3>
              <p>按北京时间统计已记录的 Token，随调用类型和状态筛选。</p>
            </div>
            <ul v-if="trendTotals.input || trendTotals.output" class="trend-legend">
              <li>输入 Token</li>
              <li>输出 Token</li>
            </ul>
          </div>
          <TokenTrend v-if="trendTotals.input || trendTotals.output" :points="summary.trend" />
          <WorkspaceState v-else kind="empty" title="近 14 天暂无符合条件的 Token 用量" />
        </div>
      </section>
      <div class="token-desktop-records">
        <ResourceTable
          :columns="columns"
          :rows="summary?.records ?? []"
          row-key="id"
          :loading="loading"
          empty-text="暂无符合条件的调用记录"
        >
          <template #bodyCell="{ column, record }">
            <span v-if="column.key === 'created_at'">{{
              new Date(record.created_at).toLocaleString('zh-CN')
            }}</span>
            <span v-else-if="column.key === 'source'">{{
              sourceNames[record.source] ?? '其他调用'
            }}</span>
            <code v-else-if="column.key === 'run'" class="token-run-id" :title="record.run_id">{{
              record.run_id
            }}</code>
            <span v-else-if="column.key === 'tokens'" :title="record.run_id"
              >{{ count(record.input_tokens) }} / {{ count(record.output_tokens) }}</span
            >
            <div v-else-if="column.key === 'status'">
              <ATag>{{ statusNames[record.status] ?? '状态未知' }}</ATag
              ><small v-if="record.status === 'unknown'"
                >距受理 {{ acceptedAge(record.created_at) }}</small
              >
            </div>
            <div v-else-if="column.key === 'actions'">
              <AButton type="link" @click="openTrace(record.run_id)">调用详情</AButton>
              <AButton
                v-if="canWrite && record.status === 'unknown'"
                type="link"
                @click="openTrace(record.run_id, true)"
                >核对用量</AButton
              >
            </div>
          </template>
        </ResourceTable>
      </div>
      <div class="token-mobile-records">
        <article v-for="record in summary?.records ?? []" :key="record.id">
          <header>
            <time>{{ new Date(record.created_at).toLocaleString('zh-CN') }}</time
            ><ATag>{{ statusNames[record.status] ?? '状态未知' }}</ATag>
          </header>
          <strong>{{ sourceNames[record.source] ?? '其他调用' }}</strong>
          <code class="token-run-id" :title="record.run_id">{{ record.run_id }}</code>
          <p>
            输入 {{ count(record.input_tokens) }} / 输出 {{ count(record.output_tokens) }} Token
          </p>
          <small v-if="record.status === 'unknown'"
            >距受理 {{ acceptedAge(record.created_at) }}</small
          >
          <AButton type="link" @click="openTrace(record.run_id)">调用详情</AButton>
          <AButton
            v-if="canWrite && record.status === 'unknown'"
            type="link"
            @click="openTrace(record.run_id, true)"
            >核对用量</AButton
          >
        </article>
        <WorkspaceState
          v-if="!loading && !summary?.records.length"
          kind="empty"
          title="暂无符合条件的调用记录"
        />
      </div>
      <APagination
        v-if="summary && summary.total > 20"
        :current="page"
        :page-size="20"
        :total="summary.total"
        :show-size-changer="false"
        @change="changePage"
      />
    </template>
    <InvocationTraceDialog
      :run-id="selectedRun"
      :reconcile="reconcileOnOpen"
      @close="selectedRun = null"
      @changed="load"
    />
  </section>
</template>
<style scoped>
.token-ledger {
  padding: 0 28px 28px;
  display: grid;
  gap: 20px;
  min-width: 0;
}
.ledger-heading,
.ledger-actions,
.ledger-filters {
  display: flex;
  gap: 12px;
  align-items: center;
  justify-content: space-between;
}
.ledger-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px 28px;
  min-width: 0;
}
.ledger-heading h2 {
  font-size: 19px;
  margin: 0;
  overflow-wrap: anywhere;
}
.ledger-filters > span {
  color: var(--color-text-secondary);
  font-size: 13px;
}
.token-summary {
  display: grid;
  gap: 12px;
}
.trend-panel {
  min-width: 0;
  padding: 16px 18px 8px;
  border: 1px solid var(--gray-150);
  border-radius: 12px;
}
.trend-heading {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 8px;
}
.trend-heading h3 {
  margin: 0 0 4px;
  font-size: 16px;
}
.trend-heading p,
.trend-legend {
  margin: 0;
  color: var(--color-text-secondary);
  font-size: 12px;
}
.trend-legend {
  display: flex;
  gap: 12px;
  list-style: none;
  padding: 0;
}
.trend-legend li {
  display: flex;
  align-items: center;
  gap: 5px;
}
.trend-legend li::before {
  width: 9px;
  height: 9px;
  border-radius: 3px;
  background: var(--main-700);
  content: '';
}
.trend-legend li:last-child::before {
  background: #b1a5fa;
}
.ledger-filters {
  justify-content: flex-start;
  flex-wrap: wrap;
}
.ledger-filters :deep(.ant-select) {
  min-width: 150px;
}
.ledger-filters > span {
  margin-left: auto;
}
.ant-pagination {
  justify-self: end;
}
@media (max-width: 680px) {
  .token-ledger {
    padding: 0 16px 20px;
  }
  .ledger-heading {
    align-items: flex-start;
  }
  .ledger-title {
    flex: 1;
    gap: 8px;
  }
  .ledger-actions {
    flex-shrink: 0;
  }
}

.token-mobile-records {
  display: none;
}
.token-run-id {
  display: block;
  max-width: 160px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 12px;
  color: var(--color-text-secondary);
}
@media (max-width: 680px) {
  .token-desktop-records {
    display: none;
  }
  .token-mobile-records {
    display: grid;
    gap: 12px;
    min-width: 0;
  }
  .token-mobile-records article {
    display: grid;
    gap: 8px;
    min-width: 0;
    border: 1px solid var(--gray-150);
    border-radius: 10px;
    padding: 14px;
  }
  .token-mobile-records header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    font-size: 12px;
  }
  .token-mobile-records strong {
    font-weight: 500;
  }
  .token-mobile-records p {
    margin: 0;
    font-size: 13px;
    color: var(--color-text-secondary);
  }
  .token-mobile-records .ant-btn {
    justify-self: start;
    padding-left: 0;
  }
  .token-mobile-records .token-run-id {
    max-width: 100%;
  }
}
</style>
