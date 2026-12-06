<script setup lang="ts">
import { Alert as AAlert } from 'ant-design-vue'
defineProps<{ error: string }>()
</script>

<template>
  <AAlert
    class="list-refresh-warning"
    type="warning"
    message="刷新失败，当前列表可能已过期"
    :description="error"
    show-icon
  />
</template>

<style scoped>
.list-refresh-warning {
  margin-bottom: 12px;
}
</style>
