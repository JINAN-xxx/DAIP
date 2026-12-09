<script setup lang="ts">
import { DeleteOutlined } from '@ant-design/icons-vue'
import AdminRowActions from '../components/AdminRowActions.vue'
import AdminState from '../components/AdminState.vue'
import AdminToggle from '../components/AdminToggle.vue'
import { inject, computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  Modal as AModal,
  Modal,
  Tag as ATag,
  Switch as ASwitch,
  Checkbox as ACheckbox,
  Input as AInput,
  Textarea as ATextarea
} from 'ant-design-vue'
import { adminReadCacheKey } from '../readCache.ts'
import { identity } from '../../identity/public.ts'
import { hasAdminPermission, isActiveAdminPermission } from '../access.ts'
import { decodeRole, getPermissions } from '../api/index.ts'
import type { Permission, Role, RolePayload } from '../api/index.ts'
import { adminError, useCollection } from '../composables/useCollection.ts'
import AdminPage from '../components/AdminPage.vue'
import AdminDialog from '../components/AdminDialog.vue'
import ResourceTable from '../../../shared/components/ResourceTable.vue'
import { activeLabel } from '../presentation.ts'
const { rows, total, page, search, loading, error, saving, load, save, remove, find, changePage } =
  useCollection<Role, RolePayload>('roles', decodeRole)
const canManage = (role: Role): boolean =>
  role.system_key === null &&
  Boolean(
    identity.value?.is_admin ||
      role.permissions.every((code) => identity.value?.permissions?.includes(code))
  )
const readCache = inject(adminReadCacheKey, null)
const savedPermissions = readCache?.getResource<Permission[]>('permission-catalog')
const open = ref(false),
  editing = ref<Role | null>(null),
  preview = ref<Role | null>(null),
  formError = ref(''),
  permissions = ref<Permission[]>(
    (savedPermissions?.value ?? []).filter((item) => isActiveAdminPermission(item.code))
  ),
  permissionError = ref(''),
  permissionsLoading = ref(false)
