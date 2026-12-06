<script setup lang="ts">
import { Alert as AAlert, Button as AButton } from 'ant-design-vue'

withDefaults(
  defineProps<{ detail?: string; busy?: boolean; canConfirm?: boolean; disabled?: boolean }>(),
  { detail: '', busy: false, canConfirm: true, disabled: false }
)
const emit = defineEmits<{ confirm: [] }>()
</script>

<template>
  <AAlert
    type="warning"
    message="提交结果待确认，将使用原请求标识核对。"
    :description="detail || undefined"
    show-icon
  >
    <template v-if="canConfirm" #action>
      <AButton size="small" :loading="busy" :disabled="disabled" @click="emit('confirm')"
        >确认原请求</AButton
      >
    </template>
  </AAlert>
</template>
