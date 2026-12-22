<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import {
  CheckCircleOutlined,
  ClockCircleOutlined,
  LoadingOutlined,
  RightOutlined,
  ExclamationCircleOutlined,
  HistoryOutlined
} from '@ant-design/icons-vue'
import type { WorkExecutionState, WorkPlanItem, WorkStep } from '../api/index.ts'
import { workExecutionLabel } from '../presentation.ts'

const props = defineProps<{
  plan: WorkPlanItem[]
  steps: WorkStep[]
  state: WorkExecutionState
  busy: boolean
}>()
const expanded = ref(false)
const recordsId = useId()
const hasRecords = computed(() => props.steps.length > 0 || props.plan.length > 0)
const completed = computed(() => props.plan.filter((item) => item.status === 'completed').length)
const currentStep = computed(() =>
  [...props.steps].reverse().find((step) => step.status === 'running' || step.status === 'pending')
)
const labels: Record<string, string> = {
  pending: '等待执行',
  running: '正在执行',
  succeeded: '已完成',
  completed: '已完成',
  failed: '未完成',
  unknown: '结果待核实',
  cancelled: '已停止'
}
const names: Record<string, string> = {
  agent: '分析与规划',
  final: '组织答复',
  load_tools: '准备工具',
  draft_work_schedule: '生成自动化计划',
  read_history: '核对历史记录',
  get_current_time: '查询当前时间',
  list_inputs: '查看任务资料',
  inspect_file: '识别文件结构',
  read_document: '读取文档',
  read_sheet: '读取表格',
  load_skill: '准备所需技能',
  run_python: '处理文件与数据',
  execute: '运行处理步骤',
  write_file: '整理文件内容',
  read_file: '读取工作文件',
  list_files: '查看工作文件',
  publish_outputs: '检查交付成果',
  request_input: '等待补充资料',
  ask_user: '征询意见',
  tool_approval: '操作确认',
  write_todos: '更新任务计划',
  model: '分析任务',
  summary: '整理任务上下文',
  web_search: '搜索公开网页'
}
function name(step: WorkStep): string {
  if (
    step.kind === 'tool' &&
    step.summary &&
    !['failed', 'unknown', 'cancelled'].includes(step.status)
  ) {
    return step.summary
  }
  return names[step.name] ?? (step.kind === 'model' ? '分析与规划' : '处理任务步骤')
}
const waiting = computed(() =>
  ['waiting_input', 'waiting_approval', 'waiting_sandbox'].includes(props.state)
)
const progress = computed(() => {
  if (waiting.value) return workExecutionLabel[props.state]
  if (currentStep.value) {
    const action = name(currentStep.value)
    return /^(正在|等待|即将)/.test(action) ? action : '正在' + action
  }
  if (props.busy) return props.state === 'queued' ? '正在排队' : '正在处理任务'
  return ['completed', 'idle'].includes(props.state) ? '执行记录' : workExecutionLabel[props.state]
})
function duration(step: WorkStep) {
  if (['pending', 'running'].includes(step.status)) return ''
  const ms = Date.parse(step.updatedAt) - Date.parse(step.createdAt)
  if (!(ms > 0)) return ''
  const wait = step.kind === 'question' || step.kind === 'approval'
  const elapsed = ms < 100 ? '少于 0.1 秒' : (ms / 1000).toFixed(1) + ' 秒'
  return wait ? '等待 ' + elapsed : elapsed
}
function note(step: WorkStep, result: string) {
  if (!step.summary || step.summary === name(step) || result.includes(step.summary)) return ''
  if (
    step.kind === 'model' &&
    ['分析与规划', '整理历史', '组织答复', '模型调用完成', '模型调用未完成'].includes(step.summary)
  )
    return ''
  if (step.kind === 'question' || step.kind === 'approval') return ''
  return step.summary
}
function record(value: unknown): Record<string, unknown> | null {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}
function detail(step: WorkStep): string {
  if (step.kind === 'question') {
    const question = record(step.details.question)
    return [question?.question, question?.reason].filter(Boolean).join('\n')
  }
  const review = record(step.result?.decisions)
  if (review && step.kind === 'approval') {
    const choices = Object.values(review)
    const approved = choices.filter((choice) => choice === 'approve').length
    if (step.result?.scope === 'sandbox_turn')
      return approved ? '已授权本轮沙盒操作' : '已拒绝本轮沙盒操作'
    return `允许 ${approved} 项，拒绝 ${choices.length - approved} 项`
  }
  const data = record(step.result?.data),
    error = record(step.result?.error),
    snapshot = record(step.result?.snapshot)
  const currentTime =
    step.name === 'get_current_time' && typeof data?.current_datetime === 'string'
      ? data.current_datetime
      : ''
  const query =
    step.name === 'web_search' && typeof data?.query === 'string' ? `查询：${data.query}` : ''
  const results =
    step.name === 'web_search' && Array.isArray(data?.results)
      ? `返回 ${data.results.length} 个搜索结果`
      : ''
  const snapshotError =
    snapshot?.status === 'failed' && typeof error?.message === 'string'
      ? `工作现场保存失败：${error.message}`
      : error?.message
  const exit =
    snapshot?.status === 'failed' && typeof data?.exit_code === 'number'
      ? `命令退出码：${data.exit_code}`
      : ''
  return [currentTime, query, results, exit, snapshotError, data?.stdout, data?.stderr]
    .filter((value): value is string => typeof value === 'string' && !!value)
    .join('\n')
    .slice(0, 12000)
}
function code(step: WorkStep): string {
  const arguments_ = record(step.details.arguments)
  const value =
    step.name === 'run_python'
      ? arguments_?.code
      : step.name === 'execute'
        ? arguments_?.command
        : null
  return typeof value === 'string' ? value.slice(0, 40000) : ''
}
const rows = computed(() =>
  props.steps.map((step) => {
    const output = detail(step)
    return {
      step,
      title: name(step),
      note: note(step, output),
      output,
      snippet: code(step),
      elapsed: duration(step)
    }
  })
)
</script>
<template>
  <section v-if="busy || hasRecords" class="work-progress" aria-label="任务进度">
    <button
      class="work-progress__toggle"
      type="button"
      :disabled="!hasRecords"
      :aria-expanded="hasRecords ? expanded : undefined"
      :aria-controls="hasRecords ? recordsId : undefined"
      @click="expanded = !expanded"
    >
      <HistoryOutlined v-if="expanded" />
      <ClockCircleOutlined v-else-if="waiting" class="is-waiting" />
      <LoadingOutlined v-else-if="busy" class="is-running" spin />
      <ExclamationCircleOutlined v-else-if="state === 'failed'" class="is-error" />
      <CheckCircleOutlined v-else-if="state === 'completed'" class="is-done" />
      <HistoryOutlined v-else />
      <span class="work-progress__heading">{{ expanded ? '执行记录' : progress }}</span>
      <span v-if="steps.length" class="work-progress__count">{{ steps.length }} 步</span>
      <span v-if="plan.length" class="work-progress__count"
        >计划 {{ completed }}/{{ plan.length }}</span
      >
      <RightOutlined v-if="hasRecords" class="work-progress__arrow" aria-hidden="true" />
    </button>
    <div v-if="hasRecords" :id="recordsId" :hidden="!expanded">
      <template v-if="expanded">
        <ol v-if="plan.length" class="work-progress__plan" aria-label="任务计划">
          <li v-for="(item, index) in plan" :key="index">
            <CheckCircleOutlined v-if="item.status === 'completed'" class="is-done" />
            <LoadingOutlined
              v-else-if="item.status === 'in_progress' && busy && !waiting"
              class="is-running"
              spin
            />
            <ClockCircleOutlined v-else />
            <span>{{ item.content }}</span>
          </li>
        </ol>
        <ol v-if="steps.length" class="work-progress__steps" aria-label="执行步骤">
          <li
            v-for="{ step, title, note: description, output, snippet, elapsed } in rows"
            :key="step.id"
          >
            <span class="work-progress__marker" aria-hidden="true">
              <CheckCircleOutlined
                v-if="['completed', 'succeeded'].includes(step.status)"
                class="is-done"
              />
              <ExclamationCircleOutlined
                v-else-if="['failed', 'unknown'].includes(step.status)"
                class="is-error"
              />
              <LoadingOutlined
                v-else-if="step.status === 'running' && busy"
                class="is-running"
                spin
              />
              <ClockCircleOutlined v-else />
            </span>
            <div>
              <div class="work-progress__row">
                <strong>{{ title }}</strong>
                <code v-if="step.kind === 'tool'">{{ step.name }}</code>
                <span
                  class="work-progress__state"
                  :class="{ 'is-error': ['failed', 'unknown'].includes(step.status) }"
                >
                  {{
                    step.status === 'pending' && ['question', 'approval'].includes(step.kind)
                      ? step.kind === 'question'
                        ? '待回复'
                        : '待确认'
                      : (labels[step.status] ?? '已记录')
                  }}
                </span>
                <span v-if="elapsed" class="work-progress__elapsed">{{ elapsed }}</span>
              </div>
              <p v-if="description">{{ description }}</p>
              <pre v-if="output">{{ output }}</pre>
              <details v-if="snippet" class="work-progress__code">
                <summary>查看处理代码</summary>
                <pre>{{ snippet }}</pre>
              </details>
            </div>
          </li>
        </ol>
      </template>
    </div>
  </section>
