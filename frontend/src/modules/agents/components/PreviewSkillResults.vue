<script setup lang="ts">
import { computed } from 'vue'
import { list, object, string } from '../../../shared/validation.ts'
import { parseAssistantAttachments } from '../api/conversations.ts'
import AssistantMessageFiles from './AssistantMessageFiles.vue'

const props = defineProps<{
  agentId: string
  runId: string
  result: Record<string, unknown>
}>()

const files = computed(() => parseAssistantAttachments(props.result.output_files))
const records = computed(() =>
  list((value) => {
    const row = object(value)
    return {
      skill: string(row.skill ?? ''),
      script: string(row.script ?? ''),
      failed: row.status === 'failed',
      output: string(row.output ?? ''),
      error: string(row.error ?? ''),
      stderr: string(row.stderr ?? '')
    }
  })(props.result.skill_results ?? [])
)
</script>

<template>
  <details
    v-for="(record, index) in records"
    :key="index"
    class="preview-script"
    :class="{ failed: record.failed }"
    :open="record.failed"
  >
    <summary>
      <strong>{{ record.failed ? '脚本执行失败' : '脚本执行成功' }}</strong>
      <span>{{ [record.skill, record.script].filter(Boolean).join(' · ') }}</span>
    </summary>
    <p v-if="record.error">{{ record.error }}</p>
    <pre v-if="record.stderr">{{ record.stderr }}</pre>
    <pre v-if="record.output">{{ record.output }}</pre>
    <p v-else-if="!record.failed">脚本未输出文本。</p>
  </details>
  <template v-if="files.length">
    <AssistantMessageFiles
      :agent-id="agentId"
      :conversation-id="null"
      :preview-run-id="runId"
      :files="files"
    />
    <span class="preview-expiry">调试文件默认保留 24 小时，请及时下载。</span>
  </template>
</template>

<style scoped>
.preview-script {
  margin-top: 8px;
  padding: 8px 12px;
  border: 1px solid var(--gray-150);
  border-radius: 8px;
  font-size: 13px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.preview-script summary {
  color: var(--color-text-secondary);
  cursor: pointer;
}
.preview-script strong {
  margin-right: 8px;
  color: var(--color-success-700);
  font-weight: 500;
}
.preview-script.failed strong,
.preview-script.failed p {
  color: var(--color-error-700);
}
.preview-script p,
.preview-script pre {
  margin: 6px 0 0;
}
.preview-script pre {
  max-height: 180px;
  overflow: auto;
  padding: 8px;
  border-radius: 6px;
  background: var(--gray-50);
  white-space: pre-wrap;
  font-size: 12px;
}
.preview-expiry {
  color: var(--color-text-secondary);
  font-size: 12px;
}
</style>
