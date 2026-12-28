<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  Button as AButton,
  Input as AInput,
  Modal as AModal,
  Pagination as APagination,
  Segmented as ASegmented
} from 'ant-design-vue'
import ResourceTable from '../../../shared/components/ResourceTable.vue'
import RefreshButton from '../../../shared/components/RefreshButton.vue'
import WorkspaceState from '../../../shared/components/WorkspaceState.vue'
import { errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import { formatPoints } from '../../billing/public.ts'
import { getDepartmentUsage, listDepartmentUsage } from '../api/department.ts'
import DepartmentUsageChart from '../components/DepartmentUsageChart.vue'
import UsageMetrics from '../components/UsageMetrics.vue'

const queryScope = new RequestScope()
const detailScope = new RequestScope()
const page = ref(1)
const memberPage = ref(1)
const section = ref<string | number>('members')
const pageSize = 20
let appliedFilters = new URLSearchParams()
const since = ref('')
const until = ref('')
const model = ref('')
const error = ref('')
const loading = ref(false)
const selected = ref<Awaited<ReturnType<typeof getDepartmentUsage>> | null>(null)
const summary = ref<Awaited<ReturnType<typeof listDepartmentUsage>> | null>(null)
const columns = [
  { title: '时间', key: 'time' },
  { title: '调用人', key: 'caller', dataIndex: 'caller', ellipsis: true },
  { title: '模型', key: 'model', dataIndex: 'model', ellipsis: true },
  { title: '输入 / 输出 Token', key: 'tokens' },
  { title: '积分', key: 'points', dataIndex: 'points' },
  { title: '操作', key: 'action' }
]
const dateRange = computed(() => !since.value || !until.value || since.value < until.value)
const count = (value: number | null) => value?.toLocaleString() ?? '待核对'
const percent = new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 1 })
const points = (value: string) => (value === '—' ? value : formatPoints(value))
const totalTokens = computed(() => (summary.value?.input ?? 0) + (summary.value?.output ?? 0))
const memberColors = ['#6155ee', '#437cd3', '#218c82', '#b26bc7', '#c9863d']
const chartSlices = computed(() => {
  const slices = (summary.value?.chartMembers ?? []).map((member, index) => {
    const tokens = member.input + member.output
    return {
      id: member.id,
      label: member.name,
      tokens,
      percent: shareLabel(tokens),
      color: memberColors[index] ?? '#6155ee'
    }
  })
  if (!slices.length) return slices
  const other = totalTokens.value - slices.reduce((sum, slice) => sum + slice.tokens, 0)
  if (other > 0)
    slices.push({
      id: 'other',
      label: '其他成员',
      tokens: other,
      percent: shareLabel(other),
      color: '#d6dae4'
    })
  return slices
})
const segments = [
  { label: '成员占比', value: 'members' },
  { label: '调用明细', value: 'records' }
]
function share(tokens: number): number {
  return totalTokens.value > 0 ? tokens / totalTokens.value : 0
}
function shareLabel(tokens: number): string {
  if (!totalTokens.value) return '—'
  const ratio = share(tokens)
  return ratio > 0 && ratio < 0.001 ? '<0.1%' : percent.format(ratio)
}
function search(): void {
  if (!dateRange.value) {
    error.value = '结束时间必须晚于开始时间'
    return
  }
  const filters = new URLSearchParams()
  if (since.value) filters.set('since', new Date(since.value).toISOString())
  if (until.value) filters.set('until', new Date(until.value).toISOString())
  if (model.value.trim()) filters.set('model_search', model.value.trim())
  void load(1, 1, filters)
}
async function load(next: number, nextMember: number, filters = appliedFilters): Promise<void> {
  const ticket = queryScope.replace()
  const query = new URLSearchParams(filters)
  query.set('page', String(next))
  query.set('page_size', String(pageSize))
  query.set('member_page', String(nextMember))
  loading.value = true
  error.value = ''
  try {
    const result = await listDepartmentUsage(query, ticket.signal)
    if (ticket.isCurrent()) {
      summary.value = result
      page.value = next
      memberPage.value = nextMember
      appliedFilters = filters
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
onMounted(search)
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
        @change="!model && search()"
        @press-enter="search()"
      />
      <RefreshButton label="查询部门用量" :loading="loading" @click="search" />
    </div>
    <p v-if="error" class="run-error" role="alert">{{ error }}</p>
    <WorkspaceState v-if="loading && !summary" kind="loading" />
    <template v-else-if="summary">
      <UsageMetrics
        :items="[
          { label: '总 Token', value: count(totalTokens) },
          { label: '输入 Token', value: count(summary.input) },
          { label: '输出 Token', value: count(summary.output) },
          { label: '调用次数', value: count(summary.total) },
          { label: '消费积分', value: points(summary.points) },
          { label: '待核对调用', value: count(summary.unknown) }
        ]"
      />
      <section class="department-breakdown" :aria-busy="loading">
        <div class="department-heading">
          <ASegmented v-model:value="section" :options="segments" />
          <span>按调用受理时记录的部门归属统计</span>
        </div>
        <template v-if="section === 'members'">
          <div class="member-heading">
            <h3>成员 Token 占比</h3>
            <p>占当前筛选范围内总 Token 的比例，共 {{ count(summary.membersTotal) }} 位成员。</p>
          </div>
          <DepartmentUsageChart
            v-if="chartSlices.length"
            :total="totalTokens"
            :slices="chartSlices"
          />
          <ul v-if="summary.members.length" class="member-ranking" aria-label="成员 Token 占比">
            <li v-for="member in summary.members" :key="member.id" class="member-row">
              <div class="member-label">
                <strong>{{ member.name }}</strong>
                <small>
                  {{ count(member.calls) }} 次调用 · 输入 {{ count(member.input) }} / 输出
                  {{ count(member.output) }} Token
                </small>
              </div>
              <strong class="member-share">{{ shareLabel(member.input + member.output) }}</strong>
            </li>
          </ul>
          <WorkspaceState v-else kind="empty" title="暂无成员用量" />
          <APagination
            v-if="summary.membersTotal > pageSize"
            :current="memberPage"
            :total="summary.membersTotal"
            :page-size="pageSize"
            :disabled="loading"
            :show-size-changer="false"
            @change="load(page, $event)"
          />
        </template>
        <template v-else>
          <ResourceTable
            :columns="columns"
            :rows="summary.records"
            row-key="id"
            :scroll-x="800"
            :loading="loading"
            empty-text="暂无部门用量"
          >
            <template #bodyCell="{ column, record }">
              <template v-if="column.key === 'time'">{{ record.time }}</template>
              <template v-if="column.key === 'tokens'"
                >{{ count(record.input) }} / {{ count(record.output) }}</template
              >
              <template v-if="column.key === 'points'">{{ points(record.points) }}</template>
              <AButton v-if="column.key === 'action'" type="link" @click="detail(record.id)"
                >调用详情</AButton
              >
            </template>
          </ResourceTable>
          <APagination
            v-if="summary.total > pageSize"
            :current="page"
            :total="summary.total"
            :page-size="pageSize"
            :disabled="loading"
            :show-size-changer="false"
            @change="load($event, memberPage)"
          />
        </template>
      </section>
    </template>
    <AModal :open="!!selected" title="部门调用详情" :footer="null" @cancel="close">
      <dl v-if="selected">
        <dt>时间</dt>
        <dd>{{ selected.time }}</dd>
        <dt>调用人</dt>
        <dd>{{ selected.caller }}</dd>
        <dt>模型</dt>
        <dd>{{ selected.model }}</dd>
        <dt>输入 / 输出 Token</dt>
        <dd>{{ count(selected.input) }} / {{ count(selected.output) }}</dd>
        <dt>积分</dt>
        <dd>{{ points(selected.points) }}</dd>
      </dl>
    </AModal>
  </section>
</template>

<style scoped>
.department-usage {
  padding: 0 28px 28px;
  display: grid;
  gap: 16px;
  min-width: 0;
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
.department-breakdown {
  display: grid;
  gap: 14px;
  min-width: 0;
  padding: 16px;
  border: 1px solid var(--gray-150);
  border-radius: 12px;
}
.department-heading {
  display: flex;
  justify-content: space-between;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
}
.department-heading > span,
.member-heading p,
.member-label small {
  color: var(--color-text-secondary);
  font-size: 12px;
}
.member-heading h3 {
  font-size: 16px;
  margin: 0 0 4px;
}
.member-heading p,
.member-ranking {
  margin: 0;
}
.member-ranking {
  list-style: none;
  padding: 0;
}
.member-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 12px;
  align-items: center;
  padding: 11px 0;
  border-top: 1px solid var(--gray-150);
}
.member-label {
  display: grid;
  gap: 2px;
  overflow-wrap: anywhere;
}
.member-share {
  text-align: right;
  color: var(--main-900);
  font-variant-numeric: tabular-nums;
}
.department-breakdown .ant-pagination {
  justify-self: end;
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
