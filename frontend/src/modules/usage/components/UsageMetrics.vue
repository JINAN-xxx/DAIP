<script setup lang="ts">
defineProps<{ items: { label: string; value: string }[] }>()
</script>

<template>
  <dl class="usage-metrics">
    <div v-for="item in items" :key="item.label" class="usage-metric">
      <dt>{{ item.label }}</dt>
      <dd>{{ item.value }}</dd>
    </div>
  </dl>
</template>

<style scoped>
.usage-metrics {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 136px), 1fr));
  gap: 12px;
  margin: 0;
}
.usage-metric {
  min-width: 0;
  padding: 14px 16px;
  border: 1px solid var(--gray-150);
  border-radius: 12px;
  background: var(--bg-container);
}
.usage-metric:first-child {
  background: var(--main-30);
  border-color: var(--main-100);
}
dt {
  color: var(--color-text-secondary);
  font-size: 13px;
}
dd {
  margin: 6px 0 0;
  font-size: 24px;
  line-height: 1.25;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.usage-metric:first-child dd {
  color: var(--main-900);
}
</style>