const controller = new AbortController()
const form = reactive({
  name: '',
  permissions: [] as string[],
  is_active: true,
  remark: ''
})
interface PermissionModule {
  id: string
  title: string
  section: string
  description: string
  gate: Permission
  actions: Permission[]
}
const modules = computed<PermissionModule[]>(() =>
  permissions.value
    .filter((item) => item.kind === 'module' || item.code.endsWith(':enabled'))
    .map((gate) => ({
      id: gate.module ?? gate.code.slice(0, -8),
      title: gate.label,
      section: gate.section || (gate.code.startsWith('platform:') ? '平台功能' : '后台管理'),
      description: gate.description ?? '',
      gate,
      actions: permissions.value.filter(
        (item) =>
          item.parent === gate.code ||
          (item.kind !== 'module' &&
            item.code !== gate.code &&
            item.code.startsWith(gate.code.slice(0, -7)))
      )
    }))
)
const memberScopes = [
  'system:users:department_members',
  'system:users:department_members_tree',
  'system:users:department_members_all'
]
const memberScope = computed(() => memberScopes.find((code) => form.permissions.includes(code)))
const departmentUsageChoices = [
  { code: '', label: '关闭' },
  { code: 'platform:usage:department_usage', label: '仅本部门' },
  { code: 'platform:usage:department_usage_tree', label: '本部门及下级' }
]
const departmentUsageScopes = departmentUsageChoices.slice(1).map((option) => option.code)
const scopeCodes = [...memberScopes, ...departmentUsageScopes]
const departmentUsageScope = computed(
  () => departmentUsageScopes.find((code) => form.permissions.includes(code)) ?? ''
)
const nestedModules: Record<string, string> = {
  'platform:knowledge_settings': 'platform:knowledge',
  'ai:rates': 'platform:models',
  'ai:credits': 'platform:usage',
  'system:departments': 'system:users',
  'system:sessions': 'system:monitor',
  'system:logs': 'system:monitor'
}
const groups = computed(() =>
  modules.value
    .filter((module) => !nestedModules[module.id])
    .map((module) => ({
      id: module.id,
      title: module.id === 'system:monitor' ? '系统运维' : module.title,
      section: module.section,
      panels: [module, ...modules.value.filter((item) => nestedModules[item.id] === module.id)]
    }))
)
const moduleGroups = computed(() => {
  const sections = new Map<string, typeof groups.value>()
  for (const group of groups.value) {
    const section = sections.get(group.section)
    if (section) section.push(group)
    else sections.set(group.section, [group])
  }
  return [...sections].map(([title, items]) => ({ title, items }))
})
const selectedModuleId = ref('')
const moduleNav = ref<HTMLElement | null>(null)
const selectedGroup = computed(
  () =>
    groups.value.find((group) => group.id === selectedModuleId.value) ??
    groups.value.find((group) => group.panels.some(enabled)) ??
    groups.value[0]
)
watch(
  [moduleNav, selectedGroup],
  ([navigation]) => {
    const item = navigation?.querySelector<HTMLElement>('[aria-current="true"]')
    if (!navigation || !item || !navigation.clientHeight) return
    const bounds = navigation.getBoundingClientRect(),
      selected = item.getBoundingClientRect()
    if (selected.top < bounds.top) navigation.scrollTop += selected.top - bounds.top
    else if (selected.bottom > bounds.bottom)
      navigation.scrollTop += selected.bottom - bounds.bottom
  },
  { flush: 'post' }
)
const canGrant = computed(() => hasAdminPermission(identity.value, 'roles', 'grant'))
const selectedOperationCount = computed(
  () =>
    permissions.value.filter(
      (item) =>
        item.kind === 'action' &&
        !scopeCodes.includes(item.code) &&
        form.permissions.includes(item.code)
    ).length
)
function enabled(module: PermissionModule): boolean {
  return form.permissions.includes(module.gate.code)
}
function operations(module: PermissionModule): Permission[] {
  return module.actions.filter((item) => !scopeCodes.includes(item.code))
}
function selectedCount(module: PermissionModule): number {
  return operations(module).filter((item) => form.permissions.includes(item.code)).length
}
function changeMemberScope(module: PermissionModule, item: Permission): void {
  if (!enabled(module) || !form.permissions.includes('system:users:read') || !grantable(item))
    return
  form.permissions = [...form.permissions.filter((code) => !memberScopes.includes(code)), item.code]
}
function canChangeDepartmentUsageScope(module: PermissionModule, code: string): boolean {
  if (!enabled(module) || !canGrant.value || !form.permissions.includes('platform:usage:read'))
    return false
  const scope = code || departmentUsageScope.value
  return !scope || module.actions.some((item) => item.code === scope && grantable(item))
}
function changeDepartmentUsageScope(module: PermissionModule, code: string): void {
  if (!canChangeDepartmentUsageScope(module, code)) return
  form.permissions = form.permissions.filter(
    (permission) => !departmentUsageScopes.includes(permission)
  )
  if (code) form.permissions.push(code)
}
function grantable(item: Permission): boolean {
  return (
    canGrant.value &&
    !!identity.value &&
    (identity.value.is_admin || !!identity.value.permissions?.includes(item.code))
  )
}
function toggleModule(module: PermissionModule, value: unknown): void {
  if (!grantable(module.gate)) return
  form.permissions = form.permissions.filter((code) => code !== module.gate.code)
  if (value === true) form.permissions.push(module.gate.code)
}
function toggleAction(module: PermissionModule, item: Permission, value: boolean): void {
  if (!enabled(module) || !grantable(item)) return
  const read = module.actions.find((action) => action.action === 'read')
  if (value && read && !grantable(read)) return
  if (!value && item.action === 'read') {
    const codes = new Set(module.actions.map((action) => action.code))
    form.permissions = form.permissions.filter((code) => !codes.has(code))
    return
  }
  form.permissions = form.permissions.filter((code) => code !== item.code)
  if (value) {
    form.permissions.push(item.code)
    if (read && !form.permissions.includes(read.code)) form.permissions.push(read.code)
  }
}
function selectAll(module: PermissionModule, value: boolean): void {
  if (!enabled(module) || !canGrant.value) return
  const allowed = operations(module).filter(grantable)
  const codes = new Set(allowed.map((item) => item.code))
  if (!value && codes.has('system:users:read')) memberScopes.forEach((code) => codes.add(code))
  if (!value && codes.has('platform:usage:read'))
    departmentUsageScopes.forEach((code) => codes.add(code))
  form.permissions = form.permissions.filter((code) => !codes.has(code))
  if (value) form.permissions.push(...allowed.map((item) => item.code))
}
async function loadPermissions(): Promise<void> {
  permissionError.value = ''
  permissionsLoading.value = true
  const stamp = readCache?.stamp()
  try {
    permissions.value = await getPermissions(controller.signal)
    if (stamp) readCache?.setResource('permission-catalog', permissions.value, stamp)
  } catch (failure) {
    if (!controller.signal.aborted) permissionError.value = adminError(failure)
  } finally {
    if (!controller.signal.aborted) permissionsLoading.value = false
  }
}
function refresh(): void {
  void load()
  void loadPermissions()
}
onMounted(() => {
  void loadPermissions()
})
onBeforeUnmount(() => controller.abort())
function edit(role: Role | null = null): void {
  if (
    (!role && !hasAdminPermission(identity.value, 'roles', 'create')) ||
    (role && (!canEditRole.value || !canManage(role)))
  )
    return
  editing.value = role
  selectedModuleId.value = ''
  Object.assign(
    form,
    role
      ? {
          name: role.name,
          permissions: role.permissions.filter(isActiveAdminPermission),
          is_active: role.is_active,
          remark: role.remark
        }
      : { name: '', permissions: [], is_active: true, remark: '' }
  )
  formError.value = ''
  void loadPermissions()
  open.value = true
}
async function submit(): Promise<void> {
  if (saving.value) return
  if (
    editing.value
      ? !canEditRole.value || !canManage(editing.value)
      : !hasAdminPermission(identity.value, 'roles', 'create')
  )
    return
  if (!form.name.trim()) {
    formError.value = '请填写角色名称'
    return
  }
  if (form.permissions.includes('system:users:read') && !memberScope.value) {
    formError.value = '请选择一项用户管理范围'
    selectedModuleId.value = 'system:users'
    return
  }
  if (permissionError.value) {
    formError.value = '权限目录加载失败，请重试后保存'
    return
  }
  const body = {
    name: form.name.trim(),
    permissions: [...form.permissions],
    is_active: form.is_active,
    remark: form.remark
  }
  try {
    if (await save(editing.value, body)) open.value = false
  } catch (failure) {
    formError.value = adminError(failure)
  }
}
function confirmDelete(role: Role): void {
  if (!hasAdminPermission(identity.value, 'roles', 'delete')) return
  if (saving.value || !canManage(role)) return
  Modal.confirm({
    title: `删除角色“${role.name}”？`,
    content: '已分配给用户的角色无法删除，请先调整用户授权。',
    okText: '删除角色',
    okType: 'danger',
    cancelText: '取消',
    onOk: () => remove(role)
  })
}
function permissionSummary(role: Role): string {
  if (role.system_key === 'super_admin') return '全部功能与管理权限'
  const codes = new Set(role.permissions)
  return (
    modules.value
      .filter(
        (module) =>
          codes.has(module.gate.code) || module.actions.some((item) => codes.has(item.code))
      )
      .map(
        (module) =>
          `${module.title}（${codes.has(module.gate.code) ? module.actions.filter((item) => codes.has(item.code)).length + '项' : '已关闭'}）`
      )
      .join('、') || '暂无授权'
  )
}
const canEditRole = computed(() =>
  ['update', 'toggle', 'grant'].some((action) =>
    hasAdminPermission(identity.value, 'roles', action)
  )
)
const columns = [
  { title: '角色', key: 'role', width: 220 },
  { title: '权限', key: 'permissions', width: 300 },
  { title: '成员数', dataIndex: 'member_count', key: 'members', width: 90 },
  { title: '状态', key: 'status', width: 100 },
  { title: '备注', dataIndex: 'remark', key: 'remark', width: 180 },
  { title: '操作', key: 'actions', width: 110 }
]
</script>
<template>
  <AdminPage
    search-placeholder="搜索角色名称"
    title="角色权限"
    subtitle="角色授权控制系统与 AI 平台功能访问"
    :loading="loading"
    :error="error || permissionError"
    :total="total"
    :page="page"
    :search="search"
    :can-create="hasAdminPermission(identity, 'roles', 'create')"
    create-label="新建角色"
    @refresh="refresh"
    @create="edit()"
    @search="find"
    @page="changePage"
  >
    <ResourceTable
      :loading-delay="150"
      :columns="columns"
      :rows="rows"
      :loading="loading"
      empty-text="暂无角色"
      ><template #bodyCell="{ column, record }">
        <div v-if="column.key === 'role'" class="admin-primary">
          <strong>{{ record.name }}</strong>
          <ATag v-if="record.system_key" class="role-builtin" color="purple">系统内置</ATag>
        </div>
        <span v-else-if="column.key === 'permissions'">{{ permissionSummary(record) }}</span>
        <AdminState v-else-if="column.key === 'status'" :value="record.is_active" />
        <AdminRowActions
          v-else-if="column.key === 'actions' && record.system_key"
          :primary="{ key: 'preview', label: '查看' }"
          @select="preview = record"
        />
        <AdminRowActions
          v-else-if="
            column.key === 'actions' &&
            (canEditRole || hasAdminPermission(identity, 'roles', 'delete'))
          "
          :primary="
            canEditRole ? { key: 'edit', label: '编辑', disabled: !canManage(record) } : null
          "
          :more="[
            {
              key: 'delete',
              icon: DeleteOutlined,
              label: '删除',
              danger: true,
              disabled: !canManage(record) || !hasAdminPermission(identity, 'roles', 'delete')
            }
          ]"
          :busy="saving"
          @select="(key) => (key === 'edit' ? edit(record) : confirmDelete(record))"
        /> </template
    ></ResourceTable>
    <AdminDialog
      :open="open"
      :title="editing ? '编辑角色' : '新建角色'"
      :saving="saving"
      :loading="permissionsLoading"
      :error="formError"
      :width="860"
      @close="open = false"
      @save="submit"
    >
      <div class="role-fields">
        <label
          >角色名称<AInput
            v-model:value="form.name"
            :disabled="!!editing && !hasAdminPermission(identity, 'roles', 'update')"
            aria-label="角色名称"
            :maxlength="100"
        /></label>
        <AdminToggle
          v-model="form.is_active"
          :disabled="!!editing && !hasAdminPermission(identity, 'roles', 'toggle')"
          label="启用角色"
        />
      </div>
      <label
        >备注<ATextarea
          v-model:value="form.remark"
          :disabled="!!editing && !hasAdminPermission(identity, 'roles', 'update')"
          aria-label="备注"
          :rows="2"
          :maxlength="1000"
        />
      </label>
      <fieldset class="permission-list">
        <legend>
          功能权限 <span>已选 {{ selectedOperationCount }} 项操作</span>
        </legend>
        <div v-if="selectedGroup" class="permission-editor">
          <nav ref="moduleNav" class="permission-nav" aria-label="权限模块">
            <div v-for="group in moduleGroups" :key="group.title" class="permission-nav__group">
              <h3>{{ group.title }}</h3>
              <button
                v-for="module in group.items"
                :key="module.id"
                type="button"
                class="permission-nav__item"
                :aria-current="selectedGroup.id === module.id ? 'true' : undefined"
                @click="selectedModuleId = module.id"
              >
                <span>{{ module.title }}</span>
                <small :class="{ 'is-enabled': module.panels.some(enabled) }">{{
                  module.panels.some(enabled)
                    ? module.panels
                        .filter(enabled)
                        .reduce((count, panel) => count + selectedCount(panel), 0) + ' 项'
                    : module.panels.some((panel) => selectedCount(panel))
                      ? '已保留'
                      : '关闭'
                }}</small>
              </button>
            </div>
          </nav>
          <select
            class="permission-module-select"
            :value="selectedGroup.id"
            aria-label="权限模块"
            @change="selectedModuleId = ($event.target as HTMLSelectElement).value"
          >
            <optgroup v-for="group in moduleGroups" :key="group.title" :label="group.title">
              <option v-for="module in group.items" :key="module.id" :value="module.id">
                {{ module.title }}
              </option>
            </optgroup>
          </select>
          <div class="permission-panel">
            <section
              v-for="module in selectedGroup.panels"
              :key="module.id"
              class="permission-module"
              :aria-label="module.title"
            >
              <header class="permission-module__header">
                <h3>{{ module.title }}</h3>
                <div class="permission-module__toggle">
                  <span>启用模块</span>
                  <ASwitch
                    :checked="enabled(module)"
                    :aria-label="'开启' + module.title"
                    :disabled="!grantable(module.gate)"
                    @change="(value) => toggleModule(module, value)"
                  />
                </div>
              </header>
              <p v-if="module.description" class="permission-module__description">
                {{ module.description }}
              </p>
              <div class="permission-module__selection">
                <ACheckbox
                  :checked="
                    selectedCount(module) === operations(module).length && selectedCount(module) > 0
                  "
                  :indeterminate="
                    selectedCount(module) > 0 && selectedCount(module) < operations(module).length
                  "
                  :disabled="!enabled(module) || !canGrant || !operations(module).some(grantable)"
                  :aria-label="'全选' + module.title"
                  @change="(event) => selectAll(module, !!event.target.checked)"
                  >全选操作</ACheckbox
                >
                <span
                  >{{ enabled(module) || !selectedCount(module) ? '已选' : '已保留' }}
                  {{ selectedCount(module) }} / {{ operations(module).length }}</span
                >
              </div>
              <div class="permission-actions">
                <ACheckbox
                  v-for="item in operations(module)"
                  :key="item.code"
                  :checked="form.permissions.includes(item.code)"
                  :disabled="!enabled(module) || !grantable(item)"
                  :aria-label="module.title + '：' + item.label"
                  @change="(event) => toggleAction(module, item, !!event.target.checked)"
                  >{{ item.label }}</ACheckbox
                >
              </div>
              <fieldset v-if="module.id === 'system:users'" class="member-scope">
                <legend>用户管理范围</legend>
                <label
                  v-for="item in module.actions.filter((action) =>
                    memberScopes.includes(action.code)
                  )"
                  :key="item.code"
                >
                  <input
                    type="radio"
                    name="member-scope"
                    :checked="memberScope === item.code"
                    :disabled="
                      !enabled(module) ||
                      !form.permissions.includes('system:users:read') ||
                      !grantable(item)
                    "
                    @change="changeMemberScope(module, item)"
                  />
                  {{ item.label }}
                </label>
              </fieldset>
              <fieldset v-if="module.id === 'platform:usage'" class="member-scope">
                <legend>部门用量查看范围</legend>
                <label v-for="choice in departmentUsageChoices" :key="choice.code">
                  <input
                    type="radio"
                    name="department-usage-scope"
                    :checked="departmentUsageScope === choice.code"
                    :disabled="!canChangeDepartmentUsageScope(module, choice.code)"
                    @change="changeDepartmentUsageScope(module, choice.code)"
                  />
                  {{ choice.label }}
                </label>
              </fieldset>
              <p class="permission-module__hint">
                {{
                  enabled(module)
                    ? '勾选操作会自动授予查看权限。取消查看会清除本模块的操作。'
                    : '开启模块后可勾选操作。关闭时会保留已选操作。'
                }}
              </p>
            </section>
          </div>
        </div>
        <p v-else class="admin-muted">
          {{ permissionError || (permissionsLoading ? '正在加载权限目录' : '暂无可配置权限') }}
        </p>
      </fieldset>
    </AdminDialog>
    <AModal :open="Boolean(preview)" title="查看内置角色" :footer="null" @cancel="preview = null">
      <template v-if="preview">
        <p class="admin-muted">
          系统内置角色由系统维护，身份通过用户管理中的“超级管理员”开关管理。
        </p>
        <dl class="role-details">
          <dt>角色名称</dt>
          <dd>{{ preview.name }}</dd>
          <dt>权限</dt>
          <dd>{{ permissionSummary(preview) }}</dd>
          <dt>成员数</dt>
          <dd>{{ preview.member_count }}</dd>
          <dt>状态</dt>
          <dd>{{ activeLabel(preview.is_active) }}</dd>
          <dt>备注</dt>
          <dd>{{ preview.remark || '—' }}</dd>
        </dl>
      </template>
    </AModal>
  </AdminPage>
