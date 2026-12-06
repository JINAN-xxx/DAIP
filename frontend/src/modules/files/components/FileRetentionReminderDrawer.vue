<!-- Adapted from original FileRetentionReminderDrawer, MIT licensed. -->
<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import {
  Alert as AAlert,
  Button as AButton,
  Checkbox as ACheckbox,
  DatePicker as ADatePicker,
  Form as AForm,
  FormItem as AFormItem,
  Input as AInput,
  Modal as AModal,
  Pagination as APagination,
  Select as ASelect,
  Space as ASpace,
  Tag as ATag,
  Textarea as ATextarea
} from 'ant-design-vue'
import type { TableColumnsType } from 'ant-design-vue'
import { CheckOutlined } from '@ant-design/icons-vue'
import ResourceDrawer from '../../../shared/components/ResourceDrawer.vue'
import ResourceTable from '../../../shared/components/ResourceTable.vue'
import RefreshButton from '../../../shared/components/RefreshButton.vue'
import { useConfirmation } from '../../../shared/composables/useConfirmation.ts'
import { errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import {
  disposeExpiredFile,
  extendFile,
  getFile,
  getFileReferences,
  getFileReminders,
  markFileReminderRead
} from '../api/index.ts'
import type { FileReminder, ManagedFile } from '../api/index.ts'
import { identity } from '../../identity/public.ts'
import { canFileAction } from '../access.ts'
import { formatTime, isoDateTime } from '../presentation.ts'
const emit = defineEmits<{ refresh: [] }>()
const visible = ref(false),
  loading = ref(false),
  busy = ref(false),
  error = ref(''),
  extendOpen = ref(false),
  formError = ref('')
const reminders = ref<FileReminder[]>([]),
  ids = ref<string[]>([]),
  current = ref<ManagedFile | null>(null)
const query = reactive({
  name: '',
  kind: undefined as string | undefined,
  status: undefined as string | undefined,
  page: 1,
  size: 10
})
const form = reactive({ expiresAt: '', reason: '' })
const scope = new RequestScope(),
  writes = new RequestScope(),
  { confirm } = useConfirmation()
const filtered = computed(() =>
  reminders.value.filter(
    (row) =>
      row.originalName.toLocaleLowerCase().includes(query.name.trim().toLocaleLowerCase()) &&
      (!query.kind || row.kind === query.kind) &&
      (!query.status || (query.status === 'read') === row.isRead)
  )
)
const rows = computed(() =>
  filtered.value.slice((query.page - 1) * query.size, query.page * query.size)
)
const selectable = computed(() => rows.value.filter((row) => !row.isRead))
const allSelected = computed(
  () => selectable.value.length > 0 && selectable.value.every((row) => ids.value.includes(row.id))
)
const canExtend = (row: FileReminder) =>
  canFileAction(identity.value, { ownerUserId: row.ownerId }, 'maintain')
const canDispose = (row: FileReminder) =>
  row.kind === 'expired' && canFileAction(identity.value, { ownerUserId: row.ownerId }, 'delete')
const columns = computed<TableColumnsType<FileReminder>>(() => [
  { title: '', key: 'selection', width: 48 },
  { title: '文件名称', dataIndex: 'originalName', key: 'name', width: 220, ellipsis: true },
  { title: '到期时间', key: 'expiresAt', width: 175 },
  { title: '状态', key: 'status', width: 90 },
  { title: '业务引用', dataIndex: 'referenceCount', key: 'refs', width: 90 },
  ...(rows.value.some((row) => canExtend(row) || canDispose(row))
    ? [{ title: '操作', key: 'actions', width: 132 }]
    : [])
])
watch(
  () => [query.name, query.kind, query.status],
  () => {
    query.page = 1
    ids.value = []
  }
)
function close(): void {
  scope.replace()
  writes.replace()
  visible.value = false
  extendOpen.value = false
  reminders.value = []
  current.value = null
  busy.value = false
  loading.value = false
  ids.value = []
}
function open(): void {
  close()
  visible.value = true
  error.value = ''
  query.page = 1
  void load()
}
async function load(): Promise<void> {
  const context = scope.replace()
  loading.value = true
  error.value = ''
  try {
    const values = await getFileReminders(context.signal)
    if (context.isCurrent() && visible.value) {
      reminders.value = values
      ids.value = []
    }
  } catch (reason) {
    if (context.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  } finally {
    if (context.isCurrent()) loading.value = false
  }
}
function select(row: FileReminder, checked: boolean): void {
  if (row.isRead || busy.value) return
  ids.value = checked
    ? [...new Set([...ids.value, row.id])]
    : ids.value.filter((id) => id !== row.id)
}
async function command(action: (signal: AbortSignal) => Promise<void>): Promise<void> {
  if (busy.value) return
  const context = writes.replace()
  busy.value = true
  error.value = ''
  try {
    await action(context.signal)
    if (context.isCurrent() && visible.value) {
      emit('refresh')
      await load()
    }
  } catch (reason) {
    if (context.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  } finally {
    if (context.isCurrent()) busy.value = false
  }
}
async function read(): Promise<void> {
  const selected = [...ids.value]
  await command(async (signal) => {
    for (const id of selected) await markFileReminderRead(id, signal)
  })
}
async function extend(row: FileReminder): Promise<void> {
  if (!canExtend(row) || busy.value) return
  await command(async (signal) => {
    const file = await getFile(row.fileId, signal)
    signal.throwIfAborted()
    current.value = file
    Object.assign(form, { expiresAt: '', reason: '' })
    formError.value = ''
    extendOpen.value = true
  })
}
async function submitExtend(): Promise<void> {
  if (!current.value || busy.value) return
  const reason = form.reason.trim()
  let expiresAt: string
  try {
    expiresAt = isoDateTime(form.expiresAt) ?? ''
    if (!expiresAt || !reason || [...reason].length > 500 || Date.parse(expiresAt) <= Date.now())
      throw new Error()
  } catch {
    formError.value = '请填写未来的到期时间和不超过500字的延期原因'
    return
  }
  const target = { ...current.value }
  await command(async (signal) => {
    await extendFile(target, expiresAt, reason, signal)
    signal.throwIfAborted()
    extendOpen.value = false
    current.value = null
  })
}
async function dispose(row: FileReminder): Promise<void> {
  if (!canDispose(row)) return
  await command(async (signal) => {
    const [file, refs] = await Promise.all([
      getFile(row.fileId, signal),
      getFileReferences(row.fileId, signal)
    ])
    signal.throwIfAborted()
    if (refs.some((ref) => !ref.retainUntil || Date.parse(ref.retainUntil) > Date.now()))
      throw new Error('存在永久或尚未到期的业务引用，暂不可处置')
    if (!(await confirm(`将“${file.displayName}”移入回收站并解除已到期引用？`))) return
    signal.throwIfAborted()
    await disposeExpiredFile(file, signal)
  })
}
onBeforeUnmount(() => {
  scope.dispose()
  writes.dispose()
})
defineExpose({ open })
</script>
<template>
  <ResourceDrawer :open="visible" title="文件到期提醒" :width="880" @close="close">
    <a-alert v-if="error" :message="error" type="error" show-icon class="mb8" />
    <div class="reminder-toolbar">
      <div class="reminder-filters">
        <a-input
          v-model:value="query.name"
          allow-clear
          aria-label="搜索提醒中的文件"
          placeholder="搜索文件名称"
        />
        <a-select
          :value="query.kind"
          allow-clear
          aria-label="提醒类型"
          placeholder="全部类型"
          :options="[
            { label: '即将到期', value: 'expiring' },
            { label: '已到期', value: 'expired' }
          ]"
          @update:value="(value) => (query.kind = typeof value === 'string' ? value : undefined)"
        />
        <a-select
          :value="query.status"
          allow-clear
          aria-label="提醒状态"
          placeholder="全部状态"
          :options="[
            { label: '未读', value: 'unread' },
            { label: '已读', value: 'read' }
          ]"
          @update:value="(value) => (query.status = typeof value === 'string' ? value : undefined)"
        />
      </div>
      <RefreshButton label="刷新到期提醒" :loading="loading" :disabled="busy" @click="load" />
    </div>
    <div v-if="ids.length" class="reminder-selection">
      <span>已选 {{ ids.length }} 条</span>
      <a-button type="link" size="small" :disabled="busy" @click="read">
        <CheckOutlined aria-hidden="true" />标为已读
      </a-button>
    </div>
    <ResourceTable
      :columns="columns"
      :rows="rows"
      :loading="loading"
      row-key="id"
      :scroll-x="730"
      :empty-text="reminders.length ? '没有符合条件的提醒' : '暂无到期提醒'"
    >
      <template #headerCell="{ column }"
        ><a-checkbox
          v-if="column.key === 'selection'"
          :checked="allSelected"
          :disabled="busy"
          aria-label="全选未读提醒"
          @change="(event) => (ids = event.target.checked ? selectable.map((row) => row.id) : [])"
        /><template v-else>{{
          columns.find((item) => item.key === column.key)?.title
        }}</template></template
      >
      <template #bodyCell="{ column, record: row }">
        <a-checkbox
          v-if="column.key === 'selection'"
          :checked="ids.includes(row.id)"
          :disabled="row.isRead || busy"
          :aria-label="`选择提醒：${row.originalName}`"
          @change="(event) => select(row, event.target.checked ?? false)"
        />
        <div v-else-if="column.key === 'expiresAt'" class="reminder-expiry">
          <span>{{ formatTime(row.expireTime) }}</span>
          <a-tag :color="row.kind === 'expired' ? 'red' : 'orange'">{{
            row.kind === 'expired' ? '已到期' : '即将到期'
          }}</a-tag>
        </div>
        <a-tag v-else-if="column.key === 'status'" :color="row.isRead ? 'green' : 'orange'">{{
          row.isRead ? '已读' : '未读'
        }}</a-tag>
        <a-space v-else-if="column.key === 'actions'" :size="0">
          <a-button
            v-if="canExtend(row)"
            type="link"
            size="small"
            :disabled="busy"
            @click="extend(row)"
          >
            延期
          </a-button>
          <a-button
            v-if="canDispose(row)"
            type="link"
            size="small"
            danger
            :disabled="busy"
            @click="dispose(row)"
            >移入回收站</a-button
          >
        </a-space>
      </template>
    </ResourceTable>
    <a-pagination
      v-if="filtered.length"
      v-model:current="query.page"
      v-model:page-size="query.size"
      :total="filtered.length"
      show-size-changer
    />
  </ResourceDrawer>
  <a-modal :open="extendOpen" title="延长文件保留期限" :width="520" @cancel="extendOpen = false">
    <a-alert v-if="formError" :message="formError" type="error" />
    <a-form :model="form" layout="vertical" :disabled="busy"
      ><a-form-item label="文件名称">{{ current?.displayName }}</a-form-item
      ><a-form-item label="原到期时间">{{ formatTime(current?.expireTime) }}</a-form-item
      ><a-form-item label="新到期时间"
        ><a-date-picker
          v-bind="form.expiresAt ? { value: form.expiresAt } : {}"
          value-format="YYYY-MM-DD HH:mm:ss"
          show-time
          style="width: 100%"
          @update:value="
            (value) => (form.expiresAt = typeof value === 'string' ? value : '')
          " /></a-form-item
      ><a-form-item label="延期原因"
        ><a-textarea
          v-model:value="form.reason"
          :rows="3"
          :maxlength="1000"
          show-count /></a-form-item
    ></a-form>
    <template #footer
      ><a-button @click="extendOpen = false">取消</a-button
      ><a-button type="primary" :loading="busy" @click="submitExtend">确定</a-button></template
    >
  </a-modal>
</template>
<style scoped>
.reminder-toolbar,
.reminder-filters,
.reminder-selection {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.reminder-toolbar {
  justify-content: space-between;
  margin-bottom: 16px;
}
.reminder-filters :deep(.ant-input-affix-wrapper) {
  width: min(100%, 200px);
}
.reminder-filters :deep(.ant-select) {
  width: 112px;
}
.reminder-selection {
  margin-bottom: 8px;
  color: var(--workspace-text-secondary);
}
.reminder-expiry {
  display: grid;
  justify-items: start;
  gap: 4px;
}
:deep(.ant-pagination) {
  margin-top: 16px;
}
</style>
