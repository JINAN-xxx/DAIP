<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Button as AButton } from 'ant-design-vue'
import ResourceDrawer from '../../../shared/components/ResourceDrawer.vue'
import WorkspaceState from '../../../shared/components/WorkspaceState.vue'
import { errorMessage, RequestScope } from '../../../shared/http.ts'
import { formatPoints } from '../../billing/public.ts'
import { getGovernedApplication } from '../api/applications.ts'
import type { GovernedApplicationDetail, LimitRange } from '../api/applications.ts'

const props = defineProps<{ applicationId: string | null }>()
const emit = defineEmits<{ close: [] }>()
const scope = new RequestScope()
const detail = ref<GovernedApplicationDetail | null>(null)
const loading = ref(false)
const error = ref('')

const appStatus = computed(() => {
  const current = detail.value
  if (!current) return ''
  if (!current.application.platformEnabled) return '平台已停用'
  if (!current.application.ownerEnabled) return '所有者已停用应用'
  if (!current.ownerAccountActive) return '所有者账号不可用'
  if (!current.ownerCanInvoke) return '所有者缺少接口调用权限'
  if (!current.usableKeys) return '暂无有效密钥'
  return '允许调用'
})

const failureRate = computed(() => {
  const usage = detail.value?.usage
  const finished = usage ? usage.completed + usage.failed : 0
  return usage && finished
    ? new Intl.NumberFormat('zh-CN', { style: 'percent', maximumFractionDigits: 1 }).format(
        usage.failed / finished
      )
    : '—'
})

const authorizations = computed(() => {
  const list = detail.value?.authorizations
  return list
    ? [
        { label: '模型', ...list.models },
        { label: '智能助手', ...list.assistants },
        { label: '知识库', ...list.knowledgeBases },
        { label: 'MCP 工具', ...list.mcpTools }
      ]
    : []
})
const authorizationStatus = {
  available: '可用',
  unavailable: '不可用',
  not_granted: '未授权给有效密钥'
}
const actionLabels: Record<string, string> = {
  read: '查看',
  query: '检索',
  write: '写入',
  delete: '删除'
}

const limits = computed(() => {
  const values = detail.value?.limits
  return values
    ? [
        { label: '资源请求 / 分钟', value: values.resourceRpm },
        { label: '模型请求 / 分钟', value: values.rpm },
        { label: 'Token / 分钟', value: values.tpm },
        { label: '并发请求', value: values.concurrency },
        { label: '月度积分', value: values.monthlyPoints, format: formatPoints },
        ...values.monthlyBudgets.map(({ currency, limit }) => ({
          label: '月度金额预算（' + currency + '）',
          value: limit
        }))
      ]
    : []
})

const integer = new Intl.NumberFormat('zh-CN')
const dateTime = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short' })
function trimAmount(value: string): string {
  return value.includes('.') ? value.replace(/0+$/, '').replace(/\.$/, '') : value
}
function formatLimit(range: LimitRange | null, format = trimAmount): string {
  if (!range) return '未单独设置'
  const min = format(range.minimum)
  const max = format(range.maximum)
  return min === max ? min : min + ' 至 ' + max
}

async function load(): Promise<void> {
  const request = scope.replace()
  const id = props.applicationId
  detail.value = null
  error.value = ''
  loading.value = !!id
  if (!id) return
  try {
    const data = await getGovernedApplication(id, request.signal)
    if (request.isCurrent()) detail.value = data
  } catch (reason) {
    if (request.isCurrent()) error.value = errorMessage(reason)
  } finally {
    if (request.isCurrent()) loading.value = false
  }
}

watch(() => props.applicationId, load, { immediate: true })
onBeforeUnmount(() => scope.dispose())
</script>

