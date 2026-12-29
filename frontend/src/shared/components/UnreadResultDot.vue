<script setup lang="ts">
defineProps<{ id: string }>()
</script>

<template>
  <span :id="id" class="unread-result-dot" role="img" aria-label="有新结果" />
</template>

<style scoped>
.unread-result-dot {
  display: inline-block;
  flex: none;
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--main-600);
}
</style>
