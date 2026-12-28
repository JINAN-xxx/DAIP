<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import {
  Button as AButton,
  Checkbox as ACheckbox,
  Modal as AModal,
  Select as ASelect,
  Switch as ASwitch
} from 'ant-design-vue'
import AdminPage from '../components/AdminPage.vue'
import AdminDialog from '../components/AdminDialog.vue'
import ResourceTable from '../../../shared/components/ResourceTable.vue'
import { errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import { feedback } from '../../../shared/feedback.ts'
import { identity } from '../../identity/public.ts'
import {
  bindEmployee,
  findAccounts,
  getDirectory,
  getSettings,
  requestSync,
  updateSettings
} from '../api/sso.ts'
import type { SsoEmployee, SsoSettings } from '../api/sso.ts'
import type { AdminUser } from '../api/index.ts'

const modes = [
  { label: '本地账号登录', value: 'local' },
  { label: '混合登录', value: 'mixed' },
  { label: '仅综管登录', value: 'sso' }
]
const columns = [
  { key: 'employee', title: '姓名 / 工号' },
  { key: 'department', title: '部门' },
  { key: 'account', title: 'DAIP 账号' },
  { key: 'password', title: '混合模式本地登录' },
  { key: 'actions', title: '操作' }
]
const policy = ref<SsoSettings | null>(null)
const rows = ref<SsoEmployee[]>([])
const search = ref(''),
  page = ref(1),
  total = ref(0)
const loading = ref(false),
  saving = ref(false),
  error = ref(''),
  formError = ref('')
const dialog = ref<'policy' | 'bind' | 'unbind' | 'history' | null>(null)
const editingPolicy = ref<SsoSettings | null>(null)
const mode = ref('local'),
  auto = ref(false)
const selected = ref<SsoEmployee | null>(null),
  account = ref<string>(),
  allowPassword = ref(false)
const users = ref<AdminUser[]>([])
const read = new RequestScope(),
  lookup = new RequestScope()
const busy = computed(() => Boolean(policy.value?.pending || policy.value?.running))
const summary = computed(() => {
  const p = policy.value
  if (!p) return ''
  if (p.force_local) return '应急模式已开启，仅限超级管理员本地登录'
  const name = modes.find((m) => m.value === p.mode)?.label
  return [
    name,
    p.ready ? '综管认证已配置' : '综管认证待配置',
    p.auto_sync ? '自动同步已开启' : '自动同步已关闭'
  ].join(' · ')
})
let poll: ReturnType<typeof setTimeout> | undefined
let disposed = false
async function refresh(next = page.value, quiet = false) {
  clearTimeout(poll)
  const task = read.replace()
  loading.value = !quiet
  error.value = ''
  try {
    const [p, result] = await Promise.all([
      getSettings(task.signal),
      getDirectory(search.value, next, task.signal)
    ])
    if (!task.isCurrent()) return
    policy.value = p
    rows.value = result.items
    total.value = result.total
    page.value = next
    if (busy.value) poll = setTimeout(() => void refresh(page.value, true), 4000)
  } catch (reason) {
    if (task.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  } finally {
    if (task.isCurrent()) loading.value = false
  }
}
function filter(value: string) {
  search.value = value.trim()
  void refresh(1)
}
async function find(value: string) {
  const task = lookup.replace()
  try {
    const matches = await findAccounts(value, task.signal)
    if (task.isCurrent()) users.value = matches.items.filter((item) => item.is_active)
  } catch (reason) {
    if (task.isCurrent() && !isAborted(reason)) formError.value = errorMessage(reason)
  }
}
function configure() {
  if (!policy.value) return
  editingPolicy.value = policy.value
  mode.value = policy.value.mode
  auto.value = policy.value.auto_sync
  formError.value = ''
  dialog.value = 'policy'
}
function select(person: SsoEmployee, unbind = false) {
  formError.value = ''
  selected.value = person
  account.value = person.user_id ?? undefined
  allowPassword.value = person.allow_password
  users.value = []
  dialog.value = unbind ? 'unbind' : 'bind'
  if (!person.user_id) void find('')
}
function chooseAccount(value: unknown) {
  if (typeof value !== 'string') return
  account.value = value
  allowPassword.value = users.value.some((u) => u.id === value && u.is_admin)
}
function closeBinding() {
  dialog.value = null
  lookup.replace()
}
async function save() {
  if (saving.value || !policy.value) return
  saving.value = true
  formError.value = ''
  try {
    if (dialog.value === 'policy') {
      if (!editingPolicy.value) return
      await updateSettings(editingPolicy.value, mode.value, auto.value)
    } else if (selected.value) {
      const target = dialog.value === 'unbind' ? null : account.value
      if (target === undefined) {
        formError.value = '请选择要绑定的 DAIP 账号'
        return
      }
      await bindEmployee(selected.value, target, allowPassword.value)
      if ((target ?? selected.value.user_id) === identity.value?.id) {
        window.location.replace('/login')
        return
      }
    }
    if (disposed) return
    dialog.value = null
    feedback.success('已保存')
    await refresh()
  } catch (reason) {
    if (!isAborted(reason)) formError.value = errorMessage(reason)
  } finally {
    saving.value = false
  }
}
async function sync() {
  if (saving.value || busy.value) return
  saving.value = true
  try {
    await requestSync()
    if (!disposed) {
      feedback.success('已提交全量同步，可在同步记录中查看进度')
      await refresh()
    }
  } catch (reason) {
    if (!isAborted(reason)) error.value = errorMessage(reason)
  } finally {
    saving.value = false
  }
}
function date(value: string) {
  return new Date(value).toLocaleString('zh-CN', { hour12: false })
}
onMounted(() => void refresh())
onBeforeUnmount(() => {
  disposed = true
  clearTimeout(poll)
  read.dispose()
  lookup.dispose()
})
</script>
<template>
  <AdminPage
    title="统一认证"
    :subtitle="summary"
    :loading="loading"
    :error="error"
    :search="search"
    search-placeholder="搜索工号、姓名、部门或账号"
    :total="total"
    :page="page"
    @refresh="refresh()"
    @search="filter"
    @page="refresh($event)"
  >
    <template #filters>
      <AButton type="primary" :disabled="!policy" @click="configure">认证设置</AButton>
      <AButton :disabled="!policy?.sync_ready || saving" :loading="busy" @click="sync">{{
        policy?.pending ? '等待同步' : policy?.running ? '同步中' : '立即同步'
      }}</AButton>
      <AButton :disabled="!policy" @click="dialog = 'history'">同步记录</AButton>
    </template>
    <ResourceTable
      :columns="columns"
      :rows="rows"
      row-key="uid"
      :loading="loading"
      :empty-text="
        search
          ? '没有匹配的人员'
          : policy?.sync_ready
            ? '暂无综管人员，请先同步组织与人员'
            : '请先配置综管服务，再同步组织与人员'
      "
    >
      <template #bodyCell="{ column, record: row }">
        <template v-if="column.key === 'employee'"
          ><strong>{{ row.name }}</strong
          ><span v-if="!row.active" class="inactive">已停用</span
          ><small>{{ row.uid }}</small></template
        >
        <template v-else-if="column.key === 'department'">{{ row.department || '—' }}</template>
        <template v-else-if="column.key === 'account'">{{ row.username || '未绑定' }}</template>
        <template v-else-if="column.key === 'password'">{{
          row.user_id && row.active ? (row.allow_password ? '允许' : '关闭') : '—'
        }}</template>
        <template v-else-if="column.key === 'actions'">
          <AButton v-if="row.active" type="link" size="small" @click="select(row)">{{
            row.user_id ? '设置' : '绑定账号'
          }}</AButton>
          <AButton v-if="row.user_id" type="link" size="small" danger @click="select(row, true)"
            >解绑</AButton
          >
          <span v-if="!row.active && !row.user_id">—</span>
        </template>
      </template>
    </ResourceTable>
  </AdminPage>
  <AdminDialog
    :open="dialog === 'policy'"
    title="认证设置"
    :saving="saving"
    :error="formError"
    @close="dialog = null"
    @save="save"
  >
    <label
      >登录方式<ASelect
        :value="mode"
        aria-label="登录方式"
        :options="
          modes.map((item) => ({
            ...item,
            disabled: item.value !== 'local' && (!policy?.ready || policy?.force_local)
          }))
        "
        @change="(value) => (mode = String(value))"
    /></label>
    <small v-if="!policy?.ready">请在部署端核对 HTTPS、安全 Cookie、站点地址及综管应用凭据。</small>
    <small v-else-if="mode === 'mixed'"
      >未绑定的账号仍可本地登录。已绑定员工默认使用综管，可逐人允许本地登录。</small
    >
    <small v-else-if="mode === 'sso'"
      >所有账号仅能通过综管登录。请先用绑定的管理员账号完成一次综管登录。</small
    >
    <label v-if="policy?.callback"
      >需在综管登记的回调地址<code>{{ policy.callback }}</code></label
    >
    <div class="sync-option">
      <span>自动同步组织和人员</span
      ><ASwitch
        :checked="auto"
        aria-label="自动同步组织和人员"
        :disabled="!policy?.sync_ready && !auto"
        @change="(value) => (auto = Boolean(value))"
      />
    </div>
    <small>{{
      policy?.sync_ready
        ? '北京时间 05:00 至 22:00 每次完成后间隔 10 分钟增量同步，夜间全量同步一次。'
        : '请在部署端配置 IDM 地址和 Worker 同步组件。'
    }}</small>
  </AdminDialog>
  <AdminDialog
    :open="dialog === 'bind' || dialog === 'unbind'"
    :title="dialog === 'unbind' ? '解除绑定' : selected?.user_id ? '登录设置' : '绑定 DAIP 账号'"
    :saving="saving"
    :error="formError"
    :save-label="dialog === 'unbind' ? '确认解绑' : '确认保存'"
    @close="closeBinding"
    @save="save"
  >
    <div>
      {{ selected?.name }}（{{ selected?.uid }}） · {{ selected?.department || '暂无部门' }}
    </div>
    <div v-if="selected?.username">DAIP 账号 {{ selected.username }}</div>
    <label v-else
      >DAIP 账号
      <ASelect
        v-bind="account ? { value: account } : {}"
        aria-label="DAIP 账号"
        show-search
        placeholder="输入账号或姓名查找"
        :filter-option="false"
        :options="
          users.map((u) => ({
            value: u.id,
            label:
              u.username +
              (u.display_name ? ' · ' + u.display_name : '') +
              (u.is_admin ? '（超级管理员）' : '')
          }))
        "
        @search="find"
        @change="chooseAccount"
      />
    </label>
    <ACheckbox v-if="dialog === 'bind'" v-model:checked="allowPassword"
      >混合模式下允许使用本地密码登录</ACheckbox
    >
    <small v-if="dialog === 'unbind'"
      >解绑会撤销此账号的所有会话。已有数据和权限保留，混合模式下未停用的账号可通过本地密码登录。</small
    >
    <small v-else
      >请核对工号和账号。绑定后姓名及部门以综管为准，保留原账号的权限和数据。保存后该账号需重新登录。</small
    >
  </AdminDialog>
  <AModal
    :open="dialog === 'history'"
    title="最近 10 次同步"
    :footer="null"
    centered
    @cancel="dialog = null"
  >
    <div class="history">
      <p v-if="policy?.pending">等待 Worker 处理全量同步</p>
      <p v-else-if="!policy?.history.length">暂无同步记录</p>
      <div v-for="run in policy?.history" :key="run.started_at" class="sync-row">
        {{ run.manual ? '手动' : '自动' }}{{ run.full ? '全量' : '增量' }}同步 ·
        {{ date(run.started_at) }}
        <small>{{
          run.error ||
          (!run.finished_at
            ? '同步中'
            : '已完成，处理 ' + run.organizations + ' 个部门、' + run.people + ' 位人员')
        }}</small>
      </div>
    </div>
  </AModal>
</template>
<style scoped>
small {
  display: block;
  color: var(--color-text-secondary);
  font-size: 12px;
  margin-top: 3px;
}
code {
  overflow-wrap: anywhere;
}
.inactive {
  margin-left: 8px;
  color: var(--color-text-secondary);
  font-size: 12px;
}
.sync-option {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.history {
  max-height: 55vh;
  overflow: auto;
  scrollbar-width: none;
}
.sync-row {
  padding: 14px 0;
  border-bottom: 1px solid var(--workspace-border);
}
</style>
