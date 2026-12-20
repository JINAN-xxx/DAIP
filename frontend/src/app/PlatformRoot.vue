<script setup lang="ts">
import { defineAsyncComponent, h } from 'vue'
import { RouterView, useRoute } from 'vue-router'
import { ConfigProvider as AConfigProvider } from 'ant-design-vue'
import zhCN from 'ant-design-vue/es/locale/zh_CN'
import { lightTheme } from '../shared/theme.ts'

const route = useRoute()
const WorkspaceShell = defineAsyncComponent({
  loader: () => import('./App.vue'),
  loadingComponent: () =>
    h('div', { class: 'startup-loading', role: 'status' }, '正在连接工作空间'),
  errorComponent: () =>
    h(
      'div',
      { class: 'startup-loading' },
      h('button', { type: 'button', onClick: () => window.location.reload() }, '重新加载工作空间')
    )
})
</script>
<template>
  <AConfigProvider :theme="lightTheme" :locale="zhCN">
    <RouterView v-if="route.meta.public" />
    <WorkspaceShell v-else />
  </AConfigProvider>
</template>
