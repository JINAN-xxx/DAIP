<!-- Adapted from original FileRetentionPolicyDrawer, MIT licensed. -->
<template>
  <ResourceDrawer title="保留规则" :open="visible" :width="900" @close="close">
    <a-alert v-if="error" :message="error" type="error" show-icon class="mb8" />
    <section aria-labelledby="file-lifecycle-heading" class="policy-section">
      <div class="policy-toolbar">
        <h3 id="file-lifecycle-heading">文件到期与回收站</h3>
        <div class="policy-toolbar__actions">
          <RefreshButton
            label="刷新保留规则"
            :loading="loading"
            :disabled="saving"
            @click="getList()"
          />
          <a-button
            v-if="canWrite && lifecycle"
            :disabled="loading || saving"
            @click="editLifecycle"
          >
            修改期限
          </a-button>
        </div>
      </div>
      <dl v-if="lifecycle" class="lifecycle-terms">
        <div>
          <dt>回收站保留</dt>
          <dd>{{ lifecycle.retentionDays }} 天</dd>
          <p>从移入回收站起算。期满且无业务引用的文件可自动清理。</p>
        </div>
        <div>
          <dt>到期提醒</dt>
          <dd>
            {{ lifecycle.reminderDays ? '提前 ' + lifecycle.reminderDays + ' 天' : '到期时' }}
          </dd>
          <p>按文件自身的到期时间提醒所有者。</p>
        </div>
      </dl>
      <p v-else class="policy-note">{{ loading ? '正在读取期限' : '暂时无法读取期限' }}</p>
    </section>
    <section aria-labelledby="business-retention-heading" class="policy-section">
      <div class="policy-toolbar">
        <h3 id="business-retention-heading">业务引用保留</h3>
        <a-button
          v-if="canWrite && policyList.length < retentionTypes.length"
          type="primary"
          :disabled="saving || loading"
          @click="handleAdd"
        >
          <PlusOutlined aria-hidden="true" />新增策略
        </a-button>
      </div>
      <p class="policy-note">
        期限用于新建的业务引用，文件到期时间单独管理。未设置规则时，引用长期保留。
      </p>
      <ResourceTable
        :columns="visibleColumns"
        :rows="policyList"
        :loading="loading"
        row-key="resourceType"
        :scroll-x="660"
        empty-text="暂无保留策略"
      >
        <template #bodyCell="{ column, record: row }">
          <span v-if="column.key === 'resourceType'" :title="row.resourceType">{{
            fileBusinessTypeLabel(row.resourceType)
          }}</span>
          <span v-else-if="column.key === 'retentionDays'">{{
            row.enabled ? row.retentionDays + ' 天' : '永久保留'
          }}</span>
          <template v-else-if="column.key === 'status'"
            ><a-tag :color="row.enabled ? 'green' : 'default'">{{
              row.enabled ? '启用' : '停用'
            }}</a-tag></template
          >
          <template v-else-if="column.key === 'remark'">{{ row.remark || '-' }}</template>
          <a-space v-else-if="column.key === 'actions' && canWrite"
            ><a-tooltip title="修改"
              ><a-button
                type="link"
                :disabled="saving"
                aria-label="修改策略"
                @click="handleEdit(row)"
                ><EditOutlined /></a-button></a-tooltip
            ><a-tooltip title="删除"
              ><a-button
                type="link"
                danger
                :disabled="saving"
                aria-label="删除策略"
                @click="handleDelete(row)"
                ><DeleteOutlined /></a-button></a-tooltip
          ></a-space>
        </template>
      </ResourceTable>
    </section>
  </ResourceDrawer>

  <a-modal
    title="修改文件期限"
    :open="lifecycleOpen && canWrite"
    :width="460"
    ok-text="保存"
    cancel-text="取消"
    :mask-closable="false"
    :confirm-loading="saving"
    :cancel-button-props="{ disabled: saving }"
    @ok="submitLifecycle"
    @cancel="!saving && closeForm()"
  >
    <a-alert v-if="formError" :message="formError" type="error" show-icon />
    <a-form v-if="lifecycleForm" :disabled="saving" layout="vertical">
      <a-form-item label="回收站保留天数" html-for="file-recycle-days">
        <a-input-number
          id="file-recycle-days"
          :value="lifecycleForm.retentionDays ?? ''"
          :min="0"
          :max="3650"
          :precision="0"
          @update:value="lifecycleForm.retentionDays = typeof $event === 'number' ? $event : null"
        />
        <p class="policy-note">
          用于今后移入回收站的文件。设为 0 天时，符合条件的文件可在下一次定时任务中清理。
        </p>
      </a-form-item>
      <a-form-item label="提前提醒天数" html-for="file-reminder-days">
        <a-input-number
          id="file-reminder-days"
          :value="lifecycleForm.reminderDays ?? ''"
          :min="0"
          :max="365"
          :precision="0"
          @update:value="lifecycleForm.reminderDays = typeof $event === 'number' ? $event : null"
        />
        <p class="policy-note">设为 0 天时，在文件到期后生成提醒。</p>
      </a-form-item>
    </a-form>
  </a-modal>

  <a-modal
    :title="formTitle"
    :open="formOpen && canWrite"
    :width="520"
    ok-text="保存"
    cancel-text="取消"
    :mask-closable="false"
    :confirm-loading="saving"
    :cancel-button-props="{ disabled: saving }"
    @ok="submit"
    @cancel="!saving && closeForm()"
  >
    <a-alert v-if="formError" :message="formError" type="error" show-icon />
    <a-form :model="form" :disabled="saving" layout="vertical">
      <a-form-item label="业务类型" name="resourceType">
        <a-select
          :value="form.resourceType || undefined"
          :disabled="editing !== null"
          :options="resourceOptions"
          placeholder="选择业务类型"
          aria-label="业务类型"
          @update:value="setResourceType"
        />
      </a-form-item>
      <a-form-item label="保留天数" name="retentionDays">
        <a-input-number
          :value="form.retentionDays"
          :min="1"
          :max="36500"
          :precision="0"
          style="width: 100%"
          @update:value="setDays"
        />
      </a-form-item>
      <a-form-item label="状态" name="enabled"
        ><a-radio-group v-model:value="form.enabled" :options="statusOptions"
      /></a-form-item>
      <a-form-item label="备注" name="remark">
        <a-textarea
          v-model:value="form.remark"
          :rows="3"
          :maxlength="500"
          show-count
          placeholder="请输入备注"
        />
      </a-form-item>
    </a-form>
  </a-modal>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref } from 'vue'
