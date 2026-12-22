<!-- Adapted from original agent UI, MIT licensed. -->
<template>
  <a-drawer
    :open="modelValue"
    width="min(760px, 100vw)"
    :closable="!creating"
    :mask-closable="!creating"
    :keyboard="!creating"
    @close="close"
  >
    <template #title
      ><span class="agent-drawer-title">{{ agent?.name || '智能体' }} · API</span></template
    >
    <WorkspaceState v-if="!access" kind="empty" title="暂无已启用配置" />
    <template v-else>
      <div class="api-published">
        <a-tag color="green">已启用</a-tag>
        <span v-if="applicationName">{{ applicationName }}</span>
      </div>
      <section class="api-section">
        <div class="api-section__heading">
          <h3>调用端点</h3>
          <a-tooltip title="复制端点"
            ><a-button type="text" aria-label="复制端点" @click="copy(endpoint)"
              ><template #icon><CopyOutlined /></template></a-button
          ></a-tooltip>
        </div>
        <div class="api-endpoint">
          <a-tag color="blue">POST</a-tag><code>{{ endpoint }}</code>
        </div>
        <div class="api-section__heading">
          <h3>请求示例</h3>
          <a-tooltip title="复制请求示例"
            ><a-button type="text" aria-label="复制请求示例" @click="copy(requestExample)"
              ><template #icon><CopyOutlined /></template></a-button
          ></a-tooltip>
        </div>
        <pre class="api-code">{{ requestExample }}</pre>
        <p class="api-contract">
          使用已授权此智能体的应用 Bearer 密钥。首轮提交 user、本轮 message 和
          client_request_id，续聊带上返回的 conversation_id 并沿用同一个 user。stream 为 true 时返回
          SSE。助手可按需查询北京时间和执行已授权的绑定技能，工具后的模型用量合并至
          usage。生成文件时，从 output_files 读取文件编号，在「API 说明」查看下载示例。
        </p>
        <template v-if="knowledgeIds.length">
          <p class="api-contract">
            知识检索计入此密钥的配额与用量。重试时复用原 client_request_id。
          </p>
          <p class="api-contract">
            有知识库时，默认等待准备最多 30 秒，完成后通过同一次请求返回 JSON 或 SSE。等待超时返回
            HTTP 504，可用同一密钥和原请求编号重试。需要异步回执时发送 Prefer: respond-async。 收到
            HTTP 202 后，用同一密钥查询 polling_url，run.status 为 completed 时读取 run.text。
          </p>
          <pre class="api-code">{{ preparationExample }}</pre>
        </template>
      </section>
      <section class="api-section">
        <div class="api-section__heading">
          <h3>应用访问密钥</h3>
          <RefreshButton label="刷新密钥" :loading="loading" @click="loadKeys" />
        </div>
        <p>
          快捷签发仅授权「{{ agent?.name }}」。<RouterLink
            :to="{
              path: '/developer',
              query: { applicationId: access.applicationId, tab: 'keys' }
            }"
            >组合更多能力</RouterLink
          >
        </p>
        <a-alert v-if="error" class="api-alert" type="error" :message="error" show-icon />
        <a-form
          v-if="canUseCapability('developer', 'key_create')"
          class="api-key-form"
          :model="keyForm"
          layout="vertical"
          @finish="createKey"
        >
          <a-form-item
            label="密钥名称"
            name="keyName"
            :rules="[{ required: true, whitespace: true, message: '请输入密钥名称' }]"
            ><a-input v-model:value="keyForm.keyName" :maxlength="80" :disabled="creating"
          /></a-form-item>
          <a-form-item
            label="月积分上限"
            name="monthlyPointsLimit"
            extra="留空仅受应用所有者余额约束；0 禁止积分调用。"
          >
            <a-input
              v-model:value="keyForm.monthlyPointsLimit"
              :disabled="creating"
              placeholder="可选的十进制积分数"
            />
          </a-form-item>
          <p class="api-contract">
            每分钟 {{ defaultInferenceKeyLimits.rpmLimit }} 次推理请求 · 并发
            {{ defaultInferenceKeyLimits.concurrencyLimit }} · 长期有效
          </p>
          <a-button
            type="primary"
            html-type="submit"
            aria-label="创建密钥"
            :loading="creating"
            :disabled="!!issuedKey || !!revokingId || loading"
            ><template #icon><KeyOutlined /></template>创建密钥</a-button
          >
        </a-form>
        <div v-if="issuedKey" class="issued-key">
          <div class="api-section__heading">
            <strong>密钥仅显示一次</strong
            ><a-tooltip title="隐藏明文密钥"
              ><a-button type="text" aria-label="隐藏明文密钥" @click="clearIssuedKey"
                ><template #icon><CloseOutlined /></template></a-button
            ></a-tooltip>
          </div>
          <code>{{ issuedKey.apiKey }}</code>
          <a-button @click="copy(issuedKey.apiKey)"
            ><template #icon><CopyOutlined /></template>复制密钥</a-button
          >
        </div>
        <WorkspaceState v-if="loading && !keys.length" kind="loading" />
        <WorkspaceState v-else-if="!keys.length && !error" kind="empty" title="暂无访问密钥" />
        <div v-else class="api-keys">
          <article v-for="item in keys" :key="item.keyId" class="api-key-row">
            <div class="api-key-row__body">
              <strong>{{ item.keyName }}</strong
              ><code>{{ item.maskedKey }}</code
              ><span>{{ developerKeyStatusLabel(item.status) }} · {{ agentGrantLabel(item) }}</span>
            </div>
            <a-tooltip
              v-if="
                canUseCapability('developer', 'key_revoke') &&
                ['active', 'retiring'].includes(item.status)
              "
              title="撤销密钥"
            >
              <a-button
                type="text"
                danger
                :loading="revokingId === item.keyId"
                :disabled="creating || !!revokingId"
                aria-label="撤销密钥"
                @click="revokeTarget = item"
              >
                <template #icon><DeleteOutlined /></template>
              </a-button>
            </a-tooltip>
          </article>
        </div>
      </section>
    </template>
  </a-drawer>
  <a-modal
    :open="modelValue && !!revokeTarget"
    title="撤销密钥"
    centered
    width="min(420px, calc(100vw - 32px))"
    ok-text="撤销"
    cancel-text="取消"
    :ok-button-props="{ danger: true }"
    :mask-closable="false"
    @ok="confirmRevoke"
    @cancel="revokeTarget = null"
  >
    <p class="revoke-description">
      撤销「<strong>{{ revokeTarget?.keyName }}</strong
      >」后，该密钥会在整个应用中立即失效。
    </p>
  </a-modal>