<template>
  <ResourceDrawer :open="!!applicationId" title="应用详情" @close="emit('close')">
    <WorkspaceState v-if="loading" kind="loading" />
    <WorkspaceState
      v-else-if="error"
      kind="error"
      title="应用详情读取失败"
      :message="error"
      @retry="load"
    />
    <div v-else-if="detail" class="governance-detail" role="region" aria-label="应用详情">
      <header>
        <h2>{{ detail.application.name }}</h2>
        <p>{{ detail.application.ownerName || '用户不可用' }} · {{ appStatus }}</p>
        <small>{{ detail.application.id }}</small>
      </header>

      <section aria-label="授权概况">
        <h3>授权概况</h3>
        <div v-for="group in authorizations" :key="group.label" class="authorization-group">
          <header class="authorization-group__heading">
            <h4>{{ group.label }}</h4>
            <small>
              {{ group.configured }} 项已授权<span v-if="group.unavailable">
                · {{ group.unavailable }} 项不可用
              </span>
            </small>
          </header>
          <ul v-if="group.items.length" class="authorization-group__items">
            <li v-for="item in group.items" :key="item.id">
              <div>
                <strong>{{ item.name || '资源不可读取' }}</strong>
                <small v-if="!item.name">{{ item.id }}</small>
                <small v-if="item.model && item.model !== item.name">{{ item.model }}</small>
                <small v-if="item.actions.length">
                  {{ item.actions.map((action) => actionLabels[action] || action).join('、') }}
                </small>
              </div>
              <span :class="{ 'authorization-group__unavailable': item.status === 'unavailable' }">
                {{ authorizationStatus[item.status] }}
              </span>
            </li>
          </ul>
        </div>
      </section>

      <section aria-label="近 7 天调用">
        <h3>近 7 天调用</h3>
        <dl>
          <div>
            <dt>最近调用</dt>
            <dd>
              {{
                detail.lastCalledAt ? dateTime.format(new Date(detail.lastCalledAt)) : '暂无记录'
              }}
            </dd>
          </div>
          <div>
            <dt>模型执行</dt>
            <dd>{{ integer.format(detail.usage.executions) }}</dd>
          </div>
          <div>
            <dt>模型执行失败率</dt>
            <dd>{{ failureRate }}</dd>
          </div>
          <div>
            <dt>输入 / 输出 Token</dt>
            <dd>
              {{ integer.format(detail.usage.inputTokens) }} /
              {{ integer.format(detail.usage.outputTokens) }}
            </dd>
          </div>
          <div>
            <dt>已扣积分</dt>
            <dd>{{ formatPoints(detail.usage.chargedPoints) }}</dd>
          </div>
          <div v-if="detail.usage.unconfirmed">
            <dt>用量待确认</dt>
            <dd>{{ detail.usage.unconfirmed }} 次</dd>
          </div>
          <div>
            <dt>已记录 API 请求</dt>
            <dd>
              {{ integer.format(detail.requests.recorded) }} 次<span v-if="detail.requests.failed">
                · {{ integer.format(detail.requests.failed) }} 次失败</span
              >
            </dd>
          </div>
          <div>
            <dt>限流或预算拒绝</dt>
            <dd>{{ integer.format(detail.requests.limitRejections) }} 次</dd>
          </div>
          <div>
            <dt>月度积分上限拒绝</dt>
            <dd>{{ integer.format(detail.requests.pointsRejections) }} 次</dd>
          </div>
        </dl>
      </section>

      <section aria-label="密钥及限额">
        <h3>密钥及限额</h3>
        <p>
          {{ detail.usableKeys }} 把有效 · {{ detail.expiredKeys }} 把已过期 ·
          {{ detail.revokedKeys }} 把已撤销
        </p>
        <dl v-if="detail.usableKeys">
          <div v-for="item in limits" :key="item.label">
            <dt>{{ item.label }}</dt>
            <dd>
              {{ formatLimit(item.value, 'format' in item ? item.format : undefined)
              }}<span v-if="item.value"> · {{ item.value.configuredKeys }} 把</span>
            </dd>
          </div>
        </dl>
      </section>
    </div>
    <template #extra
      ><AButton size="small" :loading="loading" @click="load">刷新</AButton></template
    >
  </ResourceDrawer>
</template>

<style scoped>
.governance-detail {
  display: grid;
  gap: 20px;
  overflow-wrap: anywhere;
}
.governance-detail header,
.governance-detail section {
  min-width: 0;
}
.governance-detail section {
  padding: 16px;
  border: 1px solid var(--workspace-border);
  border-radius: var(--workspace-radius-sm);
}
.governance-detail h2,
.governance-detail h3 {
  margin: 0 0 10px;
  color: var(--color-text);
}
.governance-detail h2 {
  font-size: 18px;
}
.governance-detail h3 {
  font-size: 14px;
}
.governance-detail p {
  margin: 0 0 8px;
}
.governance-detail small,
.governance-detail dt {
  color: var(--color-text-secondary);
}
.governance-detail dl {
  display: grid;
  gap: 8px;
  margin: 0;
}
.governance-detail dl > div {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.45fr);
  gap: 12px;
}
.governance-detail dd {
  margin: 0;
  color: var(--color-text);
  text-align: right;
  font-variant-numeric: tabular-nums;
}
.authorization-group + .authorization-group {
  margin-top: 14px;
}
.authorization-group__heading {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
}
.authorization-group__heading h4 {
  margin: 0;
  font-size: 13px;
}
.authorization-group__items {
  max-height: 200px;
  margin: 6px 0 0;
  padding: 0;
  overflow-y: auto;
  list-style: none;
}
.authorization-group__items li {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 12px;
  padding: 8px 0;
  border-top: 1px solid var(--workspace-border);
}
.authorization-group__items strong,
.authorization-group__items small {
  display: block;
}
.authorization-group__items span {
  color: var(--color-text-secondary);
}
.authorization-group__items .authorization-group__unavailable {
  color: var(--color-error-700);
}
</style>
