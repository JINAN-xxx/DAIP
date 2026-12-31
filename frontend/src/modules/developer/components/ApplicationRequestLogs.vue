<script setup lang="ts">
import { onActivated, onBeforeUnmount, ref, watch } from 'vue'
import { Button as AButton, Pagination as APagination } from 'ant-design-vue'
import { feedback as message } from '../../../shared/feedback.ts'
import { CopyOutlined } from '@ant-design/icons-vue'
import { copyText } from '../../../shared/clipboard.ts'
import ApplicationPanelToolbar from './ApplicationPanelToolbar.vue'
import { errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import RefreshButton from '../../../shared/components/RefreshButton.vue'
import ResourceTable from '../../../shared/components/ResourceTable.vue'
import WorkspaceState from '../../../shared/components/WorkspaceState.vue'
import ListRefreshWarning from '../../../shared/components/ListRefreshWarning.vue'
import { listPublicRequestLogs } from '../api/index.ts'

const props = defineProps<{ applicationId: string; canQuery: boolean }>()
const scope = new RequestScope()
let loadedAt = 0
const rows = ref<Awaited<ReturnType<typeof listPublicRequestLogs>>['rows']>([])
const total = ref(0),
  page = ref(1),
  loading = ref(false),
  error = ref('')
const columns = [
  { title: '请求时间', key: 'createdAt', width: 180 },
  { title: '接口', key: 'route', width: 280 },
  { title: 'HTTP 状态码', dataIndex: 'status', key: 'status', width: 115 },
  { title: '失败原因', key: 'errorCode', width: 200 },
  { title: '请求编号', dataIndex: 'id', key: 'id', width: 290 }
]
const errorLabels = new Map([
  ['idempotency_conflict', '请求编号冲突'],
  ['stable_request_id_required', '缺少请求编号'],
  ['invalid_request', '请求参数无效'],
  ['skill_unavailable', '所需技能不可用'],
  ['invalid_api_key', '访问密钥无效'],
  ['insufficient_scope', '密钥权限不足'],
  ['rate_limit_exceeded', '平台请求达到限额'],
  ['provider_insufficient_balance', '模型服务商欠费或余额不足'],
  ['provider_quota_exhausted', '模型服务商额度已用尽'],
  ['provider_rate_limited', '模型服务商限制请求'],
  ['provider_unavailable', '模型服务暂不可用'],
  ['request_wait_timeout', '等待结果超时'],
  ['knowledge_preparation_wait_timeout', '知识准备等待超时']
])

async function copyRequestId(id: string): Promise<void> {
  try {
    await copyText(id)
    void message.success('已复制请求编号')
  } catch (reason) {
    void message.error(errorMessage(reason))
  }
}

async function load(target = page.value): Promise<void> {
  if (!props.canQuery) return
  const ticket = scope.replace()
  loading.value = true
  error.value = ''
  try {
    const result = await listPublicRequestLogs(props.applicationId, target, ticket.signal)
    if (!ticket.isCurrent()) return
    rows.value = result.rows
    total.value = result.total
    page.value = target
    loadedAt = Date.now()
  } catch (reason) {
    if (ticket.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  } finally {
    if (ticket.isCurrent()) loading.value = false
  }
}
watch(
  () => [props.applicationId, props.canQuery],
  () => {
    scope.replace()
    loadedAt = 0
    rows.value = []
    total.value = 0
    page.value = 1
    loading.value = false
    void load(1)
  },
  { immediate: true }
)
onActivated(() => {
  if (!loading.value && Date.now() - loadedAt >= 30_000) void load()
})
onBeforeUnmount(() => scope.dispose())
</script>

<template>
  <section class="request-panel" aria-label="请求诊断">
    <WorkspaceState v-if="!canQuery" kind="forbidden" title="无权查看请求记录" />
    <template v-else>
      <ApplicationPanelToolbar>
        <span v-if="loadedAt">共 {{ total }} 条请求</span>
        <template #actions>
          <RefreshButton label="刷新请求记录" :loading="loading" @click="load()" />
        </template>
      </ApplicationPanelToolbar>
      <ListRefreshWarning v-if="error && rows.length" :error="error" />
      <WorkspaceState v-if="error && !rows.length" kind="error" :message="error" @retry="load()" />
      <WorkspaceState v-else-if="loading && !rows.length" kind="loading" />
      <WorkspaceState v-else-if="!rows.length" kind="empty" title="暂无请求诊断" />
      <ResourceTable v-else :rows="rows" :columns="columns" row-key="id" :scroll-x="1030">
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'createdAt'">{{
            new Date(record.createdAt).toLocaleString('zh-CN')
          }}</template>
          <code v-else-if="column.key === 'route'" class="request-route"
            >{{ record.method }} {{ record.route }}</code
          >
          <span
            v-else-if="column.key === 'status'"
            class="request-status"
            :class="{ 'is-error': record.status >= 400 }"
          >
            {{ record.status }}
          </span>
          <template v-else-if="column.key === 'errorCode'">
            <div v-if="record.errorCode" class="request-error">
              <span>{{ errorLabels.get(record.errorCode) ?? '请求失败' }}</span>
              <code>{{ record.errorCode }}</code>
            </div>
            <span v-else>—</span>
          </template>
          <div v-else-if="column.key === 'id'" class="request-id">
            <code :title="record.id">{{ record.id }}</code>
            <a-button
              type="text"
              size="small"
              aria-label="复制请求编号"
              title="复制请求编号"
              @click="copyRequestId(record.id)"
            >
              <template #icon><CopyOutlined /></template>
            </a-button>
          </div>
        </template>
      </ResourceTable>
      <a-pagination
        v-if="total > 20"
        class="request-pagination"
        :current="page"
        :total="total"
        :page-size="20"
        :show-size-changer="false"
        size="small"
        @change="load"
      />
    </template>
  </section>
</template>

<style scoped>
.request-panel code {
  font-family: var(--workspace-font-mono);
}

.request-route,
.request-error {
  overflow-wrap: anywhere;
}

.request-status {
  font-variant-numeric: tabular-nums;
}

.request-status.is-error {
  color: var(--workspace-danger);
  font-weight: 500;
}

.request-error {
  display: grid;
  line-height: 1.45;
}

.request-error code {
  color: var(--color-text-secondary);
  font-size: var(--workspace-font-size-caption);
}

.request-id {
  display: flex;
  align-items: center;
  gap: 4px;
}

.request-id code {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.request-id .ant-btn {
  flex: 0 0 auto;
  color: var(--color-text-secondary);
}

.request-pagination {
  display: flex;
  justify-content: flex-end;
  margin: 12px 16px;
}
</style>
