import { inject, onDeactivated, watch } from 'vue'
import type { InjectionKey, Ref } from 'vue'
import { routerKey } from 'vue-router'

export const popupHostOpen: InjectionKey<Readonly<Ref<boolean>>> = Symbol('popupHostOpen')

export function usePopupDismissal(open: Ref<boolean>): void {
  const host = inject(popupHostOpen, null)
  const router = inject(routerKey, null)
  const close = () => {
    open.value = false
  }

  watch(
    open,
    (visible, _, onCleanup) => {
      if (!visible) return
      const trigger = document.activeElement
      // Focusing a trigger can queue a scroll event before the menu opens.
      const scrollAtOpen = new Map<Element, [number, number]>()
      for (let element = trigger; element; element = element.parentElement)
        scrollAtOpen.set(element, [element.scrollLeft, element.scrollTop])
      function onScroll(event: Event): void {
        const element = event.target === document ? document.scrollingElement : event.target
        if (element instanceof Element) {
          if (element.closest('.ant-dropdown, .ant-popover')) return
          const start = scrollAtOpen.get(element)
          if (start && start[0] === element.scrollLeft && start[1] === element.scrollTop) return
        }
        close()
      }
      function onKeydown(event: KeyboardEvent): void {
        if (event.key !== 'Escape' || event.defaultPrevented || event.isComposing) return
        event.preventDefault()
        event.stopPropagation()
        close()
        if (trigger instanceof HTMLElement && trigger.isConnected)
          trigger.focus({ preventScroll: true })
      }
      window.addEventListener('scroll', onScroll, { capture: true, passive: true })
      window.addEventListener('keydown', onKeydown, true)
      const removeRouteHook = router?.afterEach((_to, _from, failure) => {
        if (!failure) close()
      })
      const stopHostWatch = host ? watch(host, (value) => !value && close()) : undefined
      onCleanup(() => {
        window.removeEventListener('scroll', onScroll, true)
        window.removeEventListener('keydown', onKeydown, true)
        removeRouteHook?.()
        stopHostWatch?.()
      })
    },
    { flush: 'sync' }
  )
  onDeactivated(close)
}
