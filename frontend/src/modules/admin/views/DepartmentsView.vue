<script setup lang="ts">
import AdminRowActions from '../components/AdminRowActions.vue'
import AdminState from '../components/AdminState.vue'
import { numberInput } from '../formValues.ts'
import AdminToggle from '../components/AdminToggle.vue'
import { computed, reactive, ref } from 'vue'
import { Modal, Input as AInput, InputNumber as AInputNumber } from 'ant-design-vue'
import {
  DeleteOutlined,
  FileOutlined,
  MinusSquareOutlined,
  PlusOutlined,
  PlusSquareOutlined
} from '@ant-design/icons-vue'
import { identity } from '../../identity/public.ts'
import { hasAdminPermission } from '../access.ts'
import { decodeDepartment } from '../api/index.ts'
import type { Department, DepartmentPayload } from '../api/index.ts'
import { adminError, useCollection } from '../composables/useCollection.ts'
import AdminPage from '../components/AdminPage.vue'
import AdminDialog from '../components/AdminDialog.vue'
import DepartmentPicker from '../components/DepartmentPicker.vue'
import { buildDepartmentTree } from '../departmentTree.ts'
import ResourceTable from '../../../shared/components/ResourceTable.vue'
import { validSortOrder } from '../presentation.ts'
const { rows, total, page, search, loading, error, saving, load, save, remove, find, changePage } =
  useCollection<Department, DepartmentPayload>('departments', decodeDepartment, {}, true)
const canEditDepartment = () =>
  ['update', 'toggle'].some((action) => hasAdminPermission(identity.value, 'departments', action))
const hasRowActions = computed(() =>
  ['create', 'update', 'toggle', 'delete'].some((action) =>
    hasAdminPermission(identity.value, 'departments', action)
  )
)
const sortedDepartments = computed(() =>
  [...rows.value].sort((a, b) => a.sort_order - b.sort_order)
)
const tree = computed(() => buildDepartmentTree(sortedDepartments.value))
const branchIndent = 20
const open = ref(false),
  editing = ref<Department | null>(null),
  formError = ref('')
