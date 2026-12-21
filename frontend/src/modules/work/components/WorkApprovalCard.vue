<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Alert as AAlert, Button as AButton } from 'ant-design-vue'
import { DownOutlined, SafetyCertificateOutlined } from '@ant-design/icons-vue'
import type { WorkApprovalDecision, WorkApprovalResponse, WorkStep } from '../api/index.ts'

const props = defineProps<{ step: WorkStep; open: boolean; disabled: boolean; error: string }>()
const emit = defineEmits<{
  'update:open': [value: boolean]
  decide: [value: WorkApprovalResponse]
}>()
const detailsOpen = ref(false)
const actions = computed(() =>
  Object.entries(
    (props.step.details.actions ?? {}) as Record<
      string,
      {
        name: string
        arguments: Record<string, unknown>
      }
    >
  )
)
const labels: Record<string, string> = {
  execute: '运行命令',
  run_python: '运行 Python 代码',
  write_file: '写入文件'
}
const primaryFields: Record<string, string> = {
  execute: 'command',
  run_python: 'code',
  write_file: 'content'
}
const fieldLabels: Record<string, string> = {
  command: 'Shell 命令',
  code: 'Python 代码',
  content: '文件内容',
  path: '文件路径',
  packages: '依赖包',
  timeout: '执行时限（秒）'
}
function formatValue(value: unknown): string {
  return typeof value === 'string' ? value : (JSON.stringify(value, null, 2) ?? String(value))
}
function additionalFields(action: { name: string; arguments: Record<string, unknown> }) {
  return Object.entries(action.arguments).filter(([field]) => field !== primaryFields[action.name])
}

watch(
  () => props.step.id,
  () => {
    detailsOpen.value = false
  }
)

function postpone(): void {
  detailsOpen.value = false
  emit('update:open', false)
}
function decide(decision: WorkApprovalDecision): void {
  if (props.disabled || !actions.value.length) return
  emit('decide', {
    step_id: props.step.id,
    scope: 'sandbox_turn',
    decisions: Object.fromEntries(actions.value.map(([key]) => [key, decision]))
  })
}
</script>

<template>
  <section class="work-approval-card" aria-label="需要操作沙盒">
    <div class="work-approval-card__bar">
      <div class="work-approval-heading">
        <span class="work-approval-heading__icon">
          <SafetyCertificateOutlined aria-hidden="true" />
        </span>
        <div class="work-approval-heading__copy">
          <strong>需要操作沙盒</strong>
          <span>本轮沙盒操作仅需确认一次</span>
        </div>
      </div>
      <div v-if="open" class="work-approval-controls">
        <AButton
          type="text"
          size="small"
          :aria-expanded="detailsOpen"
          @click="detailsOpen = !detailsOpen"
        >
          {{ detailsOpen ? '收起详情' : '查看详情' }} <DownOutlined aria-hidden="true" />
        </AButton>
        <AButton type="text" size="small" @click="postpone">稍后处理</AButton>
        <AButton :disabled="disabled || !actions.length" @click="decide('reject')"
          >拒绝本轮</AButton
        >
        <AButton type="primary" :disabled="disabled || !actions.length" @click="decide('approve')">
          允许本轮
        </AButton>
      </div>
      <AButton v-else @click="emit('update:open', true)">查看待确认操作</AButton>
    </div>
    <AAlert
      v-if="open && error"
      class="work-approval-error"
      type="error"
      show-icon
      :message="error"
    />
    <div v-if="open && detailsOpen" class="work-approval-actions">
      <section v-for="[key, action] in actions" :key="key" class="work-approval-action">
        <strong class="work-approval-action__heading">{{
          labels[action.name] ?? action.name
        }}</strong>
        <template v-if="detailsOpen">
          <dl v-if="additionalFields(action).length" class="work-approval-params">
            <div v-for="[field, value] in additionalFields(action)" :key="field">
              <dt>{{ fieldLabels[field] ?? field }}</dt>
              <dd>{{ formatValue(value) }}</dd>
            </div>
          </dl>
          <div
            v-for="[field, value] in Object.entries(action.arguments).filter(
              ([field]) => field === primaryFields[action.name]
            )"
            :key="field"
            class="work-approval-command"
          >
            <div class="work-approval-command__label">{{ fieldLabels[field] ?? field }}</div>
            <pre tabindex="0">{{ formatValue(value) }}</pre>
          </div>
        </template>
      </section>
    </div>
  </section>
