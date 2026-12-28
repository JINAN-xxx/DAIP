import { createRouter, createWebHistory } from 'vue-router'
import { chatRoutes } from '../modules/chat/routes.ts'
import { identity, restoreIdentity, loginDestination } from '../modules/identity/public.ts'
import { identityRoutes } from '../modules/identity/routes.ts'
import { modelRoutes } from '../modules/models/routes.ts'
import { usageRoutes } from '../modules/usage/routes.ts'
import { developerRoutes } from '../modules/developer/public.ts'
import { skillRoutes } from '../modules/skills/public.ts'
import { agentRoutes } from '../modules/agents/public.ts'
import { workRoutes } from '../modules/work/public.ts'
import { knowledgeRoutes } from '../modules/knowledge/public.ts'
import { adminRoutes } from '../modules/admin/public.ts'
import { mcpRoutes } from '../modules/mcp/routes.ts'
import { firstModulePath } from '../shared/platformAccess.ts'
import { accessRedirect } from './access.ts'
import { errorMessage } from '../shared/http.ts'
declare module 'vue-router' {
  interface RouteMeta {
    title?: string
    public?: boolean
    admin?: boolean
    navigation?: boolean
    activeMenu?: string
    console?: boolean
    permission?: string
    anyPermissions?: readonly string[]
    reuseByParam?: string
    conversationLayout?: boolean
    resourceLayout?: boolean
    viewKey?: string
  }
}
export const router = createRouter({
  history: createWebHistory(),
  routes: [
    {
      path: '/overview',
      name: 'overview',
      component: () => import('./views/OverviewView.vue'),
      meta: { title: '工作台' }
    },
    ...identityRoutes,
    ...chatRoutes,
    ...modelRoutes,
    ...usageRoutes,
    ...developerRoutes,
    ...skillRoutes,
    ...agentRoutes,
    ...workRoutes,
    ...mcpRoutes,
    ...knowledgeRoutes,
    ...adminRoutes,
    {
      path: '/access',
      name: 'access',
      component: () => import('./views/NoAccessView.vue'),
      meta: { title: '功能访问' }
    },
    { path: '/', name: 'platform-entry', redirect: { name: 'access' } },
    { path: '/:pathMatch(.*)*', name: 'platform-unmatched', redirect: { name: 'access' } }
  ]
})
router.beforeEach(async (to) => {
  if (to.meta.public)
    return to.name === 'login' && identity.value ? loginDestination(to.query.redirect) : true
  let user
  try {
    user = await restoreIdentity()
  } catch (error) {
    return { path: '/login', query: { reason: errorMessage(error) } }
  }
  if (!user)
    return {
      path: '/login',
      query: { redirect: to.redirectedFrom?.fullPath ?? to.fullPath, reauth: '1' }
    }
  const entry = to.redirectedFrom?.name
  if (to.name === 'access' && (entry === 'platform-entry' || entry === 'platform-unmatched')) {
    // Route redirects are resolved before the first identity check.
    const destination = firstModulePath(user)
    if (destination !== to.path) return { path: destination, replace: true }
  }
  return accessRedirect(to, user) ?? true
})
router.afterEach((to) => {
  document.title = `${to.meta.title ?? '工作空间'} · DAIP`
})
