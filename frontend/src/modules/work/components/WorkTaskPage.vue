<script setup lang="ts">
import WorkspaceDropdown from '../../../shared/components/WorkspaceDropdown.vue'
import { computed, ref, watch } from 'vue'
import {
  Alert as AAlert,
  Button as AButton,
  Drawer as ADrawer,
  Form as AForm,
  FormItem as AFormItem,
  Input as AInput,
  Menu as AMenu,
  MenuItem as AMenuItem,
  Modal as AModal,
  Select as ASelect,
  Textarea as ATextarea
} from 'ant-design-vue'
import {
  CheckCircleOutlined,
  EditOutlined,
  FileSearchOutlined,
  FileTextOutlined,
  MoreOutlined,
  ReloadOutlined,
  RobotOutlined,
  ThunderboltOutlined
} from '@ant-design/icons-vue'
import type {
  UpdateWorkBody,
  WorkApprovalResponse,
  WorkArtifact,
  WorkInput,
  WorkOptions,
  WorkStatus,
  WorkTask
} from '../api/index.ts'
import type { WorkTurnInput, WorkUpload } from '../composables/turns.ts'
import {
  pendingQuestion,
  pendingWorkInputs,
  validateWorkGoal,
  validateWorkMessage,
  validateWorkTitle,
  workExecutionLabel
} from '../presentation.ts'
import ConversationComposer from '../../../shared/components/ConversationComposer.vue'
import ConversationFileZone from '../../../shared/components/ConversationFileZone.vue'
import PendingSubmissionNotice from '../../../shared/components/PendingSubmissionNotice.vue'
import ConversationAddButton from '../../../shared/components/ConversationAddButton.vue'
import ConversationAddActions from '../../../shared/components/ConversationAddActions.vue'
import AttachmentCard from '../../../shared/components/AttachmentCard.vue'
import { formatFileSize } from '../../files/public.ts'
import WorkMessageTimeline from './WorkMessageTimeline.vue'
import type { ScheduleDraft } from '../api/schedules.ts'
import WorkExecutionPanel from './WorkExecutionPanel.vue'
import { executionTurns, type ExecutionTurn } from '../executionHistory.ts'
import WorkPauseSummary from './WorkPauseSummary.vue'
import WorkFilesPanel from './WorkFilesPanel.vue'
import WorkUploadList from './WorkUploadList.vue'
import WorkArtifactPreview from './WorkArtifactPreview.vue'
import { canUseCapability } from '../../identity/public.ts'
import { errorMessage } from '../../../shared/http.ts'
import { useConfirmation } from '../../../shared/composables/useConfirmation.ts'
import { SkillPicker } from '../../skills/public.ts'
import WorkApprovalCard from './WorkApprovalCard.vue'
import WorkQuestionCard from './WorkQuestionCard.vue'
import WorkApprovalMode from './WorkApprovalMode.vue'
import WorkSelectedSkills from './WorkSelectedSkills.vue'

const props = defineProps<{
  task: WorkTask
  locked: boolean
  stoppable: boolean
  stopDisabled: boolean
  canRecover: boolean
  runError: string
  retryKind: string
  canEdit: boolean
  canRun: boolean
  options: WorkOptions | null
  optionsLoading: boolean
  optionsError: string
  uploading: boolean
  uploads: WorkUpload[]
  mutating: boolean
  detachInput: (fileId: string) => Promise<boolean>
  initialMessage?: string
  initialSkillSlugs?: string[]
}>()
const emit = defineEmits<{
  cancel: []
  decide: [decision: WorkApprovalResponse]
  retry: []
  retryOptions: []
  upload: [files: File[]]
  retryUpload: [id: string]
  removeUpload: [id: string]
  save: [changes: Omit<UpdateWorkBody, 'expected_version'>, done: () => void]
  send: [payload: WorkTurnInput, restore: () => void]
  status: [status: WorkStatus]
  'save-schedule': [draft: ScheduleDraft]
}>()
const message = ref(props.initialMessage ?? ''),
  turnSkills = ref([...(props.initialSkillSlugs ?? [])]),
  fileInput = ref<HTMLInputElement | null>(null)