</template>

<style scoped>
.work-approval-card {
  flex: 0 1 auto;
  min-height: 0;
  margin-bottom: 10px;
  padding: 12px 14px;
  overflow: auto;
  border: 1px solid var(--gray-300);
  border-radius: 14px;
  background: var(--bg-container);
  box-shadow: 0 3px 10px rgb(36 39 51 / 4%);
}
.work-approval-card__bar,
.work-approval-heading,
.work-approval-controls {
  display: flex;
  align-items: center;
  gap: 10px;
}
.work-approval-card__bar {
  flex-wrap: wrap;
  justify-content: space-between;
}
.work-approval-heading {
  min-width: 0;
}
.work-approval-heading__icon {
  display: grid;
  flex: 0 0 36px;
  height: 36px;
  place-items: center;
  border-radius: 10px;
  background: var(--color-warning-50);
  color: var(--color-warning-900);
  font-size: 19px;
}
.work-approval-heading__copy {
  display: grid;
  gap: 3px;
  min-width: 0;
}
.work-approval-heading__copy strong {
  color: var(--color-text);
  font-size: 15px;
  font-weight: 600;
  line-height: 1.4;
}
.work-approval-heading__copy > span {
  color: var(--color-text-tertiary);
  font-size: 12px;
}
.work-approval-controls {
  flex-wrap: wrap;
  justify-content: flex-end;
  margin-left: auto;
  gap: 7px;
}
.work-approval-controls :deep(.ant-btn-text) {
  padding-inline: 5px;
  color: var(--color-text-secondary);
}
.work-approval-controls :deep(.ant-btn-text .anticon) {
  font-size: 10px;
}
.work-approval-error {
  margin-top: 10px;
}
.work-approval-actions {
  max-height: min(36vh, 300px);
  margin-top: 12px;
  overflow: auto;
}
.work-approval-action {
  padding: 10px 12px;
  border: 1px solid var(--gray-200);
  border-radius: 10px;
  background: var(--gray-25);
}
.work-approval-action + .work-approval-action {
  margin-top: 8px;
}
.work-approval-action__heading {
  color: var(--color-text);
  font-size: 13px;
  font-weight: 600;
}
.work-approval-params {
  display: grid;
  gap: 8px;
  margin: 8px 0 0;
  font-size: 13px;
}
.work-approval-params > div {
  display: grid;
  grid-template-columns: minmax(70px, auto) minmax(0, 1fr);
  gap: 10px;
}
.work-approval-params dt {
  color: var(--color-text-tertiary);
}
.work-approval-params dd {
  max-height: 100px;
  margin: 0;
  overflow: auto;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
  color: var(--color-text);
}
.work-approval-command {
  margin-top: 8px;
  overflow: hidden;
  border: 1px solid var(--gray-200);
  border-radius: 8px;
  background: var(--bg-container);
}
.work-approval-command__label {
  padding: 6px 10px;
  border-bottom: 1px solid var(--gray-150);
  background: var(--gray-50);
  color: var(--color-text-tertiary);
  font-size: 12px;
}
.work-approval-command pre {
  max-height: 160px;
  padding: 9px 10px;
  margin: 0;
  overflow: auto;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
  color: var(--color-text);
  font-family: var(--workspace-font-mono);
  font-size: 12px;
  line-height: 1.6;
}
@media (max-width: 600px) {
  .work-approval-card {
    padding: 10px;
  }
  .work-approval-controls {
    width: 100%;
  }
  .work-approval-controls :deep(.ant-btn) {
    padding-inline: 8px;
  }
}
</style>
