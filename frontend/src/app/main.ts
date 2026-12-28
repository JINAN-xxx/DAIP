import { createApp, watch } from 'vue'
import 'ant-design-vue/dist/reset.css'
import '../shared/styles/console-tokens.css'
import '../shared/styles/workspace.scss'
import '../shared/styles/daip.scss'
import '../shared/styles.css'
import '../shared/styles/feedback.css'
import { clearAssistantPendingExcept } from '../modules/agents/public.ts'
import {
  clearIdentity,
  identity,
  restoreIdentity,
  setIdentitySessionBoundary
} from '../modules/identity/public.ts'
import { http } from '../shared/http.ts'
import { migrateBrandStorage } from '../shared/storageBrand.ts'
import { initializeLightTheme } from '../shared/theme.ts'
import PlatformRoot from './PlatformRoot.vue'
import { router } from './router.ts'
import { accessRedirect } from './access.ts'
migrateBrandStorage()
initializeLightTheme()
setIdentitySessionBoundary(clearAssistantPendingExcept)
http.bindAccount(
  () => identity.value?.id,
  () => void restoreIdentity(true).catch(() => undefined)
)
http.setUnauthorizedHandler(() => {
  const hadUser = Boolean(identity.value)
  clearIdentity()
  const route = router.currentRoute.value
  if (hadUser && !route.meta.public)
    void router.replace({ path: '/login', query: { redirect: route.fullPath, reauth: '1' } })
})
let lastDeniedRefresh = 0
http.setForbiddenHandler(() => {
  if (!identity.value || Date.now() - lastDeniedRefresh < 1000) return
  lastDeniedRefresh = Date.now()
  void restoreIdentity(true).catch(() => undefined)
})
window.addEventListener('focus', () => {
  if (identity.value) void restoreIdentity(true).catch(() => undefined)
})
watch(identity, (current, previous) => {
  if (
    current &&
    previous &&
    (current.id !== previous.id ||
      current.is_admin !== previous.is_admin ||
      JSON.stringify(current.permissions) !== JSON.stringify(previous.permissions))
  ) {
    const destination = accessRedirect(router.currentRoute.value, current)
    if (destination) void router.replace(destination)
  }
})
window.setInterval(() => {
  if (identity.value && document.visibilityState === 'visible')
    void restoreIdentity().catch(() => undefined)
}, 30000)
const app = createApp(PlatformRoot)
app.use(router)
void router.isReady().then(
  () => app.mount('#app'),
  () => {
    const loading = document.querySelector('#app > .startup-loading')
    if (loading) loading.textContent = '页面加载失败，请刷新重试'
    window.dispatchEvent(new Event('platform:startup-failure'))
  }
)
