<script setup lang="ts">
import AttachmentCard from '../../../shared/components/AttachmentCard.vue'
import { formatFileSize } from '../../files/public.ts'
import type { WorkUpload } from '../composables/turns.ts'

defineProps<{ uploads: WorkUpload[]; locked: boolean }>()
const emit = defineEmits<{ retry: [id: string]; remove: [id: string] }>()
</script>

<template>
  <div v-if="uploads.length" class="work-uploads" aria-label="工作资料上传">
    <AttachmentCard
      v-for="entry in uploads"
      :key="entry.id"
      :filename="entry.file.name"
      :size-label="formatFileSize(entry.file.size)"
      :mime="entry.file.type"
      :status="entry.status"
      :error="entry.error"
      :removable="entry.status === 'failed'"
      :retry-disabled="locked || entry.invalid"
      @remove="emit('remove', entry.id)"
      @retry="emit('retry', entry.id)"
    />
  </div>
</template>

<style scoped>
.work-uploads {
  display: flex;
  gap: 8px;
  overflow-x: auto;
  padding: 4px 0;
}
</style>
