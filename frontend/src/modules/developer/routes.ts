import type { RouteRecordRaw } from 'vue-router'
export const developerRoutes: RouteRecordRaw[] = [
  {
    path: '/developer',
    alias: '/ai/application',
    name: 'developer',
    component: () => import('./views/ApplicationsView.vue'),
    meta: { resourceLayout: true, title: '开发接入', navigation: true }
  }
]