</template>

<script setup lang="ts">
import { copyText } from '../../../shared/clipboard.ts'
import { RouterLink } from 'vue-router'
import { canUseCapability } from '../../identity/public.ts'
import RefreshButton from '../../../shared/components/RefreshButton.vue'
import { monthlyPointsLimit } from '../../billing/public.ts'
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import {
  Alert as AAlert,
  Button as AButton,
  Drawer as ADrawer,
  Form as AForm,
  FormItem as AFormItem,
  Input as AInput,
  Modal as AModal,
  Tag as ATag,
  Tooltip as ATooltip
} from 'ant-design-vue'
import { feedback as message } from '../../../shared/feedback.ts'
import { CloseOutlined, CopyOutlined, DeleteOutlined, KeyOutlined } from '@ant-design/icons-vue'
import WorkspaceState from '../../../shared/components/WorkspaceState.vue'
import { errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import {
  createDeveloperKey,
  defaultInferenceKeyLimits,
  getApplication,
  listDeveloperKeys,
  revokeDeveloperKey,
  developerKeyStatusLabel
} from '../../developer/public.ts'
import type { DeveloperKey, IssuedKey } from '../../developer/public.ts'
import type { Agent } from '../api/index.ts'
import { getAgentAccess } from '../presentation.ts'
const props = defineProps<{ modelValue: boolean; agent: Agent | null }>()
const emit = defineEmits<{ 'update:modelValue': [value: boolean] }>()
const access = computed(() => getAgentAccess(props.agent))
const applicationName = ref('')
const applicationScope = new RequestScope()
const knowledgeIds = computed(() => props.agent?.knowledgeBaseIds ?? [])
const endpoint = computed(() =>
  props.agent
    ? `${window.location.origin}/v1/agents/${encodeURIComponent(props.agent.agentId)}/chat/completions`
    : ''
)
const requestExample = computed(
  () => `curl '${endpoint.value}' \
  -H 'Authorization: Bearer <DEVELOPER_API_KEY>' \
  -H 'Content-Type: application/json' \
  -d '${JSON.stringify({ user: 'customer-123', message: '你好', stream: false, client_request_id: '<STABLE_REQUEST_UUID>' }, null, 2)}'`
)
const preparationExample = computed(
  () =>
    `HTTP 202\n{\n  "kind": "knowledge_preparation",\n  "id": "<PREPARATION_ID>",\n  "conversation_id": "<CONVERSATION_ID>",\n  "status": "waiting_models",\n  "polling_url": "/v1/agents/${props.agent?.agentId ?? '<AGENT_ID>'}/preparations/<PREPARATION_ID>"\n}\n\ncurl '<ORIGIN>/v1/agents/${props.agent?.agentId ?? '<AGENT_ID>'}/preparations/<PREPARATION_ID>' \\\n  -H 'Authorization: Bearer <DEVELOPER_API_KEY>'`
)
const keyForm = reactive({ keyName: '', monthlyPointsLimit: '' }),
  keys = ref<DeveloperKey[]>([]),
  loading = ref(false),
  creating = ref(false),
  revokeTarget = ref<DeveloperKey | null>(null),
  revokingId = ref(''),
  issuedKey = ref<IssuedKey | null>(null),
  error = ref('')
const readScope = new RequestScope(),
  mutationScope = new RequestScope()
function agentGrantLabel(key: DeveloperKey): string {
  if (!key.scopes.includes('agents:invoke')) return '缺少智能体调用能力'
  return key.agentIds.includes(props.agent?.agentId ?? '') ? '已授权此智能体' : '未授权此智能体'
}
async function loadKeys(): Promise<void> {
  const binding = access.value
  if (!props.modelValue || !binding) return
  const context = readScope.replace()
  loading.value = true
  error.value = ''
  try {
    const result = await listDeveloperKeys(binding.applicationId, context.signal)
    if (context.isCurrent()) keys.value = result
  } catch (reason) {
    if (context.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  } finally {
    if (context.isCurrent()) loading.value = false
  }
}
async function loadApplicationName(): Promise<void> {
  const binding = access.value
  if (!binding || !canUseCapability('developer', 'read')) return
  const context = applicationScope.replace()
  try {
    const application = await getApplication(binding.applicationId, context.signal)
    if (context.isCurrent()) applicationName.value = application.applicationName
  } catch {
    if (context.isCurrent()) applicationName.value = '应用不可用'
  }
}
async function createKey(): Promise<void> {
  const binding = access.value
  const id = props.agent?.agentId
  if (
    !binding ||
    !id ||
    !canUseCapability('developer', 'key_create') ||
    creating.value ||
    revokingId.value ||
    issuedKey.value ||
    loading.value ||
    !keyForm.keyName.trim()
  )
    return
  let pointLimit: string | null
  try {
    pointLimit = monthlyPointsLimit(keyForm.monthlyPointsLimit)
  } catch (reason) {
    error.value = errorMessage(reason)
    return
  }
  const context = mutationScope.replace()
  creating.value = true
  error.value = ''
  try {
    const result = await createDeveloperKey(
      binding.applicationId,
      {
        name: keyForm.keyName.trim(),
        monthly_points_limit: pointLimit,
        scopes: ['agents:invoke'],
        agent_ids: [id],
        model_ids: [],
        resource_grants: [],
        create_resource_kinds: [],
        rpm_limit: defaultInferenceKeyLimits.rpmLimit,
        tpm_limit: null,
        concurrency_limit: defaultInferenceKeyLimits.concurrencyLimit,
        expires_at: null
      },
      context.signal
    )
    if (context.isCurrent() && props.modelValue) {
      issuedKey.value = result
      keyForm.keyName = ''
      keyForm.monthlyPointsLimit = ''
      await loadKeys()
    }
  } catch (reason) {
    if (context.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  } finally {
    if (context.isCurrent()) creating.value = false
  }
}
async function confirmRevoke(): Promise<void> {
  const keyId = revokeTarget.value?.keyId
  revokeTarget.value = null
  const item = keys.value.find((key) => key.keyId === keyId)
  const binding = access.value
  if (
    !props.modelValue ||
    !binding ||
    !item ||
    !canUseCapability('developer', 'key_revoke') ||
    revokingId.value ||
    creating.value ||
    !['active', 'retiring'].includes(item.status)
  )
    return
  const context = mutationScope.replace()
  revokingId.value = item.keyId
  error.value = ''
  try {
    await revokeDeveloperKey(binding.applicationId, item.keyId, context.signal)
    if (context.isCurrent()) {
      if (issuedKey.value?.key.keyId === item.keyId) clearIssuedKey()
      await loadKeys()
    }
  } catch (reason) {
    if (context.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  } finally {
    if (context.isCurrent()) revokingId.value = ''
  }
}
async function copy(value: string): Promise<void> {
  try {
    await copyText(value)
    void message.success('已复制')
  } catch {
    void message.error('复制失败')
  }
}
function clearIssuedKey(): void {
  issuedKey.value = null
}
function reset(): void {
  readScope.replace()
  applicationScope.replace()
  applicationName.value = ''
  mutationScope.replace()
  issuedKey.value = null
  revokeTarget.value = null
  keys.value = []
  keyForm.keyName = ''
  keyForm.monthlyPointsLimit = ''
  error.value = ''
  loading.value = false
  creating.value = false
  revokingId.value = ''
}
function close(): void {
  if (creating.value) return
  reset()
  emit('update:modelValue', false)
}
watch(
  () => [props.modelValue, props.agent?.agentId, props.agent?.version],
  () => {
    reset()
    if (props.modelValue) {
      keyForm.keyName = `${props.agent?.name ?? '智能体'} API`.slice(0, 80)
      void loadKeys()
      void loadApplicationName()
    }
  },
  { immediate: true }
)
onBeforeUnmount(() => {
  readScope.dispose()
  applicationScope.dispose()
  mutationScope.dispose()
  issuedKey.value = null
})
</script>

<style scoped>
.revoke-description {
  margin: 0;
  overflow-wrap: anywhere;
}
.agent-drawer-title {
  display: block;
  overflow-wrap: anywhere;
}
.api-published {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 16px;
  color: var(--color-text-secondary);
  font-size: 12px;
  overflow-wrap: anywhere;
}
.api-section + .api-section {
  margin-top: 24px;
  padding-top: 18px;
  border-top: 1px solid var(--gray-150);
}
.api-section__heading {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 38px;
}
.api-section__heading h3 {
  margin: 0;
  color: var(--color-text);
  font-size: 14px;
  font-weight: 500;
}
.api-endpoint {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 12px 0;
}
.api-endpoint code {
  min-width: 0;
  overflow-wrap: anywhere;
  font-size: 12px;
  line-height: 22px;
}
.api-code {
  max-height: 320px;
  overflow: auto;
  padding: 14px;
  border: 1px solid var(--gray-150);
  border-radius: 6px;
  color: var(--color-text);
  background: var(--gray-50);
  font-size: 12px;
  line-height: 1.7;
}
.api-contract {
  overflow-wrap: anywhere;
  color: var(--color-text-secondary);
  font-size: 12px;
  line-height: 1.7;
}
.api-key-form {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px 0;
}
.api-key-form :deep(.ant-form-item) {
  min-width: 0;
  flex: 1;
  margin: 0;
}
.api-key-form > .ant-btn {
  margin-top: 30px;
}
.api-alert {
  margin-bottom: 12px;
}
.issued-key {
  display: grid;
  gap: 10px;
  margin: 12px 0;
  padding: 14px;
  border: 1px solid var(--color-warning-500);
  border-radius: 6px;
  background: var(--color-warning-50);
}
.issued-key code {
  overflow-wrap: anywhere;
  user-select: all;
}
.issued-key > .ant-btn {
  justify-self: start;
}
.api-key-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 0;
  border-bottom: 1px solid var(--gray-150);
}
.api-key-row__body {
  display: grid;
  min-width: 0;
  gap: 5px;
}
.api-key-row__body strong,
.api-key-row__body code {
  overflow-wrap: anywhere;
}
.api-key-row__body code,
.api-key-row__body span {
  color: var(--color-text-secondary);
  font-size: 12px;
}
</style>
