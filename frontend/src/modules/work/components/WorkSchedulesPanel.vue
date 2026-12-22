<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import {
  Alert as AAlert,
  Button as AButton,
  Empty as AEmpty,
  Input as AInput,
  Select as ASelect,
  Spin as ASpin,
  Textarea as ATextarea
} from 'ant-design-vue'
import { PlusOutlined, ReloadOutlined } from '@ant-design/icons-vue'
import ResourceDrawer from '../../../shared/components/ResourceDrawer.vue'
import { errorMessage, isDefiniteRejection, RequestScope } from '../../../shared/http.ts'
import { createRequestId } from '../../../shared/requestId.ts'
import { useConfirmation } from '../../../shared/composables/useConfirmation.ts'
import { canUseCapability } from '../../identity/public.ts'
import type { WorkOptions } from '../api/index.ts'
import {
  createSchedule,
  deleteSchedule,
  listScheduleRuns,
  listSchedules,
  runSchedule,
  updateSchedule
} from '../api/schedules.ts'
import type { ScheduleConfig, ScheduleDraft, ScheduleRun, WorkSchedule } from '../api/schedules.ts'

const props = defineProps<{
  open: boolean
  options: WorkOptions | null
  draft?: ScheduleDraft | null
}>()
const emit = defineEmits<{ close: []; navigate: [id: string] }>()
const confirmation = useConfirmation()
const scope = new RequestScope()
const rows = ref<WorkSchedule[]>([])
const runs = ref<ScheduleRun[]>([])
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const editor = ref<ScheduleConfig | null>(null)
const selected = ref<WorkSchedule | null>(null)
const history = ref<WorkSchedule | null>(null)
const page = ref(0)
const requestIds = new Map<string, string>()
let draftRequest: { fingerprint: string; id: string } | null = null
let scheduleDraftId: string | null = null

const weekdays = ['周一', '周二', '周三', '周四', '周五', '周六', '周日']
const recurrence = [
  { label: '每天', value: -1 },
  ...weekdays.map((day, value) => ({ label: '每' + day, value }))
]
const title = computed(() =>
  history.value
    ? '运行记录'
    : editor.value
      ? selected.value
        ? '编辑计划'
        : '新建计划'
      : '自动化任务'
)
const canCreate = computed(
  () => canUseCapability('work', 'create') && canUseCapability('work', 'use')
)
const canRun = computed(() => canCreate.value)
const modelOptions = computed(() => {
  const items = (props.options?.models ?? []).map((model) => ({
    value: model.id,
    label: model.name
  }))
  const id = editor.value?.model_id
  return id && !items.some((item) => item.value === id)
    ? [{ value: id, label: '当前模型不可用', disabled: true }, ...items]
    : items
})
const skills = computed(() =>
  (props.options?.skills ?? []).map((item) => ({ label: item.name, value: item.slug }))
)
const statusLabels: Record<string, string> = {
  pending: '排队中',
  running: '执行中',
  completed: '已完成',
  waiting_approval: '待确认操作',
  waiting_input: '待回复',
  failed: '失败',
  cancelled: '已停止',
  interrupted: '已暂停',
  cancel_requested: '正在停止'
}
const timeFormat = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  dateStyle: 'short',
  timeStyle: 'short'
})
const formatTime = (value: string) => timeFormat.format(new Date(value))
const scheduleLabel = (config: ScheduleConfig) =>
  (config.weekday === null ? '每天' : '每' + (weekdays[config.weekday] ?? '')) + ' ' + config.time
