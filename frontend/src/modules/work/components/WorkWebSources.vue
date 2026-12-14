<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import { DownOutlined, ExportOutlined, GlobalOutlined } from '@ant-design/icons-vue'
import type { WorkWebSource } from '../api/index.ts'

const props = defineProps<{ sources: WorkWebSource[] }>()
const previewCount = 3
const expanded = ref(false)
const listId = useId()
const remaining = computed(() => props.sources.length - previewCount)
const visibleSources = computed(() => {
  const sources = expanded.value ? props.sources : props.sources.slice(0, previewCount)
  return sources.map((source) => ({
    ...source,
    site: source.siteName || new URL(source.url).hostname
  }))
})
</script>

<template>
  <section v-if="sources.length" class="work-web-sources" aria-label="网页来源">
    <p class="work-web-sources__heading">
      <GlobalOutlined aria-hidden="true" />
      <span>网页来源 · {{ sources.length }}</span>
    </p>
    <ul :id="listId" class="work-web-sources__list">
      <li v-for="source in visibleSources" :key="source.url">
        <a
          class="work-web-sources__link"
          :href="source.url"
          :aria-label="source.title"
          target="_blank"
          rel="noopener noreferrer"
        >
          <span class="work-web-sources__page">
            <span class="work-web-sources__title" :title="source.title">{{ source.title }}</span>
            <span class="work-web-sources__site">{{ source.site }}</span>
          </span>
          <ExportOutlined class="work-web-sources__external" aria-hidden="true" />
        </a>
      </li>
    </ul>
    <button
      v-if="remaining > 0"
      type="button"
      class="work-web-sources__toggle"
      :aria-controls="listId"
      :aria-expanded="expanded"
      @click="expanded = !expanded"
    >
      {{ expanded ? '收起来源' : '查看其余 ' + remaining + ' 条' }}
      <DownOutlined aria-hidden="true" />
    </button>
  </section>
</template>

<style scoped>
.work-web-sources {
  box-sizing: border-box;
  width: min(100%, 34rem);
  margin-block: 12px 8px;
  padding: 8px;
  border: 1px solid var(--gray-200);
  border-radius: var(--workspace-radius-panel);
  background: var(--gray-25);
  font-size: 13px;
}
.work-web-sources__heading {
  display: flex;
  align-items: center;
  gap: 7px;
  margin: 0;
  padding: 4px 8px 6px;
  color: var(--color-text-secondary);
  font-size: 12px;
  font-weight: 600;
}
.work-web-sources__list {
  display: grid;
  gap: 2px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.work-web-sources__link {
  display: flex;
  min-height: 44px;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 5px 8px;
  border-radius: 6px;
  color: var(--color-text);
  text-decoration: none;
}
.work-web-sources__page {
  display: grid;
  min-width: 0;
}
.work-web-sources__title {
  display: -webkit-box;
  overflow: hidden;
  overflow-wrap: anywhere;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  line-height: 1.4;
  font-weight: 600;
}
.work-web-sources__site {
  overflow: hidden;
  color: var(--color-text-secondary);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.work-web-sources__external {
  flex: none;
  color: var(--color-text-secondary);
}
.work-web-sources__toggle {
  display: inline-flex;
  min-height: 32px;
  align-items: center;
  gap: 6px;
  margin-top: 4px;
  padding: 0 8px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--main-700);
  font: inherit;
  cursor: pointer;
}
.work-web-sources__toggle[aria-expanded='true'] :deep(.anticon) {
  transform: rotate(180deg);
}
.work-web-sources__link:hover,
.work-web-sources__toggle:hover {
  background: var(--main-50);
  color: var(--main-800);
}
.work-web-sources__link:focus-visible,
.work-web-sources__toggle:focus-visible {
  outline: 2px solid var(--main-700);
  outline-offset: -2px;
}
</style>
