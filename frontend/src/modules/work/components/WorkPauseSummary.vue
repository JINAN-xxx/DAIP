<script setup lang="ts">
import { computed } from 'vue'
import { Button as AButton } from 'ant-design-vue'
import { PauseCircleOutlined, CaretRightOutlined, FileTextOutlined } from '@ant-design/icons-vue'
import type { WorkArtifact, WorkStep, WorkTask } from '../api/index.ts'

const props = defineProps<{
  task: WorkTask
  steps: WorkStep[]
  canRun: boolean
  disabled: boolean
}>()
const emit = defineEmits<{ resume: []; preview: [item: WorkArtifact] }>()
const reply = computed(() =>
  [...props.task.messages]
    .reverse()
    .find((message) => message.role === 'assistant' && message.runId)
)
const remaining = computed(() => props.task.plan.filter((item) => item.status !== 'completed'))
const completed = computed(() => props.task.plan.filter((item) => item.status === 'completed'))
const reason = computed(() => {
  if (reply.value?.errorSnapshot?.message) return reply.value.errorSnapshot.message
  const last = [...props.steps]
    .reverse()
    .find((step) => step.kind === 'model' && step.runId === reply.value?.runId)
  if (last?.result?.closing_reason === 'batch') return '剩余工具次数不足，部分操作尚未执行。'
  if (last?.result?.closing_reason === 'model') return '本轮模型调用次数已用完。'
  if (last?.result?.closing_reason === 'tool') return '本轮工具调用次数已用完。'
  if (last?.result?.closing_reason === 'time') return '本轮执行时间即将用完，已提前整理结果。'
  return remaining.value.length ? '本轮已结束，计划中还有未完成的步骤。' : '本轮执行已暂停。'
})
const nextStep = computed(() => {
  const code = reply.value?.errorSnapshot?.code
  if (code === 'work_execution_uncertain' || code === 'work_step_uncertain')
    return '先核对执行记录与已有成果，再决定是否继续。'
  if (
    code === 'credits_insufficient' ||
    code === 'credit_insufficient' ||
    code === 'insufficient_credits'
  )
    return '请联系管理员补充积分，再点击“继续执行”。'
  return (
    remaining.value.find((item) => item.status === 'in_progress')?.content ??
    remaining.value[0]?.content ??
    '从已保存的位置继续核对任务要求和执行结果。'
  )
})
const turnRuns = computed(() => {
  const ids = new Set(props.steps.map((step) => step.runId))
  const replies = new Set(
    props.steps.filter((step) => step.kind === 'question').map((step) => step.result?.resume_run_id)
  )
  for (const message of [...props.task.messages].reverse()) {
    if (message.runId) ids.add(message.runId)
    if (message.role === 'user' && !replies.has(message.runId)) break
  }
  return ids
})
const files = computed(() => {
  const latest = new Map<string, WorkArtifact>()
  for (const file of props.task.artifacts) {
    if (!turnRuns.value.has(file.runId) || file.validation.valid !== true) continue
    const prior = latest.get(file.logicalPath)
    if (!prior || prior.version < file.version) latest.set(file.logicalPath, file)
  }
  return [...latest.values()]
})
const confirmed = computed(() =>
  props.steps.filter((step) => step.kind === 'tool' && step.status === 'succeeded')
)
</script>

<template>
  <section class="pause-summary" aria-label="任务暂停摘要">
    <header>
      <PauseCircleOutlined aria-hidden="true" />
      <strong>任务已暂停</strong>
      <span v-if="task.plan.length"
        >已完成 {{ completed.length }} 项，剩余 {{ remaining.length }} 项</span
      >
    </header>
    <p>{{ reason }}</p>
    <dl>
      <template v-if="completed.length || confirmed.length">
        <dt>已完成</dt>
        <dd v-if="completed.length">{{ completed.map((item) => item.content).join('、') }}</dd>
        <dd v-else>
          已成功执行 {{ confirmed.length }} 次工具调用，最近一步为「{{
            confirmed.at(-1)?.summary || '处理资料'
          }}」。
        </dd>
      </template>
      <template v-if="files.length">
        <dt>可用文件</dt>
        <dd class="pause-files">
          <button v-for="file in files" :key="file.id" type="button" @click="emit('preview', file)">
            <FileTextOutlined aria-hidden="true" />{{ file.name }}
          </button>
        </dd>
      </template>
      <dt>下一步</dt>
      <dd>{{ nextStep }}</dd>
    </dl>
    <AButton v-if="canRun" type="primary" :disabled="disabled" @click="emit('resume')">
      <template #icon><CaretRightOutlined aria-hidden="true" /></template>继续执行
    </AButton>
  </section>
</template>
<style scoped>
.pause-summary {
  padding: 14px 16px;
  margin: 12px 0;
  border: 1px solid var(--gray-200);
  border-radius: 14px;
  background: var(--bg-container);
  color: var(--color-text);
  font-size: 14px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}
.pause-summary header,
.pause-files,
.pause-files button {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 10px;
}
.pause-summary header > .anticon {
  color: var(--color-warning-900);
  font-size: 17px;
}
.pause-summary header > span:last-child {
  margin-left: auto;
  color: var(--color-text-secondary);
  font-size: 13px;
}
.pause-summary p {
  margin: 6px 0 0;
  color: var(--color-text-secondary);
}
.pause-summary dl {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  gap: 7px 15px;
  margin: 12px 0;
}
.pause-summary dt {
  color: var(--color-text-secondary);
  font-weight: 400;
}
.pause-summary dd {
  margin: 0;
  max-height: 140px;
  overflow: auto;
}
.pause-files button {
  background: var(--main-30);
  border: 0;
  border-radius: 7px;
  padding: 3px 7px;
  color: var(--main-700);
  font: inherit;
  cursor: pointer;
}
.pause-files button:hover {
  background: var(--main-50);
}
</style>