function report(reason: unknown): void {
  error.value = errorMessage(reason)
}
async function refresh(): Promise<void> {
  const ticket = scope.replace()
  const current = history.value
  error.value = ''
  loading.value = true
  try {
    if (current) {
      const value = await listScheduleRuns(current.id, page.value * 20, ticket.signal)
      if (ticket.isCurrent()) runs.value = value
    } else {
      const value = await listSchedules(ticket.signal)
      if (ticket.isCurrent()) rows.value = value
    }
  } catch (reason) {
    if (ticket.isCurrent()) report(reason)
  } finally {
    if (ticket.isCurrent()) loading.value = false
  }
}
function edit(schedule: WorkSchedule | null): void {
  selected.value = schedule
  error.value = ''
  draftRequest = null
  scheduleDraftId = null
  editor.value = schedule
    ? { ...schedule.configuration, skill_slugs: [...schedule.configuration.skill_slugs] }
    : {
        title: '',
        goal: '',
        model_id: props.options?.models[0]?.id ?? '',
        skill_slugs: [],
        time: '09:00',
        weekday: null
      }
}
function showHistory(schedule: WorkSchedule): void {
  history.value = schedule
  runs.value = []
  page.value = 0
  void refresh()
}
function changePage(offset: number): void {
  page.value += offset
  void refresh()
}
function back(): void {
  if (saving.value) return
  history.value = selected.value = editor.value = null
  runs.value = []
  void refresh()
}
async function mutate(operation: (signal: AbortSignal) => Promise<unknown>): Promise<boolean> {
  if (saving.value) return false
  const ticket = scope.current()
  saving.value = true
  error.value = ''
  try {
    await operation(ticket.signal)
    return ticket.isCurrent()
  } catch (reason) {
    if (ticket.isCurrent()) report(reason)
    return false
  } finally {
    if (ticket.isCurrent()) saving.value = false
  }
}
async function save(): Promise<void> {
  const config = editor.value
  if (!config) return
  const next = { ...config, title: config.title.trim(), goal: config.goal.trim() }
  if (
    !next.title ||
    !next.goal ||
    !next.model_id ||
    !/^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(next.time)
  ) {
    error.value = '请填写名称、指令、模型和有效的执行时间'
    return
  }
  const current = selected.value
  const key = JSON.stringify(next)
  if (draftRequest?.fingerprint !== key) draftRequest = { fingerprint: key, id: createRequestId() }
  const requestId = scheduleDraftId ?? draftRequest.id
  if (
    await mutate((signal) =>
      current
        ? updateSchedule(current, next, Boolean(current.nextRunAt), signal)
        : createSchedule(next, requestId, signal)
    )
  )
    back()
}
async function toggle(schedule: WorkSchedule): Promise<void> {
  if (
    await mutate((signal) =>
      updateSchedule(schedule, schedule.configuration, !schedule.nextRunAt, signal)
    )
  ) {
    await refresh()
  }
}
async function remove(schedule: WorkSchedule): Promise<void> {
  const ticket = scope.current()
  if (!(await confirmation.confirm('删除这个自动化计划？')) || !ticket.isCurrent()) return
  if (await mutate((signal) => deleteSchedule(schedule, signal))) await refresh()
}
async function runNow(schedule: WorkSchedule): Promise<void> {
  const requestId = requestIds.get(schedule.id) ?? createRequestId()
  requestIds.set(schedule.id, requestId)
  if (
    await mutate(async (signal) => {
      try {
        await runSchedule(schedule.id, requestId, signal)
        requestIds.delete(schedule.id)
      } catch (reason) {
        if (isDefiniteRejection(reason)) requestIds.delete(schedule.id)
        throw reason
      }
    })
  )
    showHistory(schedule)
}
watch(
  () => props.open,
  (open) => {
    if (open) {
      if (props.draft && canCreate.value) {
        edit(null)
        scheduleDraftId = props.draft.id
        editor.value = {
          ...props.draft.configuration,
          skill_slugs: [...props.draft.configuration.skill_slugs]
        }
      }
      void refresh()
      return
    }
    scope.replace()
    confirmation.cancel()
    editor.value = selected.value = history.value = null
    loading.value = saving.value = false
    error.value = ''
  }
)
onBeforeUnmount(() => scope.dispose())
</script>

