<script setup lang="ts">
import { ref, watch } from 'vue'
import { Select as ASelect } from 'ant-design-vue'
import type { SelectProps } from 'ant-design-vue'

const props = withDefaults(
  defineProps<{
    value: string[]
    options: NonNullable<SelectProps['options']>
    placeholder?: string | undefined
    disabled?: boolean | undefined
    loading?: boolean
    showSearch?: boolean
    allowClear?: boolean
  }>(),
  {
    placeholder: undefined,
    disabled: undefined,
    showSearch: true,
    loading: false,
    allowClear: false
  }
)
const emit = defineEmits<{ 'update:value': [value: unknown] }>()
const open = ref(false)

function updateValue(value: unknown): void {
  open.value = false
  emit('update:value', value)
}

watch(
  () => props.disabled,
  (disabled) => {
    if (disabled) open.value = false
  }
)
</script>

<template>
  <ASelect
    :value="value"
    :options="options"
    :placeholder="placeholder"
    :loading="loading"
    :show-search="showSearch"
    :allow-clear="allowClear"
    v-bind="disabled === undefined ? {} : { disabled }"
    :open="open"
    mode="multiple"
    option-filter-prop="label"
    @dropdown-visible-change="open = $event"
    @update:value="updateValue"
  />
</template>
