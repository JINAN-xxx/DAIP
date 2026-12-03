<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  Button as AButton,
  Input as AInput,
  Modal as AModal,
  Pagination as APagination
} from 'ant-design-vue'
import ResourceTable from '../../../shared/components/ResourceTable.vue'
import RefreshButton from '../../../shared/components/RefreshButton.vue'
import WorkspaceState from '../../../shared/components/WorkspaceState.vue'
import { errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import { getDepartmentUsage, listDepartmentUsage } from '../api/department.ts'

const queryScope = new RequestScope()
const detailScope = new RequestScope()
const page = ref(1)
const since = ref('')
const until = ref('')
const model = ref('')
const error = ref('')
const loading = ref(false)
const selected = ref<Awaited<ReturnType<typeof getDepartmentUsage>> | null>(null)
const summary = ref<Awaited<ReturnType<typeof listDepartmentUsage>> | null>(null)
const columns = [
  { title: '时间', key: 'time' },
  { title: '模型', key: 'model', dataIndex: 'model', ellipsis: true },
  { title: '输入 / 输出 Token', key: 'tokens' },
  { title: '积分', key: 'points', dataIndex: 'points' },
  { title: '操作', key: 'action' }
]
const dateRange = computed(() => !since.value || !until.value || since.value < until.value)
const count = (value: number | null) => value?.toLocaleString() ?? '待核对'
async function load(next = 1): Promise<void> {
  if (!dateRange.value) {
    error.value = '结束时间必须晚于开始时间'
    return
  }
  const ticket = queryScope.replace()
  const query = new URLSearchParams({ page: String(next), page_size: '20' })
  if (since.value) query.set('since', new Date(since.value).toISOString())
  if (until.value) query.set('until', new Date(until.value).toISOString())
  if (model.value.trim()) query.set('model_search', model.value.trim())
  loading.value = true
  error.value = ''
  try {
    const result = await listDepartmentUsage(query, ticket.signal)
    if (ticket.isCurrent()) {
      summary.value = result
      page.value = next
    }
  } catch (reason) {
    if (ticket.isCurrent() && !isAborted(reason)) {
      summary.value = null
      error.value = errorMessage(reason)
    }
  } finally {
    if (ticket.isCurrent()) loading.value = false
  }
}
async function detail(id: string): Promise<void> {
  const ticket = detailScope.replace()
  error.value = ''
  try {
    const row = await getDepartmentUsage(id, ticket.signal)
    if (ticket.isCurrent()) selected.value = row
  } catch (reason) {
    if (ticket.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  }
}
function close(): void {
  detailScope.replace()
  selected.value = null
}
onMounted(() => void load())
onBeforeUnmount(() => {
  queryScope.dispose()
  detailScope.dispose()
})
</script>

<template>
  <section class="department-usage" aria-label="部门用量">
    <div class="department-filters">
      <AInput v-model:value="since" type="datetime-local" aria-label="开始时间" />
      <AInput v-model:value="until" type="datetime-local" aria-label="截止时间" />
      <AInput
        v-model:value="model"
        class="model-search"
        placeholder="搜索模型名称"
        aria-label="模型名称"
        allow-clear
        :maxlength="200"
        @change="!model && load()"
        @press-enter="load()"
      />
      <RefreshButton label="查询部门用量" :loading="loading" @click="load()" />
    </div>
    <p v-if="error" class="run-error" role="alert">{{ error }}</p>
    <WorkspaceState v-if="loading && !summary" kind="loading" />
    <template v-else-if="summary">
      <p class="department-totals">
        调用 {{ count(summary.total) }} 次 · 输入 {{ count(summary.input) }} Token · 输出
        {{ count(summary.output) }} Token · {{ summary.points }} 积分 ·
        {{ count(summary.unknown) }} 次待核对
      </p>
      <p class="muted">统计范围为受理时已记录部门归属的调用。</p>
      <ResourceTable
        :columns="columns"
        :rows="summary.records"
        row-key="id"
        :scroll-x="690"
        :loading="loading"
        empty-text="暂无部门用量"
      >
        <template #bodyCell="{ column, record }">
          <template v-if="column.key === 'time'">{{ record.time }}</template>
          <template v-if="column.key === 'tokens'"
            >{{ count(record.input) }} / {{ count(record.output) }}</template
          >
          <AButton v-if="column.key === 'action'" type="link" @click="detail(record.id)"
            >调用详情</AButton
          >
        </template>
      </ResourceTable>
      <APagination
        v-if="summary.total > 20"
        :current="page"
        :total="summary.total"
        :page-size="20"
        :show-size-changer="false"
        @change="load"
      />
    </template>
    <AModal :open="!!selected" title="部门调用详情" :footer="null" @cancel="close">
      <dl v-if="selected">
        <dt>时间</dt>
        <dd>{{ selected.time }}</dd>
        <dt>模型</dt>
        <dd>{{ selected.model }}</dd>
        <dt>输入 / 输出 Token</dt>
        <dd>{{ count(selected.input) }} / {{ count(selected.output) }}</dd>
        <dt>积分</dt>
        <dd>{{ selected.points }}</dd>
      </dl>
    </AModal>
  </section>
</template>

<style scoped>
.department-usage {
  padding: 0 28px 28px;
}
.department-filters {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
}
.department-filters :deep(.ant-input) {
  width: auto;
  max-width: 100%;
}
.model-search {
  width: min(100%, 224px);
}
.department-totals {
  margin: 16px 0 8px;
}
.department-usage dt {
  font-weight: 500;
}
.department-usage dd {
  overflow-wrap: anywhere;
}
@media (max-width: 640px) {
  .department-usage {
    padding: 0 16px 16px;
  }
}
</style>
