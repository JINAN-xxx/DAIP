<script setup lang="ts">
import { Alert as AAlert, Button as AButton, Spin as ASpin } from 'ant-design-vue'
import { ArrowLeftOutlined, PlusOutlined, HistoryOutlined } from '@ant-design/icons-vue'
import { useRouter } from 'vue-router'
import { AiMessage } from '../../chat/public.ts'
import { CHAT_FILE_ACCEPT } from '../../../shared/attachmentQueue.ts'
import ConversationComposer from '../../../shared/components/ConversationComposer.vue'
import PendingSubmissionNotice from '../../../shared/components/PendingSubmissionNotice.vue'
import ConversationAddButton from '../../../shared/components/ConversationAddButton.vue'
import ConversationAddActions from '../../../shared/components/ConversationAddActions.vue'
import { SkillPicker } from '../../skills/public.ts'
import AttachmentCard from '../../../shared/components/AttachmentCard.vue'
import MessageActions from '../../../shared/components/MessageActions.vue'
import { computed, ref, watch } from 'vue'
import { formatFileSize } from '../../files/public.ts'
import AssistantMessageFiles from '../components/AssistantMessageFiles.vue'
import { formatKnowledgeCitations, preparationFinished } from '../../knowledge/public.ts'
import { identity } from '../../identity/public.ts'
import { isTerminal, runStatusLabel } from '../../../shared/stream.ts'
import AssistantWelcome from '../components/AssistantWelcome.vue'
import AssistantHistoryDialog from '../components/AssistantHistoryDialog.vue'
import { useAssistantWorkspace } from '../composables/useAssistantWorkspace.ts'
import { parseAssistantAttachments } from '../api/conversations.ts'

const router = useRouter()
const skillExecutionLabel: Record<string, string> = {
  waiting_sandbox: '等待执行环境',
  running: '技能脚本执行中',
  failed: '技能脚本执行失败'
}
const {
  agentId,
  plaza,
  queuedFiles,
  fileQueueReady,
  addFiles,
  removeFile,
  retryFile,
  agent,
  conversations,
  archivedHistory,
  selected,
  turns,
  older,
  hasMore,
  historyOpen,
  listLoading,
  olderLoading,
  error,
  listError,
  loading,
  history,
  configuration,
  name,
  welcome,
  canSend,
  outgoing,
  draft,
  submitError,
  sending,
  pending,
  confirmationNeeded,
  retryInput,
  confirming,
  outgoingVisible,
  outgoingRun,
  preparation,
  disconnected,
  stopping,
  stopAcknowledged,
  running,
  preparationLabel,
  send,
  stop,
  select,
  refreshList,
  loadOlder,
  recover,
  changeHistoryFilter,
  conversationChanged,
  removed
} = useAssistantWorkspace()
const fileInput = ref<HTMLInputElement | null>(null)
const composerSurface = ref<InstanceType<typeof ConversationComposer> | null>(null)
const addPanelOpen = ref(false)
function openFilePicker(): void {
  if (!canSend.value || confirmationNeeded.value) return
  addPanelOpen.value = false
  fileInput.value?.click()
}
watch([agentId, () => selected.value?.id], () => {
  addPanelOpen.value = false
})
const queuedFileBytes = computed(() =>
  queuedFiles.value.reduce((total, file) => total + file.sizeBytes, 0)
)
function chooseFiles(event: Event): void {
  const input = event.target as HTMLInputElement
  if (input.files) addFiles(input.files)
  input.value = ''
}
function pasteFiles(event: ClipboardEvent): void {
  if (event.clipboardData?.files.length) {
    event.preventDefault()
    addFiles(event.clipboardData.files)
  }
}
function dropFiles(event: DragEvent): void {
  if (event.dataTransfer?.files.length) addFiles(event.dataTransfer.files)
}
function composerKeydown(event: KeyboardEvent): void {
  if (
    event.key !== 'Enter' ||
    event.shiftKey ||
    event.ctrlKey ||
    event.altKey ||
    event.metaKey ||
    event.isComposing
  )
    return
  event.preventDefault()
  void send()
}
</script>