</template>
<style scoped>
.permission-list {
  padding: 0;
  border: 0;
  min-width: 0;
}
.permission-list legend {
  width: auto;
  margin: 0 0 10px;
  padding: 0;
  font-size: 14px;
  font-weight: 500;
}
.permission-list legend span {
  margin-inline-start: 10px;
  color: var(--color-text-secondary);
  font-size: 12px;
  font-weight: 400;
}
.role-fields {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 190px), 1fr));
  align-items: end;
  gap: 16px;
}
.permission-editor {
  display: grid;
  grid-template-columns: minmax(180px, 216px) minmax(0, 1fr);
  border: 1px solid var(--gray-150);
  border-radius: 10px;
  background: var(--bg-container);
}
.permission-nav {
  max-height: 360px;
  overflow: auto;
  padding: 12px 8px;
  border-inline-end: 1px solid var(--gray-150);
}
.permission-nav__group + .permission-nav__group {
  margin-top: 12px;
}
.permission-nav__group h3 {
  margin: 0 0 4px;
  padding-inline: 9px;
  color: var(--color-text-secondary);
  font-size: 12px;
  font-weight: 500;
}
.permission-nav__item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  width: 100%;
  min-height: 36px;
  padding: 4px 9px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--color-text);
  font: inherit;
  font-size: 13px;
  text-align: start;
  cursor: pointer;
}
.permission-nav__item span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.permission-nav__item small {
  flex-shrink: 0;
  color: var(--color-text-secondary);
}
.permission-nav__item[aria-current='true'],
.permission-nav__item:hover {
  background: var(--main-50);
  color: var(--main-700);
}
.permission-nav__item[aria-current='true'],
.permission-nav__item .is-enabled {
  font-weight: 500;
}
.permission-nav__item:focus-visible,
.permission-module-select:focus-visible {
  outline: 2px solid var(--main-500);
  outline-offset: -2px;
}
.permission-module-select {
  display: none;
}
.permission-panel {
  min-width: 0;
}
.permission-module + .permission-module {
  border-top: 1px solid var(--gray-150);
}
.member-scope {
  display: flex;
  flex-wrap: wrap;
  gap: 8px 16px;
  margin-top: 12px;
  border: 0;
  padding: 0;
}
.member-scope legend {
  margin-bottom: 8px;
}
.member-scope label {
  display: inline-flex;
  gap: 6px;
  align-items: center;
}
.permission-module {
  min-width: 0;
  padding: 14px 16px;
}
.permission-module__header,
.permission-module__toggle,
.permission-module__selection {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.permission-module__toggle {
  flex-shrink: 0;
  color: var(--color-text-secondary);
  font-size: 12px;
}
.permission-module__header h3 {
  margin: 0;
  overflow-wrap: anywhere;
  font-size: 15px;
  font-weight: 600;
}
.permission-module__description,
.permission-module__hint {
  margin: 8px 0 0;
  color: var(--color-text-secondary);
  font-size: 12px;
  line-height: 1.6;
}
.permission-module__selection {
  margin: 12px 0 2px;
  padding-block: 8px;
  border-block: 1px solid var(--gray-150);
}
.permission-module__selection > span {
  color: var(--color-text-secondary);
  font-size: 12px;
}
.permission-actions {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0 14px;
}
.permission-actions :deep(.ant-checkbox-wrapper) {
  display: flex;
  align-items: flex-start;
  min-width: 0;
  min-height: 36px;
  margin-inline-start: 0;
  padding-block: 8px;
  border-bottom: 1px solid var(--gray-150);
  font-size: 13px;
  overflow-wrap: anywhere;
}
@media (max-width: 660px) {
  .permission-editor {
    grid-template-columns: minmax(0, 1fr);
  }
  .permission-nav {
    display: none;
  }
  .permission-module-select {
    display: block;
    width: calc(100% - 24px);
    min-height: 36px;
    margin: 12px 12px 0;
    padding-inline: 8px;
    border: 1px solid var(--gray-150);
    border-radius: 6px;
    background: var(--bg-container);
    color: var(--color-text);
    font: inherit;
  }
  .permission-module {
    padding: 12px;
  }
}
@media (max-width: 420px) {
  .permission-actions {
    grid-template-columns: minmax(0, 1fr);
  }
}
.role-builtin {
  justify-self: start;
}
.role-details {
  display: grid;
  grid-template-columns: 80px minmax(0, 1fr);
  gap: 12px 16px;
  margin: 20px 0 0;
}
.role-details dt {
  color: var(--color-text-secondary);
}
.role-details dd {
  margin: 0;
  overflow-wrap: anywhere;
}
</style>
