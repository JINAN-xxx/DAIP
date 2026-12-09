<script setup lang="ts">
import WorkspaceDropdown from '../../../shared/components/WorkspaceDropdown.vue'
import { Button as AButton, Menu as AMenu, MenuItem as AMenuItem } from 'ant-design-vue'
import {
  DeleteOutlined,
  DollarOutlined,
  EditOutlined,
  EllipsisOutlined,
  ExperimentOutlined,
  PauseCircleOutlined,
  PlayCircleOutlined
} from '@ant-design/icons-vue'
import type { ChatModel } from '../api/index.ts'

const props = withDefaults(
  defineProps<{
    model: ChatModel
    canWrite: boolean
    canUpdate?: boolean | undefined
    canDelete?: boolean | undefined
    canToggle?: boolean | undefined
    canReadRates: boolean
    canTest: boolean
    mutating?: boolean
    testDisabled?: boolean
  }>(),
  {
    mutating: false,
    testDisabled: false,
    canUpdate: undefined,
    canDelete: undefined,
    canToggle: undefined
  }
)
const emit = defineEmits<{
  edit: []
  rates: []
  test: []
  control: [action: 'enable' | 'disable' | 'delete']
}>()
function edit(): void {
  if ((props.canUpdate ?? props.canWrite) && !props.mutating) emit('edit')
}
function rates(): void {
  if (props.canReadRates && !props.mutating) emit('rates')
}
function test(): void {
  if (props.canTest && !props.mutating && props.model.enabled && !props.testDisabled) emit('test')
}
function control(action: 'enable' | 'disable' | 'delete'): void {
  if (
    (action === 'delete'
      ? (props.canDelete ?? props.canWrite)
      : (props.canToggle ?? props.canWrite)) &&
    !props.mutating
  )
    emit('control', action)
}
</script>

<template>
  <div v-if="canWrite || canReadRates || canTest" class="model-actions">
    <div class="desktop-actions">
      <AButton
        v-if="canUpdate ?? canWrite"
        type="link"
        size="small"
        aria-label="编辑模型"
        :disabled="mutating"
        @click="edit"
        >编辑</AButton
      >
      <AButton
        v-if="canReadRates"
        type="link"
        size="small"
        aria-label="费率配置"
        :disabled="mutating"
        @click="rates"
        >费率</AButton
      >
      <AButton
        v-if="canTest"
        type="link"
        size="small"
        aria-label="测试模型"
        :disabled="mutating || !model.enabled || testDisabled"
        @click="test"
        >测试</AButton
      >
    </div>
    <WorkspaceDropdown :trigger="['click']" :disabled="mutating">
      <AButton type="text" aria-label="更多操作" :disabled="mutating"><EllipsisOutlined /></AButton>
      <template #overlay>
        <AMenu>
          <AMenuItem v-if="canUpdate ?? canWrite" :disabled="mutating" @click="edit"
            ><EditOutlined aria-hidden="true" />编辑模型</AMenuItem
          >
          <AMenuItem v-if="canReadRates" :disabled="mutating" @click="rates"
            ><DollarOutlined aria-hidden="true" />费率配置</AMenuItem
          >
          <AMenuItem
            v-if="canTest"
            :disabled="mutating || !model.enabled || testDisabled"
            @click="test"
            ><ExperimentOutlined aria-hidden="true" />测试模型</AMenuItem
          >
          <AMenuItem
            v-if="canToggle ?? canWrite"
            :disabled="mutating"
            @click="control(model.enabled ? 'disable' : 'enable')"
            ><PauseCircleOutlined v-if="model.enabled" aria-hidden="true" /><PlayCircleOutlined
              v-else
              aria-hidden="true"
            />{{ model.enabled ? '停用' : '启用' }}</AMenuItem
          >
          <AMenuItem
            v-if="canDelete ?? canWrite"
            danger
            :disabled="mutating"
            @click="control('delete')"
            ><DeleteOutlined aria-hidden="true" />删除模型</AMenuItem
          >
        </AMenu>
      </template>
    </WorkspaceDropdown>
  </div>
</template>

<style scoped>
.model-actions,
.desktop-actions {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 4px;
}
.desktop-actions :deep(.ant-btn) {
  height: 28px;
  padding-inline: 5px;
  font-size: 13px;
}
@media (max-width: 760px) {
  .desktop-actions {
    display: none;
  }
}
</style>