const form = reactive({
  parent_id: '',
  name: '',
  sort_order: 0,
  leader: '',
  phone: '',
  email: '',
  is_active: true
})
function descendsFrom(row: Department, id: string): boolean {
  const visited = new Set<string>()
  let parent = row.parent_id
  while (parent) {
    if (parent === id || visited.has(parent)) return true
    visited.add(parent)
    parent = rows.value.find((item) => item.id === parent)?.parent_id ?? null
  }
  return row.id === id
}
const parentOptions = computed(() =>
  sortedDepartments.value.filter((row) => !editing.value || !descendsFrom(row, editing.value.id))
)
function edit(row: Department | null = null, parent = ''): void {
  if (row ? !canEditDepartment() : !hasAdminPermission(identity.value, 'departments', 'create'))
    return
  editing.value = row
  Object.assign(
    form,
    row
      ? {
          parent_id: row.parent_id ?? '',
          name: row.name,
          sort_order: row.sort_order,
          leader: row.leader,
          phone: row.phone,
          email: row.email,
          is_active: row.is_active
        }
      : {
          parent_id: parent,
          name: '',
          sort_order: 0,
          leader: '',
          phone: '',
          email: '',
          is_active: true
        }
  )
  formError.value = ''
  open.value = true
}
async function submit(): Promise<void> {
  if (saving.value) return
  const row = editing.value
  if (row ? !canEditDepartment() : !hasAdminPermission(identity.value, 'departments', 'create'))
    return
  if (row) {
    if (
      (['parent_id', 'name', 'sort_order', 'leader', 'phone', 'email'] as const).some(
        (key) => (key === 'parent_id' ? form[key] || null : form[key]) !== row[key]
      ) &&
      !hasAdminPermission(identity.value, 'departments', 'update')
    )
      return
    if (
      form.is_active !== row.is_active &&
      !hasAdminPermission(identity.value, 'departments', 'toggle')
    )
      return
  }
  if (!validSortOrder(form.sort_order)) {
    formError.value = '排序必须为 0 至 1000000 之间的整数'
    return
  }
  if (!form.name.trim()) {
    formError.value = '请填写部门名称'
    return
  }
  try {
    if (
      await save(editing.value, {
        ...form,
        name: form.name.trim(),
        parent_id: form.parent_id || null
      })
    )
      open.value = false
  } catch (failure) {
    formError.value = adminError(failure)
  }
}
function confirmDelete(row: Department): void {
  if (!hasAdminPermission(identity.value, 'departments', 'delete')) return
  if (!saving.value)
    Modal.confirm({
      title: `删除部门“${row.name}”？`,
      content: '包含子部门或关联用户的部门无法删除。',
      okText: '删除部门',
      okType: 'danger',
      cancelText: '取消',
      onOk: () => {
        if (hasAdminPermission(identity.value, 'departments', 'delete')) return remove(row)
      }
    })
}
const columns = [
  {
    title: '部门名称',
    dataIndex: 'name',
    key: 'name',
    width: 240,
    className: 'department-tree-cell'
  },
  { title: '负责人', dataIndex: 'leader', key: 'leader', width: 120 },
  { title: '联系方式', key: 'contact', width: 200 },
  { title: '排序', dataIndex: 'sort_order', key: 'sort_order', width: 80 },
  { title: '状态', key: 'status', width: 100 },
  { title: '操作', key: 'actions', width: 110 }
]
</script>
<template>
  <AdminPage
    search-placeholder="搜索部门名称"
    title="部门管理"
    subtitle="按组织层级维护部门与负责人"
    :loading="loading"
    :error="error"
    :total="total"
    :page="page"
    :page-size="Math.max(total, 20)"
    :search="search"
    :can-create="hasAdminPermission(identity, 'departments', 'create')"
    create-label="新建部门"
    @refresh="load"
    @create="edit()"
    @search="find"
    @page="changePage"
    ><ResourceTable
      class="department-directory"
      :loading-delay="150"
      :columns="columns"
      :rows="tree"
      :loading="loading"
      empty-text="暂无部门"
    >
      <template #expandIcon="{ record, expandable, expanded, onExpand }">
        <span
          v-for="(continues, index) in record.parentContinues"
          :key="index"
          class="department-branch"
          :class="{
            'department-branch--through': continues,
            'department-branch--elbow': index === record.parentContinues.length - 1,
            'department-branch--last': record.lastSibling
          }"
          :style="{ insetInlineStart: 16 + index * branchIndent + 'px' }"
          aria-hidden="true"
        />
        <span
          class="department-tree-switch"
          :style="{ marginInlineStart: record.parentContinues.length * branchIndent + 'px' }"
        >
          <span v-if="expandable && expanded" class="department-tree-stem" aria-hidden="true" />
          <button
            v-if="expandable"
            type="button"
            :aria-expanded="expanded"
            :aria-label="(expanded ? '收起' : '展开') + '子部门'"
            @click.stop="onExpand(record, $event)"
          >
            <MinusSquareOutlined v-if="expanded" aria-hidden="true" />
            <PlusSquareOutlined v-else aria-hidden="true" />
          </button>
          <FileOutlined v-else aria-hidden="true" />
        </span>
      </template>
      <template #bodyCell="{ column, record }"
        ><div v-if="column.key === 'contact'" class="admin-primary">
          <span>{{ record.phone || record.email || '—' }}</span>
          <small v-if="record.phone && record.email">{{ record.email }}</small>
        </div>
        <AdminState v-else-if="column.key === 'status'" :value="record.is_active" />
        <span v-else-if="column.key === 'actions' && record.directory_managed">综管同步</span>
        <AdminRowActions
          v-else-if="column.key === 'actions' && hasRowActions"
          :primary="{
            key: 'edit',
            label: '编辑',
            disabled:
              !hasAdminPermission(identity, 'departments', 'update') &&
              !hasAdminPermission(identity, 'departments', 'toggle')
          }"
          :more="[
            {
              key: 'child',
              icon: PlusOutlined,
              label: '新增下级',
              disabled: !hasAdminPermission(identity, 'departments', 'create')
            },
            {
              key: 'delete',
              icon: DeleteOutlined,
              label: '删除',
              danger: true,
              disabled:
                !hasAdminPermission(identity, 'departments', 'delete') ||
                rows.some((row) => row.parent_id === record.id)
            }
          ]"
          :busy="saving"
          @select="
            (key) =>
              key === 'edit'
                ? edit(record)
                : key === 'child'
                  ? edit(null, record.id)
                  : confirmDelete(record)
          " /></template
    ></ResourceTable>
    <AdminDialog
      :open="open"
      :title="editing ? '编辑部门' : '新建部门'"
      :saving="saving"
      :error="formError"
      @close="open = false"
      @save="submit"
    >
      <DepartmentPicker
        id="admin-parent-department"
        v-model:value="form.parent_id"
        label="上级部门"
        :departments="parentOptions"
        default-label="顶级部门"
        :disabled="!!editing && !hasAdminPermission(identity, 'departments', 'update')" />
      <label
        >部门名称<AInput
          v-model:value="form.name"
          :disabled="!!editing && !hasAdminPermission(identity, 'departments', 'update')"
          aria-label="部门名称"
          :maxlength="100"
      /></label>
      <div class="admin-form__grid">
        <label
          >负责人<AInput
            v-model:value="form.leader"
            :disabled="!!editing && !hasAdminPermission(identity, 'departments', 'update')"
            aria-label="负责人"
            :maxlength="100" /></label
        ><label
          >排序<AInputNumber
            :value="Number.isFinite(form.sort_order) ? form.sort_order : ''"
            :disabled="!!editing && !hasAdminPermission(identity, 'departments', 'update')"
            aria-label="排序"
            :min="0"
            :max="1000000"
            :precision="0"
            @update:value="form.sort_order = numberInput($event)" /></label
        ><label
          >手机号<AInput
            v-model:value="form.phone"
            :disabled="!!editing && !hasAdminPermission(identity, 'departments', 'update')"
            aria-label="手机号"
            :maxlength="30" /></label
        ><label
          >电子邮箱<AInput
            v-model:value="form.email"
            :disabled="!!editing && !hasAdminPermission(identity, 'departments', 'update')"
            aria-label="电子邮箱"
            type="email"
            :maxlength="254"
        /></label>
      </div>
      <AdminToggle
        v-model="form.is_active"
        :disabled="!!editing && !hasAdminPermission(identity, 'departments', 'toggle')"
        label="启用部门"
    /></AdminDialog>
  </AdminPage>
