<script setup lang="ts">
import { computed, nextTick, ref, useId, watch } from 'vue'
import MessageActions from '../../../shared/components/MessageActions.vue'
import AttachmentCard from '../../../shared/components/AttachmentCard.vue'
import { AiMessage, ChatEmptyState } from '../../chat/public.ts'
import { formatFileSize } from '../../files/public.ts'
import { formatKnowledgeCitations } from '../../knowledge/public.ts'
import { SkillIdentityIcon } from '../../skills/public.ts'
import { Button as AButton } from 'ant-design-vue'
import { scheduleDraftFromStep } from '../api/schedules.ts'
import type { ScheduleDraft } from '../api/schedules.ts'
import type { WorkArtifact, WorkInput, WorkMessage, WorkStep } from '../api/index.ts'
import { runStatusLabel } from '../../../shared/stream.ts'

import { artifactsByRun, formatArtifactLinks } from '../artifacts.ts'
import WorkMessageArtifacts from './WorkMessageArtifacts.vue'
import WorkWebSources from './WorkWebSources.vue'

const props = withDefaults(
  defineProps<{
    taskId: string
    messages: WorkMessage[]
    inputs: WorkInput[]
    artifacts: WorkArtifact[]
    steps?: WorkStep[]
    canSaveSchedules?: boolean
    legacy?: boolean
    showProgress?: boolean
    paused?: boolean
  }>(),
  { steps: () => [], canSaveSchedules: false, legacy: false, showProgress: false }
)
const emit = defineEmits<{
  preview: [artifact: WorkArtifact]
  'open-input': []
  'save-schedule': [draft: ScheduleDraft]
}>()
const schedulesByRun = computed(() => {
  const result = new Map<string, ScheduleDraft[]>()
  for (const step of props.steps) {
    const draft = scheduleDraftFromStep(step)
    if (draft) result.set(step.runId, [draft])
  }
  return result
})
const weekdays = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
function draftScheduleTime(config: ScheduleDraft['configuration']): string {
  const cadence = config.weekday == null ? '每天' : '每' + (weekdays[config.weekday] ?? '')
  return cadence + ' ' + config.time + '（北京时间）'
}
const inputsById = computed(() => new Map(props.inputs.map((input) => [input.fileId, input])))
function messageInputs(message: WorkMessage): WorkInput[] {
  return (message.inputFileIds ?? []).flatMap((id) => inputsById.value.get(id) ?? [])
}
const linkPrefix = `#work-artifact-${useId().replace(/[^a-z0-9_-]/gi, '')}-`
const pendingQuestionRun = computed(
  () => props.steps.find((step) => step.kind === 'question' && step.status === 'pending')?.runId
)
const byRun = computed(() => artifactsByRun(props.artifacts))
const availableFiles = computed(() => {
  const runs = new Set<string>(),
    result = new Map<string, WorkArtifact[]>()
  for (const message of props.messages) {
    if (message.runId) runs.add(message.runId)
    result.set(
      message.messageId,
      props.artifacts.filter((item) => runs.has(item.runId))
    )
  }
  return result
})
function followArtifact(event: MouseEvent, message: WorkMessage): void {
  const anchor = event.target instanceof Element ? event.target.closest('a') : null
  const href = anchor?.getAttribute('href') ?? ''
  if (!href.startsWith(linkPrefix)) return
  const item = availableFiles.value
    .get(message.messageId)
    ?.find((item) => `${linkPrefix}${encodeURIComponent(item.id)}` === href)
  if (!item) return
  event.preventDefault()
  event.stopPropagation()
  emit('preview', item)
}
const root = ref<HTMLElement | null>(null)
const lastAssistant = computed(() => {
  for (let index = props.messages.length - 1; index >= 0; index--) {
    // A local placeholder has no run yet. Keep the previous steps on their own reply.
    const message = props.messages[index]
    if (message?.role === 'assistant' && message.runId) return index
  }
  return -1
})
function status(message: WorkMessage): string {
  return message.runStatus === 'cancelled' ? '已取消' : runStatusLabel[message.runStatus]
}
watch(
  () =>
    props.messages
      .map(
        (item) =>
          `${item.messageId}:${item.content.length}:${item.reasoningContent.length}:${item.runStatus}:${item.webSources?.length ?? 0}:${item.skillSnapshots?.length ?? 0}`
      )
      .join('|') + props.artifacts.map((item) => item.id).join('|'),
  async () => {
    await nextTick()
    if (root.value) root.value.scrollTop = root.value.scrollHeight
  },
  { immediate: true }
)
</script>