<template>
  <section class="assistant-chat workspace-chat-page">
    <AssistantHistoryDialog
      v-if="identity"
      :key="identity.id"
      v-model:open="historyOpen"
      :agent-id="agentId"
      :conversations="conversations"
      :selected-id="selected?.id"
      :locked-id="running || sending ? selected?.id : undefined"
      :pending-id="pending?.conversationId ?? undefined"
      :loading="listLoading"
      :error="listError"
      :more="hasMore"
      :archived="archivedHistory"
      @select="select"
      @refresh="refreshList()"
      @more="refreshList(true)"
      @filter="changeHistoryFilter"
      @changed="conversationChanged"
      @removed="removed"
    />
    <header class="chat-toolbar">
      <AButton
        type="text"
        class="chat-toolbar-action"
        aria-label="返回智能助手"
        title="返回智能助手"
        @click="router.push({ path: '/agents', query: plaza ? {} : { tab: 'mine' } })"
        ><ArrowLeftOutlined
      /></AButton>
      <h1 class="assistant-chat__name" :title="name">{{ name }}</h1>
      <button
        type="button"
        class="chat-toolbar-action"
        aria-label="历史记录"
        title="历史记录"
        aria-haspopup="dialog"
        aria-controls="assistant-history-dialog"
        :aria-expanded="historyOpen"
        @click="historyOpen = true"
      >
        <HistoryOutlined aria-hidden="true" /><span class="chat-toolbar__label">历史记录</span>
      </button>
      <AButton
        type="text"
        class="chat-toolbar-action"
        aria-label="新建对话"
        title="新建对话"
        @click="select()"
        ><PlusOutlined aria-hidden="true" /><span class="chat-toolbar__label"
          >新建对话</span
        ></AButton
      >
    </header>
    <div v-if="selected" class="chat-session-heading" :title="selected.title">
      {{ selected.title }}
    </div>
    <section ref="history" class="message-history" aria-label="助手消息" :aria-busy="loading">
      <ASpin v-if="loading" class="page-spinner" />
      <div v-if="older !== null" class="message-history__earlier">
        <AButton type="text" :loading="olderLoading" @click="loadOlder">加载更早消息</AButton>
      </div>
      <article v-if="!loading && agent" class="message-row assistant assistant-chat__welcome">
        <div class="message-body">
          <AssistantWelcome
            :text="welcome || configuration?.description || '你好，有什么可以帮你？'"
            :animate="!selected && !turns.length && !outgoing"
          />
        </div>
      </article>
      <template v-for="turn in turns" :key="turn.id">
        <article class="message-row user assistant-chat__question">
          <div class="message-body">
            <AssistantMessageFiles
              :agent-id="agentId"
              :conversation-id="selected?.id ?? null"
              :files="turn.attachments"
            />
            <p class="user-message">{{ turn.content }}</p>
            <MessageActions :content="turn.content" role="user" :sent-at="turn.createdAt" />
          </div>
        </article>
        <article class="message-row assistant assistant-chat__reply">
          <div class="message-body">
            <AiMessage
              :content="turn.run.text"
              :sources="turn.sources"
              :reasoning-content="turn.run.reasoning ?? ''"
              :loading="!isTerminal(turn.run)"
            />
            <AssistantMessageFiles
              :agent-id="agentId"
              :conversation-id="selected?.id ?? null"
              :files="parseAssistantAttachments(turn.run.result?.output_files)"
            />
            <small
              v-if="
                turn.run.status !== 'completed' || turn.run.result?.skill_execution === 'failed'
              "
              class="message-run-status"
              :class="{ 'is-failed': !!turn.run.error }"
              >{{
                skillExecutionLabel[String(turn.run.result?.skill_execution)] ||
                runStatusLabel[turn.run.status]
              }}<template v-if="turn.run.error"> · {{ turn.run.error.message }}</template></small
            >
            <MessageActions
              :content="formatKnowledgeCitations(turn.run.text, turn.sources)"
              :sent-at="turn.run.created_at"
            />
          </div>
        </article>
      </template>
      <template v-if="outgoingVisible && outgoing">
        <article class="message-row user assistant-chat__question">
          <div class="message-body">
            <AssistantMessageFiles
              :agent-id="agentId"
              :conversation-id="outgoing.conversationId"
              :files="outgoing.attachments"
              disabled
            />
            <p class="user-message">{{ outgoing.content }}</p>
            <MessageActions
              :content="outgoing.content"
              role="user"
              :sent-at="outgoing.sentAt || preparation?.created_at || outgoingRun?.created_at || ''"
            />
          </div>
        </article>
        <article class="message-row assistant assistant-chat__reply assistant-chat__pending">
          <div class="message-body">
            <AiMessage
              v-if="outgoingRun"
              :content="outgoingRun.text"
              :sources="preparation?.hits ?? []"
              :reasoning-content="outgoingRun.reasoning ?? ''"
              :loading="!isTerminal(outgoingRun)"
            />
            <div
              v-else-if="sending || (preparation && !preparationFinished(preparation))"
              class="assistant-progress"
              role="status"
            >
              <ASpin size="small" /><span>{{ sending ? '正在提交…' : preparationLabel }}</span>
            </div>
            <p v-else-if="outgoing.stage === 'cancelled'" class="message-run-status">已停止检索</p>
            <PendingSubmissionNotice
              v-if="confirmationNeeded && !sending"
              :detail="outgoing.error"
              :busy="confirming"
              :disabled="loading || running"
              @confirm="send(true)"
            />
            <p v-else-if="outgoing.error" class="message-run-status is-failed" role="alert">
              {{ outgoing.error }}
            </p>
            <AssistantMessageFiles
              v-if="outgoingRun"
              :agent-id="agentId"
              :conversation-id="outgoing.conversationId"
              :files="parseAssistantAttachments(outgoingRun.result?.output_files)"
            />
            <p
              v-if="outgoingRun && skillExecutionLabel[String(outgoingRun.result?.skill_execution)]"
              class="message-run-status"
              role="status"
            >
              {{ skillExecutionLabel[String(outgoingRun.result?.skill_execution)] }}
            </p>
            <MessageActions
              v-if="outgoingRun"
              :content="formatKnowledgeCitations(outgoingRun.text, preparation?.hits ?? [])"
              :sent-at="outgoingRun.created_at"
            />
          </div>
        </article>
      </template>
      <article
        v-if="error || (confirmationNeeded && !outgoingVisible && !sending) || disconnected"
        class="message-row assistant assistant-chat__notice"
      >
        <div class="message-body">
          <AAlert v-if="error" type="error" :message="error" show-icon />
          <PendingSubmissionNotice
            v-if="confirmationNeeded && !outgoingVisible && !sending"
            :busy="confirming"
            :disabled="loading || running"
            @confirm="send(true)"
          />
          <AButton v-if="disconnected" @click="recover">恢复查看</AButton>
        </div>
      </article>
    </section>
    <ConversationComposer
      ref="composerSurface"
      v-model="draft"
      input-label="发送给助手的消息"
      :placeholder="`向${name}发送消息`"
      :max-rows="7"
      :expanded-panel="addPanelOpen"
      :selecting-skills="addPanelOpen"
      :disabled="!canSend || confirmationNeeded"
      :submit-disabled="
        !canSend || (!draft.trim() && !queuedFiles.length) || !fileQueueReady || confirmationNeeded
      "
      :sending="sending"
      :running="running"
      :stopping="stopping"
      :stop-disabled="stopAcknowledged"
      submit-label="发送"
      @dragover.prevent
      @drop.prevent="dropFiles"
      @paste="pasteFiles"
      @keydown="composerKeydown"
      @send="send()"
      @stop="stop"
    >
      <template #notice>
        <div v-if="submitError" class="composer-notice">
          <AAlert type="error" :message="submitError" show-icon />
        </div>
        <div v-if="selected?.archived" class="composer-notice">
          <AAlert type="info" message="会话已归档，取消归档后可继续对话。" show-icon />
        </div>
        <div v-if="retryInput" class="composer-notice">
          <AAlert type="info" message="未查到原提交，请重新输入消息或添加附件。" show-icon />
        </div>
        <div v-if="agent?.status === 'disabled'" class="composer-notice">
          <AAlert type="info" message="助手尚未启用，启用后可开始正式对话。" show-icon />
        </div>
      </template>
      <template #prefix>
        <div
          v-if="queuedFiles.length && !sending && !confirmationNeeded"
          class="assistant-file-queue"
          role="region"
          aria-label="待发送附件"
          tabindex="0"
        >
          <AttachmentCard
            v-for="file in queuedFiles"
            :key="file.id"
            :filename="file.fileName"
            :size-label="formatFileSize(file.sizeBytes)"
            :mime="file.kind === 'image' ? 'image/*' : ''"
            :preview-url="file.previewUrl"
            :status="file.status"
            :error="file.error"
            :disabled="!canSend || confirmationNeeded"
            @retry="retryFile(file.id)"
            @remove="removeFile(file.id)"
          />
        </div>
        <p
          v-if="queuedFiles.length && !sending && !confirmationNeeded"
          class="file-queue-usage"
          aria-label="附件总大小"
        >
          {{ formatFileSize(queuedFileBytes) }} / 50 MB
        </p>
      </template>
      <template #before-surface>
        <input
          ref="fileInput"
          type="file"
          multiple
          :accept="CHAT_FILE_ACCEPT"
          aria-label="选择助手附件"
          class="attachment-input"
          @change="chooseFiles"
        />
        <SkillPicker
          v-model:open="addPanelOpen"
          :show-skills="false"
          composer-panel
          :disabled="!canSend || confirmationNeeded"
          @dismiss="composerSurface?.focus()"
        >
          <template #actions>
            <ConversationAddActions
              :disabled="!canSend || confirmationNeeded"
              @attach="openFilePicker"
            />
          </template>
        </SkillPicker>
      </template>
      <template #tools>
        <ConversationAddButton
          label="添加助手资料"
          :disabled="!canSend || confirmationNeeded"
          :open="addPanelOpen"
          @toggle="addPanelOpen = !addPanelOpen"
        />
      </template>
    </ConversationComposer>
  </section>
