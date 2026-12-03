<!-- Adapted from the original platform UI, MIT licensed. -->
<template>
  <section class="keys-panel">
    <ApplicationPanelToolbar v-if="canList || canCreate">
      <span v-if="canList && (!loading || keys.length)">共 {{ keys.length }} 把密钥</span>
      <template #actions>
        <RefreshButton
          v-if="canList"
          label="刷新访问密钥"
          :loading="loading"
          @click="$emit('retry')"
        />
        <a-button v-if="canCreate" type="primary" aria-label="创建密钥" @click="$emit('create')">
          <template #icon><KeyOutlined /></template>创建密钥
        </a-button>
      </template>
    </ApplicationPanelToolbar>
    <WorkspaceState
      v-if="!canList"
      kind="forbidden"
      title="无权查看访问密钥"
      message="当前账号缺少访问密钥列表权限。"
    />
    <WorkspaceState v-else-if="loading && !keys.length" kind="loading" />
    <WorkspaceState
      v-else-if="error && !keys.length"
      kind="error"
      :message="error"
      @retry="$emit('retry')"
    />
    <WorkspaceState
      v-else-if="!keys.length"
      kind="empty"
      title="暂无访问密钥"
      message="为当前应用创建第一把访问密钥。"
    />
    <div v-else class="key-list">
      <div v-if="error" class="stale-notice">
        {{ error }} 当前访问密钥列表可能已过期，请刷新后重试。
      </div>
      <article v-for="item in keys" :key="item.keyId" class="key-row">
        <div class="key-row__identity">
          <div class="key-row__title">
            <strong>{{ item.keyName }}</strong>
            <WorkspaceStatus :status="item.status" :label="developerKeyStatusLabel(item.status)" />
          </div>
          <div class="key-row__meta">
            <code :title="item.maskedKey">{{ item.maskedKey }}</code>
            <small>最近使用 {{ formatTime(item.lastUsedAt) }}</small>
            <small>{{
              item.expiresAt ? `到期时间 ${formatTime(item.expiresAt)}` : '无到期时间'
            }}</small>
          </div>
          <small v-if="item.status === 'retiring'" class="key-row__retiring">
            旧密钥处于轮换宽限期
          </small>
        </div>
        <details class="key-row__details">
          <summary>授权与限额</summary>
          <div class="key-row__expanded">
            <div class="key-row__grants">
              <small>操作能力：{{ item.scopes.map(scopeLabel).join('、') }}（签发后固定）</small>
              <small v-if="item.grants.length">
                直接调用的模型：{{
                  item.grants.map((grant) => modelName(grant.modelId)).join('、')
                }}
              </small>
              <small v-if="item.agentIds.length">
                可调用的智能体：{{
                  item.agentIds
                    .map((id) => agents.find((agent) => agent.id === id)?.name ?? id)
                    .join('、')
                }}
              </small>
              <small v-for="grant in item.resourceGrants" :key="grant.kind + grant.resource_id">
                {{ resourceKindLabels[grant.kind] }} ·
                {{
                  resources.find(
                    (resource) =>
                      resource.kind === grant.kind && resource.resourceId === grant.resource_id
                  )?.displayName ?? grant.resource_id
                }}：{{ grant.actions.map((action) => resourceActionLabels[action]).join('、') }}
              </small>
              <small v-if="item.createResourceKinds.length"
                >创建权限：{{
                  item.createResourceKinds.map((kind) => resourceCreationLabels[kind]).join('、')
                }}</small
              >
              <small v-if="item.mcpToolIds?.length"
                >MCP 工具：{{ item.mcpToolIds.length }} 个</small
              >
            </div>
            <div class="key-row__quota">
              <span
                >资源每分钟请求数 <strong>{{ item.resourceRpmLimit }}</strong></span
              >
              <span
                >推理每分钟请求数 <strong>{{ item.quota.rpmLimit ?? '不限' }}</strong></span
              >
              <span
                >每分钟令牌数 <strong>{{ item.quota.tpmLimit ?? '不限' }}</strong></span
              >
              <span
                >并发 <strong>{{ item.quota.concurrencyLimit ?? '不限' }}</strong></span
              >
              <span
                >月积分上限
                <strong>{{
                  item.monthlyPointsLimit === null
                    ? '仅受父账户约束'
                    : formatPoints(item.monthlyPointsLimit)
                }}</strong></span
              >
            </div>
          </div>
        </details>
        <WorkspaceMoreMenu
          v-if="active && actions.length"
          class="key-row__menu"
          :items="
            actions.filter(
              (action) =>
                action.command === 'delete' ||
                (action.command === 'rotate' &&
                  item.status === 'active' &&
                  item.canRotate !== false) ||
                (action.command === 'revoke' &&
                  (item.status === 'active' || item.status === 'retiring'))
            )
          "
          @command="$emit('command', $event, item)"
        />
      </article>
    </div>
  </section>
