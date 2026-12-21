<script setup lang="ts">
import { PaperClipOutlined } from '@ant-design/icons-vue'

defineProps<{ disabled: boolean }>()
const emit = defineEmits<{ attach: [] }>()
</script>

<template>
  <div class="conversation-add-actions">
    <div class="conversation-add-actions__heading">添加</div>
    <button
      type="button"
      :disabled="disabled"
      class="conversation-add-actions__item"
      @click="emit('attach')"
    >
      <PaperClipOutlined aria-hidden="true" />
      <span>添加附件</span>
    </button>
  </div>
</template>

<style scoped>
.conversation-add-actions__heading {
  padding: 3px 10px 5px;
  color: var(--color-text-tertiary);
  font-size: 12px;
}
.conversation-add-actions__item {
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  min-height: 36px;
  padding: 6px 10px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: var(--color-text);
  font: inherit;
  font-size: 14px;
  text-align: left;
  cursor: pointer;
}
.conversation-add-actions__item:disabled {
  opacity: 0.5;
  cursor: default;
}
.conversation-add-actions__item:not(:disabled):hover {
  background: var(--gray-50);
}
</style>
