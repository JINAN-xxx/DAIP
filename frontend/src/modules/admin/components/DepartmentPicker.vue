<script setup lang="ts">
import { computed } from 'vue'
import { TreeSelect as ATreeSelect } from 'ant-design-vue'
import type { DepartmentOption } from '../api/index.ts'
import { buildDepartmentTree } from '../departmentTree.ts'
import type { DepartmentBranch } from '../departmentTree.ts'
import { singleSelection } from '../formValues.ts'

const props = defineProps<{
  id: string
  label: string
  value: string
  departments: readonly DepartmentOption[]
  defaultLabel: string
  currentName?: string | undefined
  disabled?: boolean
}>()
const emit = defineEmits<{ 'update:value': [value: string] }>()

interface DepartmentChoice {
  value: string
  title: string
  path: string
  children?: DepartmentChoice[]
  disabled?: boolean
}
function choices(nodes: DepartmentBranch<DepartmentOption>[], parentPath = ''): DepartmentChoice[] {
  return nodes.map(({ id, name, children }) => {
    const path = parentPath ? parentPath + ' / ' + name : name
    return {
      value: id,
      title: name,
      path,
      ...(children ? { children: choices(children, path) } : {})
    }
  })
}
const treeData = computed(() => {
  const nodes = [
    { value: '', title: props.defaultLabel, path: props.defaultLabel },
    ...choices(buildDepartmentTree(props.departments))
  ]
  if (props.value && !props.departments.some((department) => department.id === props.value)) {
    const name = props.currentName || '已分配部门'
    nodes.push({ value: props.value, title: name, path: name, disabled: true })
  }
  return nodes
})
</script>

<template>
  <div class="department-picker">
    <label :for="id">{{ label }}</label>
    <ATreeSelect
      :id="id"
      :value="value"
      :disabled="Boolean(disabled)"
      show-search
      tree-default-expand-all
      tree-line
      tree-node-filter-prop="path"
      tree-node-label-prop="path"
      :tree-data="treeData"
      @update:value="emit('update:value', singleSelection($event))"
    />
  </div>
</template>

<style scoped>
.department-picker {
  display: grid;
  gap: 8px;
  min-width: 0;
}
</style>