import {
  Alert as AAlert,
  Button as AButton,
  Form as AForm,
  FormItem as AFormItem,
  InputNumber as AInputNumber,
  Modal as AModal,
  RadioGroup as ARadioGroup,
  Select as ASelect,
  Space as ASpace,
  Tag as ATag,
  Textarea as ATextarea,
  Tooltip as ATooltip
} from 'ant-design-vue'
import type { TableColumnsType } from 'ant-design-vue'
import { DeleteOutlined, EditOutlined, PlusOutlined } from '@ant-design/icons-vue'
import ResourceDrawer from '../../../shared/components/ResourceDrawer.vue'
import ResourceTable from '../../../shared/components/ResourceTable.vue'
import RefreshButton from '../../../shared/components/RefreshButton.vue'
import { useConfirmation } from '../../../shared/composables/useConfirmation.ts'
import { errorMessage, isAborted, isDefiniteRejection, RequestScope } from '../../../shared/http.ts'
import {
  deleteRetentionPolicy,
  getFileLifecyclePolicy,
  getRetentionPolicies,
  saveFileLifecyclePolicy,
  saveRetentionPolicy
} from '../api/index.ts'
import type { FileLifecyclePolicy, RetentionPolicy } from '../api/index.ts'
import { fileBusinessTypeLabel } from '../presentation.ts'
const props = defineProps<{ canRead: boolean; canWrite: boolean }>()
const visible = ref(false),
  loading = ref(false),
  saving = ref(false),
  error = ref(''),
  formError = ref(''),
  formOpen = ref(false),
  lifecycleOpen = ref(false)