</template>

<style scoped lang="scss">
@use '../../../shared/styles/conversation' as conversation;

.attachment-input {
  display: none;
}
.assistant-file-queue {
  display: flex;
  gap: 8px;
  overflow-x: auto;
  scrollbar-width: none;
  flex-shrink: 0;
  padding: 2px 0;
}
.assistant-file-queue::-webkit-scrollbar {
  display: none;
}
.file-queue-usage {
  margin: 6px 0 12px;
  color: var(--color-text-tertiary);
  font-size: var(--workspace-font-size-caption);
}

.assistant-chat {
  --workspace-font-size-chat: 17px;
  --workspace-line-height-chat: 1.8;
  --chat-column-width: 920px;
  --chat-gutter: 24px;
  --chat-composer-padding: 20px;
  --chat-inset: calc(var(--chat-gutter) + var(--chat-composer-padding) + 1px);
  height: 100%;
  min-height: 0;
  min-width: 0;
  display: flex;
  flex-direction: column;
  background: var(--bg-container);
  font-family: var(--workspace-font-family);
}
.chat-toolbar {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  gap: 8px;
  min-height: 70px;
  padding: 12px 24px;
}
.assistant-chat__name {
  min-width: 0;
  flex: 1;
  margin: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 16px;
  font-weight: 500;
}
button.chat-toolbar-action {
  display: inline-flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: center;
  gap: 6px;
  height: var(--workspace-control-height);
  padding: 0 12px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--color-text);
  font: inherit;
  cursor: pointer;
}
button.chat-toolbar-action:hover {
  background: var(--gray-50);
}
button.chat-toolbar-action:focus-visible {
  outline: 2px solid var(--main-color);
  outline-offset: 2px;
}
.chat-session-heading {
  flex-shrink: 0;
  padding: 0 28px;
  color: var(--color-text-tertiary);
  font-size: 12px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.message-history {
  min-height: 0;
  flex: 1;
  overflow: auto;
  padding: 24px max(var(--chat-inset), calc((100% - var(--chat-column-width)) / 2));
  background: transparent;
}
.message-history__earlier {
  text-align: center;
  margin-bottom: 12px;
}
.message-row {
  align-items: flex-start;
  display: flex;
  max-width: var(--chat-column-width);
  margin: 0 auto 30px;
}
.message-row.user {
  justify-content: flex-end;
}
.message-body {
  min-width: 0;
  max-width: 100%;
  overflow-wrap: anywhere;
}
.message-row.assistant .message-body {
  flex: 1;
}
.message-row.user .message-body {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  max-width: 85%;
  text-align: left;
}
.user-message {
  @include conversation.user-bubble;
}
.message-run-status {
  display: block;
  margin-top: 8px;
  color: var(--color-text-secondary);
  font-size: 12px;
}
.message-run-status.is-failed {
  color: var(--workspace-danger);
}
.assistant-progress {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 32px;
  color: var(--color-text-secondary);
  font-size: var(--workspace-font-size-helper);
  line-height: var(--workspace-line-height);
}
.assistant-chat__pending :deep(.ant-btn),
.assistant-chat__notice :deep(.ant-btn) {
  margin-top: 8px;
}
.assistant-chat__notice .message-body {
  display: grid;
  gap: 8px;
}
.composer-notice {
  display: grid;
  flex-shrink: 0;
  gap: 8px;
  margin-bottom: 10px;
  overflow: auto;
}
.composer-notice :deep(.ant-alert) {
  border-radius: 12px;
}
@media (max-width: 760px) {
  .assistant-chat {
    --chat-gutter: 14px;
    --chat-composer-padding: 16px;
  }
  .chat-toolbar {
    padding: 12px 14px;
  }
  .chat-session-heading {
    padding: 0 18px;
  }
}
@media (max-width: 600px) {
  .chat-toolbar__label {
    display: none;
  }
  button.chat-toolbar-action {
    width: var(--workspace-control-height);
    padding: 0;
  }
}
</style>
