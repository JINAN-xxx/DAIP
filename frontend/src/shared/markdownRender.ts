/// <reference types="vite/client" />
import { defineAsyncComponent, defineComponent, h } from 'vue'

const plainText = defineComponent({
  inheritAttrs: false,
  props: { content: String },
  setup(props) {
    return () =>
      h('div', { style: { whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' } }, props.content)
  }
})

function markdownRenderer(chat: boolean) {
  return defineAsyncComponent({
    loadingComponent: plainText,
    async loader() {
      try {
        const [renderer] = await Promise.all([
          import('markstream-vue'),
          import('markstream-vue/index.css'),
          chat && import('katex/dist/katex.min.css')
        ])
        if (chat) {
          renderer.enableMermaid()
          renderer.enableKatex()
        }
        return renderer.MarkdownRender
      } catch {
        // Keep streamed replies readable even if optional rendering assets failed to load.
        return plainText
      }
    }
  })
}

export const MarkdownRender = markdownRenderer(false)
export const ChatMarkdownRender = markdownRenderer(true)