const policyList = ref<RetentionPolicy[]>([]),
  editing = ref<RetentionPolicy | null>(null)
const form = reactive({ resourceType: '', retentionDays: 30, enabled: true, remark: '' })
const lifecycle = ref<FileLifecyclePolicy | null>(null)
const lifecycleForm = ref<{
  retentionDays: number | null
  reminderDays: number | null
  version: number
} | null>(null)
const retentionTypes = ['chat', 'agent_chat']
const resourceOptions = computed(() =>
  retentionTypes.map((value) => ({
    value,
    label: fileBusinessTypeLabel(value),
    disabled:
      editing.value === null && policyList.value.some((policy) => policy.resourceType === value)
  }))
)
const scope = new RequestScope(),
  writes = new RequestScope()
const { confirm } = useConfirmation()
const formTitle = computed(() => (editing.value ? '修改文件保留策略' : '新增文件保留策略'))
const statusOptions = [
  { label: '启用', value: true },
  { label: '停用', value: false }
]
const columns: TableColumnsType<RetentionPolicy> = [
  { title: '业务类型', dataIndex: 'resourceType', key: 'resourceType' },
  { title: '保留期限', key: 'retentionDays', width: 110 },
  { title: '状态', key: 'status', width: 90 },
  { title: '备注', key: 'remark', ellipsis: true },
  { title: '操作', key: 'actions', width: 100 }
]
const visibleColumns = computed(() =>
  columns.filter((column) => column.key !== 'actions' || props.canWrite)
)
function closeForm(): void {
  writes.replace()
  formOpen.value = false
  lifecycleOpen.value = false
  saving.value = false
}
function close(): void {
  scope.replace()
  closeForm()
  visible.value = false
  loading.value = false
  policyList.value = []
  lifecycle.value = null
}
function open(): void {
  if (!props.canRead) return
  close()
  error.value = ''
  visible.value = true
  void getList()
}
async function getList(clearError = true): Promise<void> {
  if (!props.canRead) return
  const context = scope.replace()
  if (clearError) error.value = ''
  loading.value = true
  try {
    const [policy, rows] = await Promise.all([
      getFileLifecyclePolicy(context.signal),
      getRetentionPolicies(context.signal)
    ])
    if (context.isCurrent() && visible.value) {
      lifecycle.value = policy
      policyList.value = rows.filter((row) => retentionTypes.includes(row.resourceType))
    }
  } catch (reason) {
    if (context.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  } finally {
    if (context.isCurrent()) loading.value = false
  }
}
function editLifecycle(): void {
  if (!props.canWrite || !lifecycle.value) return
  lifecycleForm.value = { ...lifecycle.value }
  formError.value = ''
  lifecycleOpen.value = true
}
async function submitLifecycle(): Promise<void> {
  if (!props.canWrite || !lifecycleForm.value || saving.value) return
  const { retentionDays, reminderDays, version } = lifecycleForm.value
  if (
    retentionDays === null ||
    !Number.isInteger(retentionDays) ||
    retentionDays < 0 ||
    retentionDays > 3650 ||
    reminderDays === null ||
    !Number.isInteger(reminderDays) ||
    reminderDays < 0 ||
    reminderDays > 365
  ) {
    formError.value = '回收站保留天数为 0–3650，提前提醒天数为 0–365，均须为整数。'
    return
  }
  const context = writes.replace()
  saving.value = true
  error.value = ''
  try {
    const updated = await saveFileLifecyclePolicy(
      { retentionDays, reminderDays, version },
      context.signal
    )
    if (context.isCurrent()) {
      lifecycle.value = updated
      lifecycleOpen.value = false
    }
  } catch (reason) {
    if (context.isCurrent() && !isAborted(reason)) {
      error.value = errorMessage(reason)
      lifecycleOpen.value = false
      await getList(false)
    }
  } finally {
    if (context.isCurrent()) saving.value = false
  }
}
function handleAdd(): void {
  if (!props.canWrite) return
  editing.value = null
  Object.assign(form, { resourceType: '', retentionDays: 30, enabled: true, remark: '' })
  formError.value = ''
  formOpen.value = true
}
function handleEdit(row: RetentionPolicy): void {
  if (!props.canWrite) return
  editing.value = { ...row }
  Object.assign(form, row)
  formError.value = ''
  formOpen.value = true
}
function setDays(value: unknown): void {
  form.retentionDays = typeof value === 'number' ? value : 0
}
function setResourceType(value: unknown): void {
  if (typeof value === 'string') form.resourceType = value
}
async function submit(): Promise<void> {
  if (saving.value || !props.canWrite) return
  if (
    !retentionTypes.includes(form.resourceType) ||
    !Number.isInteger(form.retentionDays) ||
    form.retentionDays < 1 ||
    form.retentionDays > 36500 ||
    [...form.remark].length > 500
  ) {
    formError.value = '请选择业务类型，保留天数须为1–36500的整数，备注不超过500字'
    return
  }
  if (!editing.value && policyList.value.some((row) => row.resourceType === form.resourceType)) {
    formError.value = '已有此业务类型的策略，请编辑现有策略'
    return
  }
  const context = writes.replace(),
    target = editing.value ? { ...editing.value } : null,
    body = {
      resource_type: form.resourceType,
      retention_days: form.retentionDays,
      enabled: form.enabled,
      remark: form.remark
    }
  saving.value = true
  formError.value = ''
  try {
    await saveRetentionPolicy(target, body, context.signal)
    if (!context.isCurrent()) return
    formOpen.value = false
    await getList()
  } catch (reason) {
    if (context.isCurrent() && !isAborted(reason)) {
      if (isDefiniteRejection(reason)) {
        formError.value = errorMessage(reason)
        return
      }
      formError.value = `${errorMessage(reason)}；请关闭后刷新核对，避免重复新增。`
      formOpen.value = false
      error.value = formError.value
      await getList(false)
    }
  } finally {
    if (context.isCurrent()) saving.value = false
  }
}
async function handleDelete(row: RetentionPolicy): Promise<void> {
  if (saving.value || !props.canWrite) return
  const context = writes.replace(),
    target = { ...row }
  saving.value = true
  try {
    if (
      !(await confirm(
        `删除「${fileBusinessTypeLabel(target.resourceType)}」的保留策略？后续引用将永久保留。`
      )) ||
      !context.isCurrent() ||
      !visible.value ||
      !props.canWrite
    )
      return
    await deleteRetentionPolicy(target, context.signal)
    if (context.isCurrent()) await getList()
  } catch (reason) {
    if (context.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  } finally {
    if (context.isCurrent()) saving.value = false
  }
}
onBeforeUnmount(() => {
  scope.dispose()
  writes.dispose()
})
defineExpose({ open })
</script>

<style scoped>
.policy-toolbar,
.policy-toolbar__actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 12px;
}
.policy-toolbar {
  justify-content: space-between;
  margin-bottom: 10px;
}
.policy-toolbar h3,
.lifecycle-terms,
.lifecycle-terms dd {
  margin: 0;
}
.policy-section + .policy-section {
  margin-top: 24px;
}
.policy-note,
.lifecycle-terms p {
  margin: 6px 0 10px;
  color: var(--workspace-text-secondary);
  font-size: var(--workspace-font-size-caption);
}
.lifecycle-terms {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 230px), 1fr));
  gap: 12px;
}
.lifecycle-terms > div {
  padding: 14px;
  border: 1px solid var(--gray-150);
  border-radius: 8px;
}
.lifecycle-terms dt {
  color: var(--workspace-text-secondary);
}
.lifecycle-terms dd {
  margin-top: 4px;
  font-size: 18px;
  font-weight: 500;
}
</style>