const composerSurface = ref<InstanceType<typeof ConversationComposer> | null>(null)
const editorOpen = ref(false),
  skillsOpen = ref(false),
  modelOpen = ref(false),
  filesOpen = ref(false),
  infoOpen = ref(false)
const editingTitle = ref(''),
  editingGoal = ref('')
const previewArtifact = ref<WorkArtifact | null>(null)
const confirmation = useConfirmation()
const removingInputId = ref('')
const inputError = ref('')
watch(
  () => props.task.taskId,
  () => {
    previewArtifact.value = null
    filesOpen.value = false
  },
  { flush: 'sync' }
)
const isAgent = computed(() => props.task.mode === 'agent')
const question = computed(() => pendingQuestion(props.task))
const choices = ref<string[]>([])
const answerDraft = ref('')
const composerText = computed({
  get: () => (question.value ? answerDraft.value : message.value),
  set: (value: string) => {
    if (question.value) answerDraft.value = value
    else message.value = value
  }
})
const waitingInteraction = computed(
  () => props.task.executionState === 'waiting_approval' || !!question.value
)
const questionOpen = ref(true)
watch(
  () => question.value?.id,
  () => {
    questionOpen.value = true
    choices.value = []
    answerDraft.value = ''
    skillsOpen.value = false
  }
)
const placeholder = computed(() => {
  if (question.value?.kind === 'plan') return '输入修改意见，或在上方确认计划…'
  if (question.value?.kind === 'choice') return '可直接回复其他方案，或补充说明…'
  return props.task.executionState === 'waiting_input' ? '补充所需信息后继续' : undefined
})
const currentApproval = computed(() =>
  waitingInteraction.value
    ? props.task.steps.find((step) => step.kind === 'approval' && step.status === 'pending')
    : undefined
)
const approvalOpen = ref(false)
watch(
  () => [currentApproval.value?.id, props.canRun] as const,
  ([id, canRun]) => {
    approvalOpen.value = Boolean(id && canRun)
  },
  { immediate: true }
)
const approvalMode = computed(() => props.task.configuration?.approvalMode ?? 'confirm')
function selectApprovalMode(value: unknown): void {
  if ((value === 'confirm' || value === 'auto') && value !== approvalMode.value)
    emit('save', { approval_mode: value }, () => {})
}
const pendingInputs = computed(() => pendingWorkInputs(props.task))
const pendingInputIds = computed(() => new Set(pendingInputs.value.map((file) => file.fileId)))
const canRemoveInputs = computed(
  () => props.canEdit && props.task.status === 'active' && !waitingInteraction.value
)
const showComposer = computed(
  () => isAgent.value && props.task.status === 'active' && (props.canRun || props.stoppable)
)
const canAddFiles = computed(
  () => showComposer.value && props.canRun && !props.locked && !waitingInteraction.value
)
const canUseSkills = computed(() => props.canRun && canUseCapability('skills', 'use'))
const canConfigureSkills = computed(() => props.canEdit && canUseCapability('skills', 'use'))
const skillSlugs = computed(() => props.task.configuration?.skillSlugs ?? [])
const legacyMembers = computed(() => [
  ...new Set(props.task.members.map((member) => member.agentNameSnapshot))
])
const canSend = computed(
  () =>
    props.canRun &&
    isAgent.value &&
    !props.locked &&
    !props.mutating &&
    !props.uploads.length &&
    (question.value
      ? Boolean(answerDraft.value.trim() || choices.value.length)
      : !waitingInteraction.value &&
        (validateWorkMessage(message.value).valid ||
          (!message.value.trim() && props.task.executionState === 'paused')))
)
const stateLabel = computed(() =>
  !isAgent.value
    ? '历史任务'
    : props.task.status === 'archived'
      ? '已归档'
      : props.task.status === 'completed'
        ? '已结束'
        : workExecutionLabel[props.task.executionState]
)
const paused = computed(
  () => isAgent.value && props.task.executionState === 'paused' && props.task.status === 'active'
)
const latestRunId = computed(
  () =>
    props.task.currentRunId ??
    [...props.task.messages].reverse().find((item) => item.role === 'assistant' && item.runId)
      ?.runId
)
const turns = computed(() =>
  executionTurns(props.task.messages, props.task.steps, props.task.currentRunId)
)
const latestTurn = computed<ExecutionTurn>(() => {
  const run = latestRunId.value
  return (
    (run && turns.value.get(run)) || {
      runs: new Map(),
      steps: props.task.steps,
      stepCount: props.task.steps.length,
      toolCount: props.task.steps.filter((step) => step.kind === 'tool').length
    }
  )
})
const modelId = computed(() => props.task.configuration?.modelId ?? props.task.modelId ?? undefined)
const modelOptions = computed(() => {
  const options = (props.options?.models ?? []).map((model) => ({
    value: model.id,
    label: model.name
  }))
  return modelId.value && !options.some((item) => item.value === modelId.value)
    ? [
        {
          value: modelId.value,
          label: props.optionsLoading ? '加载模型…' : '当前模型不可用',
          disabled: true
        },
        ...options
      ]
    : options
})
const artifactCount = computed(
  () => new Set(props.task.artifacts.map((item) => item.logicalPath)).size
)
const showProgress = computed(
  () => isAgent.value && !!(props.task.plan.length || latestTurn.value.stepCount || props.stoppable)
)
function selectModel(value: unknown): void {
  if (
    typeof value !== 'string' ||
    value === modelId.value ||
    props.locked ||
    props.mutating ||
    !props.canEdit ||
    !props.options?.models.some((model) => model.id === value)
  )
    return
  emit('save', { model_id: value }, () => {
    modelOpen.value = false
  })
}
function selectSkills(slugs: string[]): void {
  if (props.locked || props.mutating || !props.canEdit || slugs.length > 5) return
  emit('save', { skill_slugs: [...slugs] }, () => {})
}
watch(
  () => props.initialMessage,
  (value) => {
    if (!message.value && value) message.value = value
  }
)
watch(
  () => props.initialSkillSlugs,
  (slugs) => {
    if (!turnSkills.value.length && slugs?.length) turnSkills.value = [...slugs]
  }
)
function answerQuestion(confirmPlan = false): void {
  const current = question.value
  if (!current || props.locked || !props.canRun || props.mutating) return
  const text = answerDraft.value.trim()
  const selected = [...choices.value]
  if (!text && !selected.length && !confirmPlan) return
  const answer = {
    step_id: current.id,
    ...(text ? { text } : {}),
    ...(selected.length ? { choices: selected } : {}),
    ...(confirmPlan && !text && current.kind === 'plan' ? { confirm_plan: true } : {})
  }
  // Keep the draft until the server replaces this question, including on retry.
  emit('send', { message: '', resume: true, answer }, () => {})
}
function send(): void {
  if (!canSend.value) return
  if (question.value) {
    answerQuestion()
    return
  }
  if (!message.value.trim() && props.task.executionState === 'paused') {
    emit('retry')
    return
  }
  const content = message.value.trim()
  const skills = canUseSkills.value ? [...turnSkills.value] : []
  message.value = ''
  turnSkills.value = []
  skillsOpen.value = false
  emit('send', { message: content, skillSlugs: skills }, () => {
    if (!message.value) message.value = content
    if (!turnSkills.value.length) turnSkills.value = skills
  })
}
function keydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && question.value && !event.isComposing && event.keyCode !== 229) {
    questionOpen.value = false
    return
  }
  if (
    event.key === 'Enter' &&
    !event.isComposing &&
    event.keyCode !== 229 &&
    !event.shiftKey &&
    !event.ctrlKey &&
    !event.metaKey &&
    !event.altKey
  ) {
    event.preventDefault()
    send()
  }
}
function openEditor(): void {
  editingTitle.value = props.task.title
  editingGoal.value = props.task.goal
  editorOpen.value = true
}
function saveEditor(): void {
  const goal = editingGoal.value.trim()
  if (
    props.locked ||
    !validateWorkTitle(editingTitle.value).valid ||
    (goal ? !validateWorkGoal(goal).valid : !!props.task.goal.trim())
  )
    return
  emit('save', { title: editingTitle.value.trim(), ...(goal ? { goal } : {}) }, () => {
    editorOpen.value = false
  })
}
function chooseFiles(): void {
  if (!canAddFiles.value) return
  skillsOpen.value = false
  fileInput.value?.click()
}
function attachFiles(files: File[]): void {
  if (!canAddFiles.value || !files.length) return
  skillsOpen.value = false
  emit('upload', files)
}
function picked(event: Event): void {
  const input = event.target as HTMLInputElement,
    files = [...(input.files ?? [])]
  input.value = ''
  attachFiles(files)
}
async function removeInput(file: WorkInput): Promise<void> {
  if (!canRemoveInputs.value || props.locked || removingInputId.value) return
  const name =
    props.task.inputs.filter((item) => item.name === file.name).length > 1
      ? `${file.name}（v${file.version}）`
      : file.name
  if (!(await confirmation.confirm(`从任务中移除“${name}”？`))) return
  if (!canRemoveInputs.value || props.locked || !pendingInputIds.value.has(file.fileId)) return
  removingInputId.value = file.fileId
  inputError.value = ''
  try {
    await props.detachInput(file.fileId)
  } catch (reason) {
    inputError.value = errorMessage(reason)
  } finally {
    removingInputId.value = ''
  }
}
</script>
<template>
  <ConversationFileZone
    as="section"
    class="work-task-page"
    :enabled="canAddFiles"
    @files="attachFiles"
  >
    <header class="work-task-header">
      <div class="work-task-header__copy">
        <h1>{{ task.title || '新任务' }}</h1>
        <span v-if="!isAgent || task.status !== 'active'" class="work-task-status">{{
          stateLabel
        }}</span>
      </div>
      <div class="work-task-header__actions">
        <AButton
          v-if="isAgent"
          type="text"
          class="work-task-header__files"
          aria-label="查看资料与成果"
          @click="filesOpen = true"
          ><FileTextOutlined /><span>资料与成果</span
          ><span v-if="artifactCount" class="work-file-count">{{ artifactCount }}</span></AButton
        >
        <WorkspaceDropdown :trigger="['click']"
          ><AButton type="text" aria-label="更多任务操作"><MoreOutlined /></AButton
          ><template #overlay
            ><AMenu
              ><AMenuItem @click="infoOpen = true"
                ><FileSearchOutlined aria-hidden="true" />查看完整目标</AMenuItem
              ><AMenuItem
                v-if="isAgent && canEdit"
                :disabled="locked || waitingInteraction"
                @click="openEditor"
                ><EditOutlined aria-hidden="true" />编辑任务信息</AMenuItem
              ><AMenuItem
                v-if="isAgent && canEdit && !showComposer"
                :disabled="locked || mutating"
                @click="modelOpen = true"
                ><RobotOutlined aria-hidden="true" />选择模型</AMenuItem
              ><AMenuItem
                v-if="isAgent && canConfigureSkills && !showComposer"
                :disabled="locked || mutating"
                @click="skillsOpen = true"
                ><ThunderboltOutlined aria-hidden="true" />选择技能</AMenuItem
              ><AMenuItem
                v-if="isAgent && canEdit && task.status === 'active'"
                :disabled="locked || waitingInteraction"
                @click="emit('status', 'completed')"
                ><CheckCircleOutlined aria-hidden="true" />结束任务</AMenuItem
              ><AMenuItem
                v-if="isAgent && canEdit && task.status === 'completed'"
                :disabled="locked"
                @click="emit('status', 'active')"
                ><ReloadOutlined aria-hidden="true" />重新打开</AMenuItem
              ></AMenu
            ></template
          ></WorkspaceDropdown
        >
      </div>
    </header>
    <div class="work-task-layout">
      <div class="work-task-conversation">
        <AAlert
          v-if="!isAgent"
          class="work-task-notice"
          type="info"
          show-icon
          message="历史任务仅供查看，新建任务可自动规划并处理资料。"
        />
        <AAlert
          v-else-if="task.status !== 'active'"
          class="work-task-notice"
          :type="task.status === 'archived' ? 'info' : 'success'"
          show-icon
          :message="
            task.status === 'archived'
              ? '任务已归档，资料和成果继续保留。'
              : '任务已结束，重新打开后可以继续修改。'
          "
        />
        <PendingSubmissionNotice
          v-if="runError && retryKind === 'uncertain' && !canRecover"
          class="work-task-notice"
          :detail="runError"
          :can-confirm="isAgent && task.status === 'active' && canRun"
          @confirm="emit('retry')"
        />
        <AAlert
          v-else-if="runError && (!paused || canRecover || !retryKind || retryKind === 'unstarted')"
          class="work-task-notice"
          :type="retryKind === 'unstarted' || task.executionState === 'paused' ? 'info' : 'error'"
          show-icon
          :message="runError"
          ><template #action
            ><AButton
              v-if="
                isAgent &&
                task.status === 'active' &&
                (canRecover ||
                  (canRun && !!retryKind && !locked && task.executionState !== 'paused'))
              "
              size="small"
              @click="emit('retry')"
              >{{ canRecover ? '恢复查看' : '继续执行' }}</AButton
            ></template
          ></AAlert
        >
        <WorkMessageTimeline
          :task-id="task.taskId"
          :messages="task.messages"
          :inputs="task.inputs"
          :artifacts="task.artifacts"
          :steps="task.steps"
          :can-save-schedules="canRun && canUseCapability('work', 'create')"
          :legacy="!isAgent"
          :show-progress="showProgress"
          :paused="paused"
          @preview="previewArtifact = $event"
          @open-input="filesOpen = true"
          @save-schedule="emit('save-schedule', $event)"
        >
          <template #progress>
            <WorkExecutionPanel
              :key="latestRunId ?? task.taskId"
              :task-id="task.taskId"
              :plan="task.plan"
              :turn="latestTurn"
              :state="task.executionState"
              :busy="stoppable"
            />
          </template>
          <template #history="{ reply }">
            <WorkExecutionPanel
              v-if="isAgent && reply.runId && turns.get(reply.runId)?.stepCount"
              :key="reply.runId"
              :task-id="task.taskId"
              :plan="[]"
              :turn="turns.get(reply.runId)!"
              :state="reply.runStatus === 'failed' ? 'failed' : 'completed'"
              :busy="false"
            />
          </template>
          <template #pause>
            <WorkPauseSummary
              :task="task"
              :steps="latestTurn.steps"
              :can-run="canRun"
              :disabled="locked || canRecover || mutating || !!uploads.length"
              @preview="previewArtifact = $event"
              @resume="emit('retry')"
            />
          </template>
        </WorkMessageTimeline>
        <AAlert
          v-if="waitingInteraction && (!showComposer || (!currentApproval && !question) || !canRun)"
          class="work-task-notice"
          type="warning"
          show-icon
          :message="question ? '任务正在等待回复' : '任务正在等待确认操作'"
        />
        <ConversationComposer
          v-if="showComposer"
          ref="composerSurface"
          v-model="composerText"
          class="work-composer"
          input-label="工作消息"
          :placeholder="placeholder"
          :shortcuts="{
            skills: canUseSkills && !locked && !waitingInteraction && !mutating,
            attachments: canAddFiles
          }"
          :max-length="question ? 4000 : 32000"
          :max-rows="7"
          :disabled="locked || (waitingInteraction && !question) || !canRun"
          :running="stoppable"
          :selecting-skills="skillsOpen"
          :expanded-panel="
            skillsOpen || (!!currentApproval && approvalOpen) || (!!question && questionOpen)
          "
          :stop-disabled="stopDisabled"
          stop-label="停止"
          :submit-disabled="!canSend"
          :submit-label="paused && !message.trim() ? '继续任务' : '发送'"
          @keydown="keydown"
          @select-skill="skillsOpen = true"
          @add-attachment="chooseFiles"
          @send="send"
          @stop="emit('cancel')"
        >
          <template #notice>
            <WorkQuestionCard
              v-if="question && canRun"
              :key="question.id"
              v-model:open="questionOpen"
              v-model:choices="choices"
              v-model:text="answerDraft"
              :question="question"
              :disabled="locked || mutating"
              @submit="answerQuestion($event)"
              @keydown="keydown"
            />
            <WorkApprovalCard
              v-if="currentApproval && canRun"
              v-model:open="approvalOpen"
              :step="currentApproval"
              :disabled="locked"
              :error="runError"
              @decide="emit('decide', $event)"
            />
            <AAlert v-if="optionsError" type="error" show-icon :message="optionsError">
              <template #action
                ><AButton size="small" @click="emit('retryOptions')">重试</AButton></template
              >
            </AAlert>
          </template>
          <template #before-surface
            ><input
              ref="fileInput"
              class="work-composer__input"
              type="file"
              multiple
              aria-label="选择工作资料"
              @change="picked"
            />
            <SkillPicker
              v-model:open="skillsOpen"
              v-model:slugs="turnSkills"
              :show-skills="canUseSkills"
              composer-panel
              :disabled="locked || mutating || waitingInteraction"
              @dismiss="composerSurface?.focus()"
            >
              <template #actions>
                <ConversationAddActions :disabled="!canAddFiles" @attach="chooseFiles" />
              </template>
            </SkillPicker>
          </template>
          <template #prefix>
            <WorkUploadList
              :uploads="uploads"
              :locked="!canAddFiles"
              @retry="emit('retryUpload', $event)"
              @remove="emit('removeUpload', $event)"
            />
            <div v-if="pendingInputs.length" class="work-inputs" aria-label="待发送附件">
              <AttachmentCard
                v-for="file in pendingInputs"
                :key="file.fileId"
                :filename="file.name"
                :size-label="formatFileSize(file.size)"
                :mime="file.mime"
                :removable="canRemoveInputs"
                :disabled="locked"
                openable
                @open="filesOpen = true"
                @remove="removeInput(file)"
              />
            </div>
            <WorkSelectedSkills
              :slugs="turnSkills"
              :options="options"
              :disabled="locked || mutating"
              @remove="turnSkills = turnSkills.filter((slug) => slug !== $event)"
            />
          </template>
          <template #tools>
            <ConversationAddButton
              :open="skillsOpen"
              :disabled="
                !canAddFiles && (!canUseSkills || locked || waitingInteraction || mutating)
              "
              :uploading="uploading"
              @toggle="skillsOpen = !skillsOpen"
            />
            <WorkApprovalMode
              :mode="approvalMode"
              :disabled="locked || waitingInteraction || mutating || !canEdit"
              @change="selectApprovalMode"
            />
          </template>
          <template #controls>
            <ASelect
              class="model-select"
              :value="modelId"
              :options="modelOptions"
              aria-label="选择工作模型"
              placeholder="选择工作模型"
              show-search
              option-filter-prop="label"
              :loading="optionsLoading"
              :disabled="locked || waitingInteraction || mutating || !canEdit || optionsLoading"
              @update:value="selectModel"
            />
          </template>
        </ConversationComposer>
        <AAlert
          v-else-if="isAgent && task.status === 'active'"
          class="work-task-notice"
          type="info"
          show-icon
          message="当前账号可以查看任务，但没有执行权限。"
        />
      </div>
    </div>
    <ADrawer
      v-if="isAgent"
      v-model:open="filesOpen"
      title="资料与成果"
      placement="right"
      :width="420"
      :body-style="{ padding: 0 }"
      ><WorkFilesPanel
        :task-id="task.taskId"
        :inputs="task.inputs"
        :artifacts="task.artifacts"
        :uploading="uploading"
        :uploads="uploads"
        :can-upload="canAddFiles && task.status === 'active'"
        :can-remove="canRemoveInputs"
        :locked="locked"
        :pending-input-ids="pendingInputIds"
        :removing-input-id="removingInputId"
        :remove-error="inputError"
        @upload="emit('upload', $event)"
        @retry-upload="emit('retryUpload', $event)"
        @remove-upload="emit('removeUpload', $event)"
        @remove="removeInput"
        @dismiss-remove-error="inputError = ''"
        @preview="previewArtifact = $event"
    /></ADrawer>
    <WorkArtifactPreview
      :task-id="task.taskId"
      :artifact="previewArtifact"
      :artifacts="task.artifacts"
      @close="previewArtifact = null"
      @select="previewArtifact = $event"
    />
    <AModal
      v-model:open="editorOpen"
      title="编辑任务信息"
      :ok-button-props="{ disabled: locked }"
      @ok="saveEditor"
      ><AForm layout="vertical"
        ><AFormItem label="标题" name="title"
          ><AInput v-model:value="editingTitle" :maxlength="100" /></AFormItem
        ><AFormItem label="工作目标" name="goal"
          ><ATextarea v-model:value="editingGoal" :maxlength="32000" :rows="5" /></AFormItem></AForm
    ></AModal>
    <AModal v-model:open="modelOpen" title="选择模型" :footer="null"
      ><ASelect
        style="width: 100%"
        :value="modelId"
        :options="modelOptions"
        aria-label="选择工作模型"
        show-search
        option-filter-prop="label"
        :loading="optionsLoading"
        :disabled="locked || waitingInteraction || mutating || !canEdit || optionsLoading"
        @update:value="selectModel"
    /></AModal>
    <AModal v-if="!showComposer" v-model:open="skillsOpen" title="技能" :footer="null">
      <WorkSelectedSkills
        :slugs="skillSlugs"
        :options="options"
        :disabled="locked || mutating || !canEdit"
        @remove="selectSkills(skillSlugs.filter((slug) => slug !== $event))"
      />
      <SkillPicker
        v-model:open="skillsOpen"
        :slugs="skillSlugs"
        :disabled="(locked && !mutating) || !canEdit"
        :busy="mutating"
        @update:slugs="selectSkills"
      />
    </AModal>
    <AModal v-model:open="infoOpen" title="工作目标" :footer="null"
      ><p class="work-info-goal">{{ task.goal || '上传资料并发送目标后开始工作。' }}</p>
      <div v-if="!isAgent && legacyMembers.length" class="work-info-members">
        <strong>历史参与助手</strong>
        <p>{{ legacyMembers.join('、') }}</p>
      </div></AModal
    >
  </ConversationFileZone>