<template>
  <ResourceDrawer :open="open" :title="title" width="680px" @close="emit('close')">
    <template #extra>
      <AButton v-if="editor || history" type="text" :disabled="saving" @click="back"
        >返回计划</AButton
      >
      <template v-else>
        <AButton type="text" aria-label="刷新计划" :disabled="loading || saving" @click="refresh">
          <ReloadOutlined />
        </AButton>
        <AButton v-if="canCreate" type="primary" :disabled="loading || saving" @click="edit(null)">
          <PlusOutlined />新建计划
        </AButton>
      </template>
    </template>
    <AAlert v-if="error" type="error" class="schedule-error" :message="error" show-icon />
    <form v-if="editor" class="schedule-form" @submit.prevent="save">
      <label for="schedule-title">计划名称</label>
      <AInput
        id="schedule-title"
        v-model:value="editor.title"
        :maxlength="100"
        placeholder="例如，每日业务简报"
      />
      <label for="schedule-goal">任务指令</label>
      <ATextarea id="schedule-goal" v-model:value="editor.goal" :maxlength="32000" :rows="5" />
      <label for="schedule-model">模型</label>
      <ASelect
        id="schedule-model"
        :value="editor.model_id"
        :options="modelOptions"
        show-search
        option-filter-prop="label"
        @change="
          (value: unknown) => {
            if (editor && typeof value === 'string') editor.model_id = value
          }
        "
      />
      <template v-if="canUseCapability('skills', 'use')">
        <label for="schedule-skills">技能</label>
        <ASelect
          id="schedule-skills"
          :value="editor.skill_slugs"
          mode="multiple"
          :options="skills"
          option-filter-prop="label"
          :disabled="!skills.length"
          placeholder="可选，最多 5 项"
          @change="
            (value: unknown) => {
              if (editor && Array.isArray(value))
                editor.skill_slugs = value
                  .filter((item): item is string => typeof item === 'string')
                  .slice(0, 5)
            }
          "
        />
      </template>
      <div class="schedule-time-fields">
        <div>
          <label for="schedule-day">执行频率</label>
          <ASelect
            id="schedule-day"
            :value="editor.weekday ?? -1"
            :options="recurrence"
            @change="
              (value: unknown) => {
                if (editor && typeof value === 'number') editor.weekday = value < 0 ? null : value
              }
            "
          />
        </div>
        <div>
          <label for="schedule-time">执行时间（北京时间）</label>
          <AInput id="schedule-time" v-model:value="editor.time" type="time" />
        </div>
      </div>
      <div class="schedule-actions">
        <AButton :disabled="saving" @click="back">取消</AButton>
        <AButton type="primary" html-type="submit" :loading="saving">保存</AButton>
      </div>
    </form>
    <ASpin v-else-if="loading" />
    <template v-else-if="history">
      <div class="schedule-card__heading">
        <h3>{{ history.configuration.title }}</h3>
        <AButton type="text" aria-label="刷新运行记录" @click="refresh"><ReloadOutlined /></AButton>
      </div>
      <AEmpty
        v-if="!runs.length"
        :image="AEmpty.PRESENTED_IMAGE_SIMPLE"
        description="暂无运行记录"
      />
      <ul v-else class="schedule-list">
        <li v-for="run in runs" :key="run.id" class="schedule-card">
          <div class="schedule-card__heading">
            <span
              >{{ formatTime(run.scheduledFor ?? run.createdAt) }} ·
              {{ run.scheduledFor ? '定时运行' : '手动运行' }}</span
            >
            <strong>{{ statusLabels[run.status] ?? run.status }}</strong>
          </div>
          <p v-if="run.error">{{ run.error }}</p>
          <AButton v-if="run.taskId" type="link" @click="emit('navigate', run.taskId)"
            >查看任务</AButton
          >
        </li>
      </ul>
      <div v-if="page || runs.length === 20" class="schedule-actions">
        <AButton :disabled="page === 0" @click="changePage(-1)">上一页</AButton>
        <AButton :disabled="runs.length < 20" @click="changePage(1)">下一页</AButton>
      </div>
    </template>
    <AEmpty
      v-else-if="!rows.length && !error"
      :image="AEmpty.PRESENTED_IMAGE_SIMPLE"
      description="暂无自动化计划"
    />
    <ul v-else class="schedule-list">
      <li v-for="schedule in rows" :key="schedule.id" class="schedule-card">
        <div class="schedule-card__heading">
          <h3>{{ schedule.configuration.title }}</h3>
          <strong>{{
            schedule.waitingForCapacity ? '等待执行空位' : schedule.nextRunAt ? '已启用' : '已暂停'
          }}</strong>
        </div>
        <p class="schedule-description">{{ schedule.configuration.goal }}</p>
        <p class="schedule-meta">
          {{ scheduleLabel(schedule.configuration) }} · 北京时间
          <template v-if="schedule.nextRunAt">
            · 下次 {{ formatTime(schedule.nextRunAt) }}</template
          >
        </p>
        <div class="schedule-actions">
          <AButton size="small" :disabled="saving" @click="showHistory(schedule)">运行记录</AButton>
          <AButton v-if="canRun" size="small" :disabled="saving" @click="runNow(schedule)"
            >立即运行</AButton
          >
          <template v-if="canUseCapability('work', 'update')">
            <AButton size="small" :disabled="saving" @click="edit(schedule)">编辑</AButton>
            <AButton size="small" :disabled="saving" @click="toggle(schedule)">{{
              schedule.nextRunAt ? '暂停' : '启用'
            }}</AButton>
          </template>
          <AButton
            v-if="canUseCapability('work', 'delete')"
            size="small"
            danger
            :disabled="saving"
            @click="remove(schedule)"
            >删除</AButton
          >
        </div>
      </li>
    </ul>
  </ResourceDrawer>
</template>

<style scoped>
.schedule-error {
  margin-bottom: 16px;
}
.schedule-list {
  display: grid;
  gap: 12px;
  padding: 0;
  margin: 0 0 16px;
  list-style: none;
}
.schedule-card {
  padding: 14px;
  border: 1px solid var(--ant-color-border, #d9d9d9);
  border-radius: 8px;
}
.schedule-card__heading {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
}
.schedule-card__heading h3 {
  margin: 0;
  font-size: 16px;
  overflow-wrap: anywhere;
}
.schedule-card__heading strong {
  flex-shrink: 0;
  font-size: 12px;
}
.schedule-description {
  margin: 8px 0;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
.schedule-meta {
  font-size: 12px;
  opacity: 0.8;
}
.schedule-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.schedule-form {
  display: grid;
  gap: 8px;
}
.schedule-form > label:not(:first-child),
.schedule-time-fields {
  margin-top: 8px;
}
.schedule-time-fields {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  gap: 12px;
}
.schedule-time-fields > div {
  display: grid;
  gap: 8px;
}
.schedule-form .schedule-actions {
  margin-top: 12px;
}
</style>