</template>

<style scoped>
.department-directory {
  --department-tree-line: var(--gray-250, #d8dbe4);
}
.department-directory :deep(td.department-tree-cell) {
  position: relative;
  padding-inline-start: 16px;
}
.department-branch,
.department-tree-stem {
  position: absolute;
  inset-block: 0;
  width: 20px;
  pointer-events: none;
}
.department-branch--through::before,
.department-branch--elbow::before,
.department-tree-stem::before {
  content: '';
  position: absolute;
  inset-block: 0;
  inset-inline-start: 8px;
  border-inline-start: 1px solid var(--department-tree-line);
}
.department-branch--elbow::after {
  content: '';
  position: absolute;
  inset-block-start: 50%;
  inset-inline-start: 8px;
  width: 20px;
  border-top: 1px solid var(--department-tree-line);
}
.department-branch--elbow.department-branch--last::before {
  inset-block-end: 50%;
}
.department-tree-switch {
  display: inline-flex;
  width: 16px;
  margin-inline-end: 8px;
  justify-content: center;
  vertical-align: middle;
  color: var(--color-text-secondary);
}
.department-tree-stem {
  inset-block-start: 50%;
  margin-inline-start: 4px;
}
.department-tree-switch button {
  position: relative;
  display: grid;
  width: 16px;
  height: 16px;
  place-items: center;
  padding: 0;
  border: 0;
  border-radius: 3px;
  background: var(--bg-container);
  color: inherit;
  cursor: pointer;
}
.department-tree-switch button:hover,
.department-tree-switch button:focus-visible {
  color: var(--main-700);
}
.department-tree-switch > :deep(.anticon) {
  position: relative;
  background: var(--bg-container);
}
</style>