</template>

<style scoped>
.work-progress {
  width: 100%;
  margin-bottom: 10px;
  color: var(--color-text-secondary);
  font-size: 13px;
  line-height: 1.65;
  overflow-wrap: anywhere;
}
.work-progress__toggle {
  display: inline-flex;
  max-width: 100%;
  align-items: center;
  gap: 8px;
  padding: 5px 7px;
  margin-left: -7px;
  border: 0;
  border-radius: 8px;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
}
.work-progress__toggle:disabled {
  cursor: default;
}
.work-progress__toggle:enabled:hover {
  background: var(--gray-50);
}
.work-progress__heading {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--color-text);
  font-size: 14px;
}
.work-progress__count,
.work-progress__elapsed,
.work-progress__state {
  display: inline-flex;
  align-items: center;
  flex-shrink: 0;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  color: var(--color-text-tertiary);
}
.work-progress__count::before,
.work-progress__elapsed::before {
  content: '';
  margin-right: 8px;
  width: 3px;
  height: 3px;
  border-radius: 50%;
  background: var(--gray-400);
}
.work-progress__arrow {
  font-size: 10px;
  transition: transform 0.15s ease;
}
.work-progress__toggle[aria-expanded='true'] .work-progress__arrow {
  transform: rotate(90deg);
}
.work-progress .is-error {
  color: var(--color-error-700);
}
.work-progress .is-running {
  color: var(--main-color);
}
.work-progress .is-done {
  color: var(--color-success-700);
}
.work-progress .is-waiting {
  color: var(--color-warning-900);
}
.work-progress ol {
  margin: 0;
  padding: 7px 0 0;
  list-style: none;
}
.work-progress__plan li {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding-bottom: 6px;
}
.work-progress__steps {
  max-height: min(36dvh, 340px);
  overflow: auto;
  scrollbar-width: thin;
}
.work-progress__steps li {
  display: grid;
  grid-template-columns: 16px minmax(0, 1fr);
  gap: 10px;
}
.work-progress__steps li > div {
  padding: 0 6px 14px 0;
}
.work-progress__marker {
  position: relative;
  text-align: center;
}
.work-progress__steps li:not(:last-child) .work-progress__marker::after {
  content: '';
  position: absolute;
  left: 50%;
  top: 22px;
  bottom: 0;
  border-left: 1px solid var(--gray-200);
}
.work-progress__row {
  display: flex;
  align-items: center;
  gap: 3px 9px;
  flex-wrap: wrap;
}
.work-progress__row strong {
  color: var(--color-text);
  font-weight: 500;
}
.work-progress__row code {
  color: var(--color-text-tertiary);
  padding: 1px 5px;
  border-radius: 4px;
  background: var(--gray-50);
  font: 11px/1.6 var(--workspace-font-mono);
}
.work-progress__steps p {
  margin: 4px 0 0;
  white-space: pre-wrap;
}
.work-progress__steps pre {
  margin: 6px 0 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--gray-50);
  font: 12px/1.7 var(--workspace-font-mono);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.work-progress__code summary {
  width: fit-content;
  margin-top: 5px;
  cursor: pointer;
  color: var(--main-700);
  font-size: 12px;
}
</style>
