<script setup lang="ts">
import { Menu as AMenu, MenuItem as AMenuItem } from 'ant-design-vue'
import { DownOutlined, SafetyCertificateOutlined } from '@ant-design/icons-vue'
import WorkspaceDropdown from '../../../shared/components/WorkspaceDropdown.vue'
import type { WorkApprovalMode } from '../api/index.ts'

const props = defineProps<{ mode: WorkApprovalMode; disabled: boolean }>()
const emit = defineEmits<{ change: [mode: WorkApprovalMode] }>()
const choices = [
  { value: 'confirm', label: '按需确认', description: '本轮首次运行代码或写入沙盒文件时确认' },
  { value: 'auto', label: '授权内自动', description: '本轮首次运行代码时确认，自动写入沙盒文件' }
] as const
</script>

<template>
  <WorkspaceDropdown :disabled="disabled">
    <template #default="{ open }">
      <button
        type="button"
        class="work-approval-mode"
        :class="{ 'is-auto': props.mode === 'auto', 'is-open': open }"
        :disabled="disabled"
        aria-label="任务执行模式"
        aria-haspopup="menu"
        :aria-expanded="open"
      >
        <SafetyCertificateOutlined aria-hidden="true" class="work-approval-mode__icon" />
        <span>{{ props.mode === 'auto' ? '授权内自动' : '按需确认' }}</span>
        <DownOutlined aria-hidden="true" class="work-approval-mode__arrow" />
      </button>
    </template>
    <template #overlay>
      <AMenu :selected-keys="[props.mode]">
        <AMenuItem
          v-for="choice in choices"
          :key="choice.value"
          @click="emit('change', choice.value)"
        >
          <div class="work-approval-mode__choice">{{ choice.label }}</div>
          <div class="work-approval-mode__description">{{ choice.description }}</div>
        </AMenuItem>
      </AMenu>
    </template>
  </WorkspaceDropdown>
</template>

<style scoped>
.work-approval-mode {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  gap: 5px;
  height: 32px;
  padding: 0 7px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--color-text-secondary);
  font: inherit;
  font-size: 13px;
  white-space: nowrap;
  cursor: pointer;
}
.work-approval-mode.is-auto {
  color: var(--color-warning-900);
}
.work-approval-mode:not(:disabled):hover,
.work-approval-mode.is-open {
  background: var(--main-100);
}
.work-approval-mode:disabled {
  opacity: 0.5;
  cursor: default;
}
.work-approval-mode__arrow {
  font-size: 10px;
}
.work-approval-mode__choice {
  font-weight: 500;
}
.work-approval-mode__description {
  color: var(--color-text-secondary);
  font-size: 12px;
  line-height: 1.6;
}
@media (max-width: 600px) {
  .work-approval-mode {
    gap: 3px;
    padding: 0 4px;
    font-size: 12px;
  }
  .work-approval-mode__icon {
    display: none;
  }
}
</style>
