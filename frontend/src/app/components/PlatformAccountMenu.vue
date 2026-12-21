<script setup lang="ts">
import WorkspaceDropdown from '../../shared/components/WorkspaceDropdown.vue'
import { computed } from 'vue'
import { Avatar as AAvatar, Menu as AMenu, MenuItem as AMenuItem } from 'ant-design-vue'
import {
  DownOutlined,
  FileTextOutlined,
  LogoutOutlined,
  SettingOutlined,
  UserOutlined
} from '@ant-design/icons-vue'
import { identity } from '../../modules/identity/public.ts'
import { canAccessAdmin } from '../../modules/admin/public.ts'
import { RouterLink } from 'vue-router'
import PlatformNotices from './PlatformNotices.vue'
withDefaults(
  defineProps<{ leaving: boolean; variant?: 'topbar' | 'sidebar'; collapsed?: boolean }>(),
  { variant: 'topbar', collapsed: false }
)
const emit = defineEmits<{ logout: [] }>()
const displayName = computed(
  () => identity.value?.display_name.trim() || identity.value?.username || ''
)
const avatarLetter = computed(() => [...displayName.value][0]?.toUpperCase())

function resolveGuideUrl(configuredUrl: string | undefined) {
  if (configuredUrl?.trim()) {
    try {
      const url = new URL(configuredUrl)
      if (url.protocol === 'https:' || url.protocol === 'http:') return url.href
    } catch {
      // A malformed deployment setting should leave the default entry usable.
    }
  }
  return '/guide/intro/index.html?v=2'
}

const guideUrl = resolveGuideUrl(import.meta.env.VITE_GUIDE_URL)
</script>
<template>
  <div class="platform-account-menu" :class="[variant, { collapsed }]" aria-label="账户与通知">
    <template v-if="variant === 'topbar'">
      <PlatformNotices />
    </template>
    <WorkspaceDropdown v-else :trigger="['click']" placement="topRight">
      <button
        type="button"
        class="platform-account-menu__profile"
        aria-label="用户菜单"
        :disabled="leaving"
      >
        <AAvatar :size="30">{{ avatarLetter }}</AAvatar>
        <span v-if="!collapsed" class="platform-account-menu__identity"
          ><strong :title="displayName">{{ displayName }}</strong
          ><small>{{ identity?.is_admin ? '超级管理员' : '用户' }}</small></span
        >
        <DownOutlined v-if="!collapsed" class="platform-account-menu__chevron" />
      </button>
      <template #overlay
        ><AMenu
          ><AMenuItem disabled>
            <span class="platform-account-menu__name" :title="displayName">{{
              displayName
            }}</span> </AMenuItem
          ><AMenuItem key="profile"
            ><RouterLink to="/profile"
              ><UserOutlined aria-hidden="true" />个人资料</RouterLink
            ></AMenuItem
          ><AMenuItem v-if="canAccessAdmin(identity)" key="admin"
            ><RouterLink to="/admin"
              ><SettingOutlined aria-hidden="true" />后台管理</RouterLink
            ></AMenuItem
          ><AMenuItem key="guide"
            ><a :href="guideUrl" target="_blank" rel="noopener noreferrer"
              ><FileTextOutlined aria-hidden="true" />平台说明</a
            ></AMenuItem
          ><AMenuItem key="logout" @click="emit('logout')"
            ><LogoutOutlined aria-hidden="true" />退出登录</AMenuItem
          ></AMenu
        ></template
      >
    </WorkspaceDropdown>
  </div>
</template>
<style scoped>
.platform-account-menu {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}
.platform-account-menu__icon {
  display: inline-flex;
  justify-content: center;
  align-items: center;
  width: 30px;
  height: 32px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--color-text-secondary);
  font-size: 18px;
  cursor: pointer;
}
.platform-account-menu__icon:hover {
  background: var(--gray-50);
  color: var(--main-color);
}
.platform-account-menu__icon:disabled {
  opacity: 0.45;
  cursor: default;
}
.platform-account-menu__profile {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-height: 42px;
  padding: 2px 4px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--color-text);
  font: inherit;
  text-align: left;
  cursor: pointer;
}
.platform-account-menu__profile:hover {
  background: var(--gray-50);
}
.platform-account-menu__profile :deep(.ant-avatar) {
  flex-shrink: 0;
  background: var(--main-50);
  color: var(--main-color);
}
.platform-account-menu__identity {
  display: flex;
  flex: 1;
  flex-direction: column;
  min-width: 0;
  gap: 2px;
}
.platform-account-menu__identity strong,
.platform-account-menu__name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.platform-account-menu__identity strong {
  font-size: 14px;
  font-weight: 500;
}
.platform-account-menu__name {
  display: block;
  max-width: min(240px, 65vw);
}
.platform-account-menu__identity small {
  color: var(--color-text-tertiary);
  font-size: 12px;
}
.platform-account-menu__chevron {
  color: var(--color-text-tertiary);
  font-size: 11px;
}
.sidebar {
  width: 100%;
}
.collapsed .platform-account-menu__profile {
  justify-content: center;
  padding: 0;
}
.platform-account-menu button:focus-visible {
  outline: 2px solid var(--main-color);
  outline-offset: 2px;
}
</style>