<template>
  <section
    ref="root"
    class="message-history work-timeline workspace-scroll-area"
    :class="{ 'is-empty': !messages.length && !showProgress }"
    aria-label="工作对话"
    aria-live="polite"
  >
    <article
      v-for="(message, index) in messages"
      :key="message.messageId"
      class="message-row work-message"
      :class="message.role"
    >
      <div class="message-body" @click.capture="followArtifact($event, message)">
        <div
          v-if="legacy && message.role === 'assistant' && message.agentNameSnapshot"
          class="message-meta"
        >
          {{ message.agentNameSnapshot }}
        </div>
        <div v-if="message.inputFileIds?.length" class="work-message__inputs" aria-label="消息附件">
          <AttachmentCard
            v-for="file in messageInputs(message)"
            :key="file.fileId"
            :filename="file.name"
            :size-label="formatFileSize(file.size)"
            :mime="file.mime"
            :removable="false"
            openable
            @open="emit('open-input')"
          />
        </div>
        <template v-if="message.role === 'assistant'">
          <slot v-if="index !== lastAssistant && !legacy" name="history" :reply="message" />
          <slot v-else-if="showProgress && index === lastAssistant" name="progress" />
          <div
            v-if="
              !(paused && index === lastAssistant) &&
              message.runStatus !== 'completed' &&
              (!showProgress || !['pending', 'running'].includes(message.runStatus))
            "
            class="message-meta"
          >
            <span class="message-run-status" :class="{ 'is-failed': !!message.errorSnapshot }">{{
              status(message)
            }}</span>
          </div>
          <AiMessage
            v-if="
              (!pendingQuestionRun || message.runId !== pendingQuestionRun) &&
              (message.content ||
                message.reasoningContent ||
                message.knowledgeSources.length ||
                !showProgress ||
                index !== lastAssistant)
            "
            :content="
              formatArtifactLinks(
                message.content,
                availableFiles.get(message.messageId) ?? [],
                taskId,
                linkPrefix
              )
            "
            :sources="message.knowledgeSources"
            :reasoning-content="message.reasoningContent"
            :loading="['pending', 'running', 'cancel_requested'].includes(message.runStatus)"
          />
          <WorkWebSources v-if="message.webSources?.length" :sources="message.webSources" />
          <section
            v-for="draft in message.runId ? (schedulesByRun.get(message.runId) ?? []) : []"
            :key="draft.id"
            class="work-schedule-draft"
            aria-label="自动化计划草稿"
          >
            <strong>{{ draft.configuration.title }}</strong>
            <span>{{ draftScheduleTime(draft.configuration) }}</span>
            <AButton v-if="canSaveSchedules" size="small" @click="emit('save-schedule', draft)">
              打开计划
            </AButton>
          </section>
          <slot v-if="paused && index === lastAssistant" name="pause" />
          <template v-else>
            <p v-if="message.errorSnapshot" class="run-error">
              {{ message.errorSnapshot.message }}
            </p>
            <WorkMessageArtifacts
              v-if="!legacy && message.runId"
              :task-id="taskId"
              :artifacts="byRun.get(message.runId) ?? []"
              @preview="emit('preview', $event)"
            />
          </template>
        </template>
        <p v-else class="user-message">{{ message.content }}</p>
        <div
          v-if="message.skillSnapshots?.length"
          class="work-message__skills"
          aria-label="本轮技能"
        >
          <span
            v-for="skill in message.skillSnapshots"
            :key="skill.slug"
            class="work-message__skill"
          >
            <SkillIdentityIcon :slug="skill.slug" plain />
            <span class="work-message__skill-name" :title="skill.name">{{ skill.name }}</span>
            <small :class="{ 'is-loaded': skill.loaded }">{{
              skill.loaded ? '已加载' : '已选择'
            }}</small>
          </span>
        </div>
        <MessageActions
          v-if="
            message.role === 'user' ||
            (message.content &&
              (!pendingQuestionRun || message.runId !== pendingQuestionRun) &&
              !['pending', 'running', 'cancel_requested'].includes(message.runStatus))
          "
          :content="
            message.role === 'assistant'
              ? formatKnowledgeCitations(message.content, message.knowledgeSources)
              : message.content
          "
          :role="message.role"
          :sent-at="message.createdAt"
        />
      </div>
    </article>
    <article v-if="showProgress && lastAssistant < 0" class="message-row assistant">
      <div class="message-body"><slot name="progress" /></div>
    </article>
    <slot v-if="paused && lastAssistant < 0" name="pause" />
    <ChatEmptyState
      v-if="!messages.length && !showProgress && !paused"
      title="有什么可以帮你？"
      description="资料准备好后，描述目标即可开始工作。"
      :show-starters="false"
    />
  </section>
</template>

<style scoped lang="scss">
@use '../../../shared/styles/conversation' as conversation;
@include conversation.history;
@include conversation.messages;
.message-history.is-empty {
  display: flex;
  align-items: center;
  justify-content: center;
}
.work-message__inputs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 8px;
}
.message-row.user .work-message__inputs,
.message-row.user .work-message__skills {
  justify-content: flex-end;
}
.work-message__skills {
  display: flex;
  max-width: 100%;
  flex-wrap: wrap;
  gap: 6px;
  margin: 8px 0 2px;
}
.work-message__skill {
  display: inline-flex;
  min-width: 0;
  max-width: 100%;
  align-items: center;
  gap: 6px;
  padding: 2px 8px;
  border: 1px solid var(--gray-200);
  border-radius: 999px;
  background: var(--gray-25);
  color: var(--color-text);
  font-size: 12px;
  line-height: 1.5;
}
.work-message__skill :deep(.skill-identity-icon) {
  width: 14px;
  height: 14px;
  flex: 0 0 14px;
  font-size: 14px;
}
.work-message__skill-name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.work-message__skill small {
  flex-shrink: 0;
  color: var(--color-text-secondary);
  font-size: 11px;
}
.work-message__skill small.is-loaded {
  color: var(--color-success-700);
}
.work-schedule-draft {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  margin: 8px 0;
  padding: 10px 12px;
  border: 1px solid var(--ant-color-border, #d9d9d9);
  border-radius: 8px;
}
.work-schedule-draft strong {
  overflow-wrap: anywhere;
}
.work-schedule-draft :deep(.ant-btn) {
  margin-left: auto;
}
</style>
