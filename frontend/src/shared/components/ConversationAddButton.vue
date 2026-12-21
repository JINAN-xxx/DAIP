<script setup lang="ts">
import { LoadingOutlined, PlusOutlined } from '@ant-design/icons-vue'

withDefaults(
  defineProps<{ disabled: boolean; open: boolean; uploading?: boolean; label?: string }>(),
  {
    uploading: false,
    label: '添加附件或技能'
  }
)
const emit = defineEmits<{ toggle: [] }>()
</script>

<template>
  <button
    type="button"
    class="conversation-add-button"
    :class="{ 'is-open': open }"
    :disabled="disabled"
    :aria-label="label"
    :title="label"
    :aria-expanded="open"
    @click="emit('toggle')"
  >
    <LoadingOutlined v-if="uploading" spin aria-hidden="true" />
    <PlusOutlined v-else aria-hidden="true" />
  </button>
</template>

<style scoped>
.conversation-add-button {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: var(--gray-100);
  color: var(--color-text-secondary);
  font-size: 17px;
  cursor: pointer;
}
.conversation-add-button:not(:disabled):hover,
.conversation-add-button.is-open {
  background: var(--main-100);
  color: var(--main-color);
}
.conversation-add-button:disabled {
  opacity: 0.5;
  cursor: default;
}
</style>
