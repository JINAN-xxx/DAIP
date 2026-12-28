<script setup lang="ts">
import { ref } from 'vue'
import { CloudUploadOutlined } from '@ant-design/icons-vue'
import { feedback } from '../feedback.ts'

const props = defineProps<{ as: 'main' | 'section'; enabled: boolean }>()
const emit = defineEmits<{ files: [files: File[]] }>()
const dragDepth = ref(0)

function isFileDrag(event: DragEvent): boolean {
  return event.dataTransfer?.types.includes('Files') === true
}

function enter(event: DragEvent): void {
  if (!isFileDrag(event)) return
  event.preventDefault()
  dragDepth.value++
}

function over(event: DragEvent): void {
  if (!isFileDrag(event) || !event.dataTransfer) return
  event.preventDefault()
  event.dataTransfer.dropEffect = props.enabled ? 'copy' : 'none'
}

function leave(): void {
  // Moving between the message list and composer also fires dragleave.
  dragDepth.value = Math.max(0, dragDepth.value - 1)
}

function drop(event: DragEvent): void {
  dragDepth.value = 0
  const transfer = event.dataTransfer
  if (!transfer || (!isFileDrag(event) && !transfer.files.length)) return
  event.preventDefault()
  if (!props.enabled) return
  const items = Array.from(transfer.items).filter((item) => item.kind === 'file')
  const files = items.length
    ? items
        .filter((item) => !item.webkitGetAsEntry?.()?.isDirectory)
        .map((item) => item.getAsFile())
        .filter((file): file is File => file !== null)
    : Array.from(transfer.files)
  if (files.length < items.length) feedback.warning('请直接拖入文件，暂不支持文件夹')
  if (files.length) emit('files', files)
}

function paste(event: ClipboardEvent): void {
  if (!(event.target instanceof HTMLTextAreaElement) || !event.clipboardData?.files.length) return
  event.preventDefault()
  if (props.enabled) emit('files', Array.from(event.clipboardData.files))
}
</script>

<template>
  <component
    :is="as"
    class="conversation-file-zone"
    @dragenter="enter"
    @dragover="over"
    @dragleave="leave"
    @drop="drop"
    @paste="paste"
  >
    <slot />
    <div v-if="enabled && dragDepth" class="conversation-drop-hint" role="status">
      <CloudUploadOutlined aria-hidden="true" />
      松开即可添加文件
    </div>
  </component>
</template>

<style scoped>
.conversation-file-zone {
  position: relative;
}
.conversation-drop-hint {
  position: absolute;
  inset: 12px;
  z-index: 20;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 14px;
  pointer-events: none;
  border: 2px dashed var(--main-400);
  border-radius: 16px;
  background: color-mix(in srgb, var(--main-50) 65%, transparent);
  backdrop-filter: blur(6px);
  color: var(--main-900);
  font-size: 17px;
  font-weight: 600;
}
.conversation-drop-hint .anticon {
  padding: 14px;
  border-radius: 20px;
  background: var(--bg-container);
  color: var(--main-color);
  box-shadow: 0 6px 18px rgb(68 57 162 / 10%);
  font-size: 38px;
}
</style>