</template>

<script setup lang="ts">
import { onActivated, onDeactivated, ref } from 'vue'
import { formatPoints } from '../../billing/public.ts'
import { Button as AButton } from 'ant-design-vue'
import { KeyOutlined } from '@ant-design/icons-vue'
import ApplicationPanelToolbar from './ApplicationPanelToolbar.vue'
import RefreshButton from '../../../shared/components/RefreshButton.vue'
import WorkspaceMoreMenu from '../../../shared/components/WorkspaceMoreMenu.vue'
import type { MenuAction } from '../../../shared/components/WorkspaceMoreMenu.vue'
import WorkspaceState from '../../../shared/components/WorkspaceState.vue'
import WorkspaceStatus from '../../../shared/components/WorkspaceStatus.vue'
import {
  developerKeyStatusLabel,
  resourceKindLabels,
  resourceActionLabels,
  resourceCreationLabels
} from '../presentation.ts'
import type { BoundResource, DeveloperKey, ScopeCatalog } from '../api/index.ts'
import type { ChatModel } from '../../models/public.ts'
const props = withDefaults(
  defineProps<{
    keys: DeveloperKey[]
    scopeCatalog?: ScopeCatalog | null
    models?: ChatModel[]
    agents: { id: string; name: string }[]
    resources: BoundResource[]
    loading?: boolean
    error?: string
    canList?: boolean
    canCreate?: boolean
    actions: MenuAction[]
  }>(),
  {
    loading: false,
    error: '',
    canList: false,
    canCreate: false,
    models: () => [],
    scopeCatalog: null
  }
)
defineEmits<{ create: []; retry: []; command: [command: string, item: DeveloperKey] }>()
const active = ref(true)
onActivated(() => {
  active.value = true
})
onDeactivated(() => {
  active.value = false
})
function scopeLabel(scope: string): string {
  return props.scopeCatalog?.definitions.find((item) => item.scope === scope)?.label ?? scope
}
function modelName(id: string): string {
  return props.models.find((model) => model.id === id)?.name ?? id
}
function formatTime(value: string | null): string {
  return value ? new Date(value).toLocaleString('zh-CN') : '从未'
}
</script>

<style scoped lang="scss">
.key-row__title,
.key-row__meta {
  display: flex;
  min-width: 0;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 12px;
}

.key-row small,
.key-row__quota {
  color: var(--color-text-secondary);
  font-size: 12px;
}

.key-list {
  display: grid;
}

.key-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: start;
  gap: 6px 12px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--gray-150);
}

.key-row:last-child {
  border-bottom: 0;
}

.key-row__identity,
.key-row__grants {
  display: grid;
  min-width: 0;
  gap: 5px;
}

.key-row__details {
  grid-column: 1 / -1;
  min-width: 0;
}

.key-row__details summary {
  width: fit-content;
  color: var(--main-700);
  cursor: pointer;
  font-size: var(--workspace-font-size-helper);
  line-height: 24px;
}

.key-row__expanded {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 340px);
  align-items: start;
  gap: 12px 20px;
  margin-top: 6px;
  padding-bottom: 4px;
}

.key-row__menu {
  grid-column: 2;
  grid-row: 1;
}

.key-row code {
  overflow: hidden;
  color: var(--color-text-secondary);
  font-family: var(--workspace-font-mono);
  text-overflow: ellipsis;
  white-space: nowrap;
}
.key-row__title strong {
  min-width: 0;
  overflow-wrap: anywhere;
  font-weight: 500;
}
.key-row__title :deep(.workspace-status) {
  flex-shrink: 0;
}
.key-row__grants {
  line-height: 1.7;
  overflow-wrap: anywhere;
}
.key-row__quota {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px 20px;
  padding: 12px 14px;
  border-radius: 8px;
  background: var(--gray-25);
}
.key-row__quota > span {
  display: grid;
  min-width: 0;
  gap: 4px;
}
.key-row__quota strong {
  color: var(--color-text);
  font-size: 13px;
  font-weight: 500;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.key-row__retiring {
  color: var(--color-warning-900);
}
@media (max-width: 760px) {
  .key-row__expanded {
    grid-template-columns: minmax(0, 1fr);
  }
  .key-row__quota > span:last-child {
    grid-column: 1 / -1;
  }
}

.stale-notice {
  padding: 8px 14px;
  color: var(--color-warning-900);
  background: var(--color-warning-50);
  font-size: 12px;
}
</style>