</template>
<style scoped>
.work-task-page {
  min-height: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--bg-container);
  color: var(--color-text);
  font-family: var(--workspace-font-family);
}
.work-task-header {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: 38px;
  padding: 0 24px 4px 28px;
}
.work-task-header__copy {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
  flex: 1;
}
.work-task-header h1 {
  min-width: 0;
  overflow: hidden;
  margin: 0;
  color: var(--color-text-tertiary);
  font-size: 12px;
  font-weight: 400;
  line-height: 1.6;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.work-task-status {
  flex-shrink: 0;
  color: var(--color-text-tertiary);
  font-size: 12px;
}
.work-task-header__actions {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  gap: 2px;
}
.work-task-header__actions :deep(.ant-btn) {
  height: 30px;
  padding: 0 8px;
  color: var(--color-text-secondary);
  font-size: 12px;
}
.work-file-count {
  display: inline-grid;
  min-width: 18px;
  height: 18px;
  margin-left: 4px;
  padding: 0 4px;
  place-items: center;
  border-radius: 6px;
  background: var(--gray-50);
  font-size: 11px;
}
.work-task-layout,
.work-task-conversation {
  display: flex;
  flex: 1;
  min-width: 0;
  min-height: 0;
}
.work-task-conversation {
  flex-direction: column;
  overflow: hidden;
}
.work-task-notice {
  width: min(920px, calc(100% - var(--chat-inset) * 2));
  flex-shrink: 0;
  align-self: center;
  margin: 10px 0 0;
  border-radius: 10px;
}
.work-composer__input {
  display: none;
}
.work-inputs {
  display: flex;
  gap: 8px;
  min-width: 0;
  padding: 2px;
  margin: 0 0 12px;
  overflow-x: auto;
  scrollbar-width: none;
}

.work-info-goal {
  max-height: 60vh;
  overflow: auto;
  margin: 0;
  font-size: var(--workspace-font-size-chat);
  line-height: var(--workspace-line-height-chat);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.work-info-members {
  margin-top: 18px;
  padding-top: 14px;
  border-top: 1px solid var(--gray-150);
  font-size: 13px;
  line-height: 1.8;
  color: var(--color-text-secondary);
}
.work-info-members strong {
  color: var(--color-text);
  font-weight: 500;
}
.work-info-members p {
  margin: 5px 0 0;
  overflow-wrap: anywhere;
}
@media (max-width: 640px) {
  .work-task-header {
    padding: 0 14px 4px;
    gap: 6px;
  }
  .work-task-header__actions :deep(.ant-btn) {
    padding: 0 6px;
  }
  .work-task-notice {
    width: calc(100% - 28px);
  }
}
</style>
