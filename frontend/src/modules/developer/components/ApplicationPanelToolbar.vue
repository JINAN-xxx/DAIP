<template>
  <div class="application-panel-toolbar">
    <div class="panel-summary"><slot /></div>
    <div v-if="$slots.actions" class="panel-actions"><slot name="actions" /></div>
  </div>
</template>

<style scoped>
.application-panel-toolbar {
  display: flex;
  min-height: 52px;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px 16px;
  padding: 8px 16px;
  border-bottom: 1px solid var(--gray-150);
}

.panel-summary {
  flex: 1 1 180px;
  min-width: 0;
  color: var(--color-text-secondary);
  font-size: var(--workspace-font-size-helper);
  line-height: var(--workspace-line-height);
  overflow-wrap: anywhere;
}

.panel-actions {
  display: flex;
  max-width: 100%;
  align-items: center;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: 8px;
  margin-inline-start: auto;
}

@media (max-width: 640px) {
  .panel-summary {
    flex-basis: 120px;
  }
}
</style>
