<script setup lang="ts">
import { Switch as ASwitch } from 'ant-design-vue'
import type { ChatModel } from '../api/index.ts'
import { modelTypeLabel, modelCapacityLabel } from '../presentation.ts'
import ModelIdentityIcon from './ModelIdentityIcon.vue'

const props = defineProps<{
  models: ChatModel[]
  connectionLabels: Record<string, string>
  connectionIssues: Record<string, string>
  showConnection: boolean
  errors: Record<string, string>
  canWrite: boolean
  pending: Record<string, boolean>
}>()
const emit = defineEmits<{
  open: [model: ChatModel]
  toggle: [model: ChatModel]
}>()

function toggle(model: ChatModel): void {
  if (props.canWrite && !props.pending[model.id]) emit('toggle', model)
}
</script>

<template>
  <div class="model-catalog">
    <table class="model-catalog__table" aria-label="模型目录">
      <colgroup>
        <col />
        <col class="model-catalog__type" />
        <col v-if="showConnection" class="model-catalog__connection" />
        <col class="model-catalog__capacity" />
        <col class="model-catalog__enabled" />
      </colgroup>
      <thead>
        <tr>
          <th scope="col">模型名称</th>
          <th scope="col">类型</th>
          <th v-if="showConnection" scope="col">模型连接</th>
          <th scope="col">上下文依据</th>
          <th scope="col">启用状态</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="model in models" :key="model.id" class="model-item">
          <td>
            <button
              type="button"
              class="model-item__open"
              :aria-label="'查看模型详情：' + model.name"
              @click="emit('open', model)"
            >
              <ModelIdentityIcon :type="model.model_type" />
              <span class="model-item__text" :title="model.name">{{ model.name }}</span>
            </button>
            <p v-if="errors[model.id]" class="model-item__error" role="alert">
              {{ errors[model.id] }}
            </p>
          </td>
          <td>{{ modelTypeLabel(model.model_type) }}模型</td>
          <td v-if="showConnection">
            <span class="model-item__connection" :title="connectionLabels[model.id]">
              {{ connectionLabels[model.id] || '—' }}
            </span>
            <span v-if="connectionIssues[model.id]" class="model-item__connection-issue">
              {{ connectionIssues[model.id] }}
            </span>
          </td>
          <td>{{ model.model_type === 'chat' ? modelCapacityLabel(model) : '—' }}</td>
          <td>
            <ASwitch
              v-if="canWrite"
              size="small"
              :checked="model.enabled"
              :aria-label="'启用模型“' + model.name + '”'"
              :loading="pending[model.id] ?? false"
              :disabled="pending[model.id] ?? false"
              @change="toggle(model)"
            />
            <span v-else>{{ model.enabled ? '已启用' : '已停用' }}</span>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.model-catalog {
  min-width: 0;
  overflow: hidden;
  border: 1px solid var(--workspace-border);
  border-radius: var(--workspace-radius-panel);
  background: var(--bg-container);
  container-type: inline-size;
}
.model-catalog__table {
  width: 100%;
  table-layout: fixed;
  border-collapse: collapse;
  color: var(--color-text-secondary);
  font-size: 13px;
}
.model-catalog__type {
  width: 16%;
}
.model-catalog__connection {
  width: 22%;
}
.model-catalog__capacity {
  width: 19%;
}
.model-catalog__enabled {
  width: 12%;
}
.model-catalog__table th,
.model-catalog__table td {
  padding: 7px 16px;
  text-align: left;
}
.model-catalog__table th {
  height: 38px;
  background: var(--gray-25);
  font-size: 12px;
  font-weight: 500;
}
.model-catalog__table td {
  height: 44px;
  border-top: 1px solid var(--workspace-border);
  vertical-align: middle;
}
.model-item:hover,
.model-item:focus-within {
  background: var(--gray-25);
}
.model-item__open {
  display: flex;
  max-width: 100%;
  align-items: center;
  gap: 10px;
  padding: 0;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--color-text);
  font: inherit;
  font-size: 14px;
  font-weight: 500;
  text-align: left;
  cursor: pointer;
}
.model-item__open:focus-visible {
  outline: 2px solid var(--main-400);
  outline-offset: 3px;
}
.model-item__open .model-identity-icon {
  width: 28px;
  height: 28px;
  flex-basis: 28px;
  font-size: 15px;
}
.model-item__text,
.model-item__connection {
  display: block;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.model-item__connection-issue,
.model-item__error {
  display: block;
  margin: 2px 0 0;
  font-size: 12px;
  line-height: 18px;
  overflow-wrap: anywhere;
}
.model-item__connection-issue {
  color: var(--color-warning);
}
.model-item__error {
  color: var(--color-error);
}
@container (max-width: 640px) {
  .model-catalog__enabled {
    width: 15%;
  }
  .model-catalog__table th,
  .model-catalog__table td {
    padding-inline: 8px;
  }
}
</style>
