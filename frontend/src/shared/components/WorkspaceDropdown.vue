<script lang="ts">
import { defineComponent, h, ref, watch } from 'vue'
import type { PropType, SlotsType } from 'vue'
import { Dropdown as ADropdown } from 'ant-design-vue'
import { usePopupDismissal } from '../composables/usePopupDismissal.ts'

export default defineComponent({
  inheritAttrs: false,
  props: {
    disabled: Boolean,
    trigger: {
      type: Array as PropType<('click' | 'hover' | 'contextmenu')[]>,
      default: () => ['click']
    },
    placement: {
      type: String as PropType<'topRight' | 'bottomRight' | 'bottomLeft'>,
      default: undefined
    },
    overlayClassName: { type: String, default: undefined },
    getPopupContainer: {
      type: Function as PropType<(trigger: HTMLElement) => HTMLElement>,
      default: undefined
    }
  },
  emits: { openChange: (value: boolean) => typeof value === 'boolean' },
  slots: Object as SlotsType<{ default: { open: boolean }; overlay: Record<string, never> }>,
  setup(props, { attrs, emit, slots }) {
    const open = ref(false)
    usePopupDismissal(open)
    function setOpen(value: boolean): void {
      open.value = value && !props.disabled
    }
    watch(open, (value) => emit('openChange', value))
    watch(
      () => props.disabled,
      (disabled) => {
        if (disabled) setOpen(false)
      }
    )
    return () =>
      h(
        ADropdown,
        {
          ...attrs,
          disabled: props.disabled,
          trigger: props.trigger,
          ...(props.placement && { placement: props.placement }),
          ...(props.overlayClassName && { overlayClassName: props.overlayClassName }),
          ...(props.getPopupContainer && { getPopupContainer: props.getPopupContainer }),
          open: open.value,
          'onUpdate:open': setOpen,
          onOverlayClick: () => setOpen(false)
        },
        {
          default: () => slots.default({ open: open.value }),
          overlay: slots.overlay
        }
      )
  }
})
</script>
