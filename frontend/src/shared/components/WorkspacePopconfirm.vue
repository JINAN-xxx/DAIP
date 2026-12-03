<script lang="ts">
import { defineComponent, h, ref } from 'vue'
import type { PropType } from 'vue'
import { Popconfirm as APopconfirm } from 'ant-design-vue'
import { usePopupDismissal } from '../composables/usePopupDismissal.ts'

export default defineComponent({
  inheritAttrs: false,
  props: {
    title: { type: String, required: true },
    okText: { type: String, default: undefined },
    cancelText: { type: String, default: undefined },
    // Keep the return value so Ant Design can await asynchronous confirmation.
    onConfirm: { type: Function as PropType<() => unknown>, default: undefined }
  },
  setup(props, { attrs, slots }) {
    const open = ref(false)
    usePopupDismissal(open)
    return () =>
      h(
        APopconfirm,
        {
          ...attrs,
          title: props.title,
          ...(props.okText && { okText: props.okText }),
          ...(props.cancelText && { cancelText: props.cancelText }),
          ...(props.onConfirm && { onConfirm: props.onConfirm }),
          open: open.value,
          'onUpdate:open': (value: boolean) => (open.value = value)
        },
        slots
      )
  }
})
</script>
