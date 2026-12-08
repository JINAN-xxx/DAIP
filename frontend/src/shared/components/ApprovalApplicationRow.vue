<script setup lang="ts">
import { computed } from 'vue'
import { DownOutlined } from '@ant-design/icons-vue'

const props = defineProps<{
  name: string
  status: string
  version: string | number
  owner: string
  createdAt: string
  reviewer: string
  reviewerUsername: string
  reviewedAt: string
  expanded: boolean
  disabled?: boolean
}>()
const emit = defineEmits<{ toggle: [] }>()

const labels: Record<string, string> = {
  pending: '待审批',
  approved: '已通过',
  rejected: '已驳回',
  withdrawn: '已撤回'
}
const dateFormat = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  hourCycle: 'h23'
})
function formatDateTime(value: string): string {
  if (!value) return ''
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? '' : dateFormat.format(date)
}
const submittedAt = computed(() => formatDateTime(props.createdAt))
const decisionAt = computed(() =>
  props.status === 'approved' || props.status === 'rejected' ? formatDateTime(props.reviewedAt) : ''
)
const reviewerLabel = computed(() => {
  if (!props.reviewer) return props.reviewerUsername || '未记录'
  if (!props.reviewerUsername || props.reviewerUsername === props.reviewer) return props.reviewer
  return props.reviewer + '（' + props.reviewerUsername + '）'
})
</script>

<template>
  <button
    type="button"
    class="approval-row"
    :aria-expanded="expanded"
    :disabled="disabled"
    @click="emit('toggle')"
  >
    <span class="approval-row__name">{{ name }}</span>
    <span class="approval-row__status" :class="'approval-row__status--' + status">{{
      labels[status] ?? '未知状态'
    }}</span>
    <span class="approval-row__metadata">
      <span>版本 {{ version }}</span>
      <span v-if="owner" class="approval-row__owner" :title="owner">{{ owner }}</span>
      <time v-if="submittedAt" :datetime="createdAt">提交于 {{ submittedAt }}</time>
      <span v-if="decisionAt || reviewer" class="approval-row__owner"
        >{{ status === 'rejected' ? '驳回人' : '审批人' }} {{ reviewerLabel }}</span
      >
      <time v-if="decisionAt" :datetime="reviewedAt">
        {{ status === 'rejected' ? '驳回于' : '审批于' }} {{ decisionAt }}
      </time>
    </span>
    <DownOutlined class="approval-row__chevron" aria-hidden="true" />
  </button>
</template>

<style scoped>
.approval-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) max-content 14px;
  grid-template-areas:
    'name status chevron'
    'metadata metadata chevron';
  align-items: center;
  gap: 4px 12px;
  width: 100%;
  padding: 10px 12px;
  border: 1px solid var(--gray-150);
  border-radius: 8px;
  background: var(--bg-container);
  color: var(--color-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.approval-row:hover:not(:disabled) {
  background: var(--gray-25);
  border-color: var(--gray-200);
}
.approval-row[aria-expanded='true'] {
  background: var(--main-30);
  border-color: var(--main-200);
}
.approval-row:focus-visible {
  outline: 2px solid var(--main-600);
  outline-offset: 2px;
}
.approval-row:disabled {
  cursor: default;
}
.approval-row__name {
  grid-area: name;
  line-height: 1.45;
  font-weight: 600;
  overflow-wrap: anywhere;
}
.approval-row__metadata {
  grid-area: metadata;
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 2px 12px;
  color: var(--gray-700);
  font-size: 12px;
  line-height: 1.5;
}
.approval-row__owner {
  min-width: 0;
  overflow-wrap: anywhere;
}
.approval-row__status {
  grid-area: status;
  justify-self: end;
  padding: 1px 8px;
  border-radius: 999px;
  background: var(--gray-100);
  color: var(--gray-700);
  font-size: 12px;
  line-height: 18px;
  white-space: nowrap;
}
.approval-row__status--pending {
  background: var(--color-warning-50);
  color: var(--color-warning-900);
}
.approval-row__status--approved {
  background: var(--color-success-50);
  color: var(--color-success-700);
}
.approval-row__status--rejected {
  background: var(--color-error-50);
  color: var(--color-error-700);
}
.approval-row__chevron {
  grid-area: chevron;
  color: var(--gray-700);
  font-size: 12px;
}
.approval-row[aria-expanded='true'] .approval-row__chevron {
  transform: rotate(180deg);
}
</style>
