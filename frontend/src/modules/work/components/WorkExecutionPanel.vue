<script setup lang="ts">
import { computed, nextTick, ref, useId, watch } from 'vue'
import {
  BulbOutlined,
  CheckCircleFilled,
  ClockCircleOutlined,
  CodeOutlined,
  CommentOutlined,
  ExclamationCircleFilled,
  FileTextOutlined,
  FilterOutlined,
  GlobalOutlined,
  HistoryOutlined,
  LoadingOutlined,
  OrderedListOutlined,
  RightOutlined,
  SafetyCertificateOutlined,
  ThunderboltOutlined,
  ToolOutlined
} from '@ant-design/icons-vue'
import type { WorkExecutionState, WorkPlanItem, WorkStep } from '../api/index.ts'
import { workExecutionLabel } from '../presentation.ts'
import { recoveredSummary, type ExecutionTurn } from '../executionHistory.ts'
import { useExecutionHistory } from '../useExecutionHistory.ts'

const props = defineProps<{
  plan: WorkPlanItem[]
  taskId: string
  turn: ExecutionTurn
  state: WorkExecutionState
  busy: boolean
}>()
const expanded = ref(false)
const onlyIssues = ref(false)
const list = ref<HTMLOListElement | null>(null)
const { steps, missing, failed, loading, loadEarlier } = useExecutionHistory(props, expanded)
const recovered = computed(
  () =>
    new Set(steps.value.filter((_, i) => recoveredSummary(steps.value, i)).map((step) => step.id))
)
const issueCount = computed(() => steps.value.filter(isIssue).length)
const elapsed = computed(() => {
  const first = steps.value[0],
    last = steps.value.at(-1)
  if (!first || !last || missing.value || props.busy || waiting.value) return ''
  const seconds = (Date.parse(last.updatedAt) - Date.parse(first.createdAt)) / 1000
  return seconds >= 1 ? Math.round(seconds) + 's' : ''
})
const recordsId = useId()
const hasRecords = computed(() => props.turn.stepCount > 0 || props.plan.length > 0)
const completed = computed(() => props.plan.filter((item) => item.status === 'completed').length)
const currentStep = computed(() =>
  [...steps.value].reverse().find((step) => step.status === 'running' || step.status === 'pending')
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
  execute: '运行沙盒命令',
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
function isIssue(step: WorkStep) {
  return (step.status === 'failed' || step.status === 'unknown') && !recovered.value.has(step.id)
}
function icon(step: WorkStep) {
  if (step.kind === 'question') return CommentOutlined
  if (step.kind === 'approval') return SafetyCertificateOutlined
  if (step.name === 'summary' || step.name === 'read_history') return HistoryOutlined
  if (step.kind === 'model') return BulbOutlined
  if (step.name === 'web_search') return GlobalOutlined
  if (step.name === 'get_current_time') return ClockCircleOutlined
  if (step.name === 'execute' || step.name === 'run_python') return CodeOutlined
  if (step.name === 'load_skill') return ThunderboltOutlined
  if (step.name === 'write_todos' || step.name === 'draft_work_schedule') return OrderedListOutlined
  if (step.name === 'load_tools') return ToolOutlined
  return FileTextOutlined
}
function stepTitle(step: WorkStep, index: number) {
  if (step.kind === 'model' && step.name === 'agent') {
    const previous = steps.value[index - 1]
    if (previous && isIssue(previous)) return '分析异常原因'
    if (previous?.kind === 'question') return '结合你的回复继续分析'
    if (previous?.name === 'web_search') return '整理搜索结果'
    if (previous?.name === 'read_document' || previous?.name === 'read_sheet') return '分析资料内容'
    if (previous?.name === 'run_python' || previous?.name === 'execute') return '核对执行结果'
    if (previous && index === steps.value.length - 1 && props.state === 'completed')
      return '组织答复'
  }
  if (step.kind === 'tool' && step.summary && !isIssue(step) && step.status !== 'cancelled')
    return step.summary
  return names[step.name] ?? (step.kind === 'model' ? '分析与规划' : '处理任务步骤')
}
const waiting = computed(() =>
  ['waiting_input', 'waiting_approval', 'waiting_sandbox'].includes(props.state)
)
const progress = computed(() => {
  if (waiting.value) return workExecutionLabel[props.state]
  if (currentStep.value) {
    const action = stepTitle(currentStep.value, steps.value.indexOf(currentStep.value))
    return /^(正在|等待|即将)/.test(action) ? action : '正在' + action
  }
  if (props.busy) return props.state === 'queued' ? '正在排队' : '正在处理任务'
  return ['completed', 'idle'].includes(props.state) ? '执行记录' : workExecutionLabel[props.state]
})
function status(step: WorkStep) {
  if (recovered.value.has(step.id)) return '已自动恢复'
  if (step.status === 'pending' && step.kind === 'question') return '待回复'
  if (step.status === 'pending' && step.kind === 'approval') return '待确认'
  return labels[step.status] ?? '已记录'
}
function duration(step: WorkStep) {
  if (['pending', 'running'].includes(step.status)) return ''
  const ms = Date.parse(step.updatedAt) - Date.parse(step.createdAt)
  if (!(ms > 0)) return ''
  const wait = step.kind === 'question' || step.kind === 'approval'
  const elapsed = ms < 100 ? '少于 0.1 秒' : (ms / 1000).toFixed(1) + ' 秒'
  return wait ? '等待 ' + elapsed : elapsed
}
function note(step: WorkStep, title: string, result: string) {
  if (recovered.value.has(step.id)) return '首次摘要未完整生成，系统已自动重试成功。'
  if (!step.summary || step.summary === title || result.includes(step.summary)) return ''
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
function describe(step: WorkStep): string {
  const data = record(step.result?.data)
  const args = record(step.details.arguments)
  if (step.kind === 'question') {
    const question = record(step.details.question)
    const answer = record(step.result?.answer)
    const selected = Array.isArray(answer?.choices)
      ? answer.choices.filter((item) => typeof item === 'string').join('、')
      : ''
    const reply = answer?.confirm_plan
      ? '已确认计划'
      : [selected, answer?.text].filter(Boolean).join(' · ')
    return [question?.question, question?.reason, reply && '你的回复 · ' + reply]
      .filter(Boolean)
      .join('\n')
  }
  const review = record(step.result?.decisions)
  if (review && step.kind === 'approval') {
    const choices = Object.values(review)
    const approved = choices.filter((choice) => choice === 'approve').length
    if (step.result?.scope === 'sandbox_turn')
      return approved ? '已授权本轮沙盒操作' : '已拒绝本轮沙盒操作'
    return '允许 ' + approved + ' 项，拒绝 ' + (choices.length - approved) + ' 项'
  }
  if (step.name === 'get_current_time' && typeof data?.current_datetime === 'string')
    return data.current_datetime
  if (step.name === 'web_search') {
    const query = data?.query ?? args?.query
    const count = Array.isArray(data?.results) ? data.results.length + ' 条结果' : ''
    return [typeof query === 'string' ? query : '', count].filter(Boolean).join(' · ')
  }
  if (step.name === 'list_inputs' && Array.isArray(data?.inputs))
    return data.inputs.length + ' 份资料'
  if (step.name === 'publish_outputs' && Array.isArray(data?.artifacts))
    return '已保存 ' + data.artifacts.length + ' 份成果'
  if (step.name === 'read_sheet' && typeof data?.sheet === 'string') return data.sheet
  return ''
}
function detail(step: WorkStep): string {
  const data = record(step.result?.data),
    error = record(step.result?.error),
    snapshot = record(step.result?.snapshot)
  const snapshotError =
    snapshot?.status === 'failed' && typeof error?.message === 'string'
      ? `工作现场保存失败：${error.message}`
      : error?.message
  const exit =
    isIssue(step) && typeof data?.exit_code === 'number' ? `命令退出码：${data.exit_code}` : ''
  return [exit, snapshotError, data?.stdout, data?.stderr]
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
  steps.value
    .map((step, index) => {
      const output = detail(step)
      const title = stepTitle(step, index)
      const context = describe(step)
      const description = [context, note(step, title, output)].filter(Boolean).join('\n')
      return {
        step,
        title,
        description,
        output,
        snippet: code(step),
        elapsed: duration(step),
        issue: isIssue(step),
        done: step.status === 'completed' || step.status === 'succeeded'
      }
    })
    .filter((row) => !onlyIssues.value || row.issue)
)

watch(issueCount, (count) => {
  if (!count) onlyIssues.value = false
})
watch(
  [expanded, onlyIssues, () => steps.value.length, () => currentStep.value?.id],
  async ([open, filtered], [wasOpen, wasFiltered]) => {
    if (!open) {
      onlyIssues.value = false
      return
    }
    const el = list.value
    const follow = !el || el.scrollHeight - el.scrollTop - el.clientHeight < 32
    await nextTick()
    if (!list.value) return
    if (filtered || wasFiltered) list.value.scrollTop = 0
    else if ((props.busy || waiting.value) && (!wasOpen || follow))
      list.value.scrollTop = list.value.scrollHeight
  }
)
</script>

<template>
  <section
    v-if="busy || hasRecords"
    class="work-progress"
    :class="{ 'is-open': expanded }"
    aria-label="任务进度"
  >
    <div class="work-progress__bar">
      <button
        class="work-progress__toggle"
        type="button"
        :disabled="!hasRecords"
        :aria-expanded="hasRecords ? expanded : undefined"
        :aria-controls="hasRecords ? recordsId : undefined"
        @click="expanded = !expanded"
      >
        <span class="work-progress__icon" aria-hidden="true">
          <ClockCircleOutlined v-if="waiting" class="is-waiting" />
          <LoadingOutlined v-else-if="busy" spin />
          <ExclamationCircleFilled v-else-if="state === 'failed'" class="is-error" />
          <HistoryOutlined v-else />
        </span>
        <span class="work-progress__heading">{{ expanded ? '执行记录' : progress }}</span>
        <span v-if="turn.stepCount" class="work-progress__count">{{ turn.stepCount }} 步</span>
        <span v-if="turn.toolCount && !busy" class="work-progress__tools"
          >{{ turn.toolCount }} 次工具调用</span
        >
        <span v-if="plan.length && !expanded" class="work-progress__count work-progress__plan-count"
          >计划 {{ completed }}/{{ plan.length }}</span
        >
        <span v-if="issueCount" class="work-progress__issues">{{ issueCount }} 项异常</span>
        <span v-else-if="recovered.size" class="work-progress__recovered">已自动恢复</span>
        <span
          v-if="elapsed && !expanded"
          class="work-progress__total"
          title="从首步到末步，含等待确认时间"
          >{{ elapsed }}</span
        >
        <RightOutlined v-if="hasRecords" class="work-progress__arrow" aria-hidden="true" />
      </button>
      <button
        v-if="expanded && issueCount && issueCount < steps.length"
        type="button"
        class="work-progress__filter"
        :aria-pressed="onlyIssues"
        @click="onlyIssues = !onlyIssues"
      >
        <FilterOutlined aria-hidden="true" />{{ onlyIssues ? '查看全部步骤' : '只看异常' }}
      </button>
    </div>
    <div v-if="hasRecords" :id="recordsId" :hidden="!expanded">
      <template v-if="expanded">
        <details v-if="plan.length" class="work-progress__plan" :open="busy">
          <summary>
            <OrderedListOutlined aria-hidden="true" />任务计划
            <span class="work-progress__track" aria-hidden="true">
              <span :style="{ width: (completed / plan.length) * 100 + '%' }" />
            </span>
            {{ completed }} / {{ plan.length }}
            <RightOutlined class="work-progress__arrow" aria-hidden="true" />
          </summary>
          <ol>
            <li v-for="(item, index) in plan" :key="index">
              <CheckCircleFilled v-if="item.status === 'completed'" class="is-done" />
              <LoadingOutlined
                v-else-if="item.status === 'in_progress' && busy && !waiting"
                class="is-active"
                spin
              />
              <ClockCircleOutlined v-else />
              <span>{{ item.content }}</span>
            </li>
          </ol>
        </details>
        <button
          v-if="missing"
          type="button"
          class="work-progress__earlier"
          :disabled="loading"
          @click="loadEarlier"
        >
          {{ loading ? '正在加载执行记录…' : failed ? '加载失败，点击重试' : '加载更早的步骤' }}
        </button>
        <ol v-if="steps.length" ref="list" class="work-progress__steps" aria-label="执行步骤">
          <li
            v-for="row in rows"
            :key="row.step.id"
            :class="{ 'is-problem': row.issue, 'is-current': row.step.id === currentStep?.id }"
          >
            <span class="work-progress__marker" aria-hidden="true">
              <component :is="icon(row.step)" />
            </span>
            <div class="work-progress__body">
              <div class="work-progress__row">
                <strong>{{ row.title }}</strong>
                <span class="work-progress__state">
                  <CheckCircleFilled v-if="row.done" class="is-done" aria-label="已完成" />
                  <template v-else>
                    <LoadingOutlined v-if="row.step.status === 'running' && busy" spin />
                    <ExclamationCircleFilled v-else-if="row.issue" />
                    {{ status(row.step) }}
                  </template>
                </span>
                <span v-if="row.elapsed" class="work-progress__elapsed">{{ row.elapsed }}</span>
              </div>
              <p v-if="row.description">{{ row.description }}</p>
              <pre v-if="row.output">{{ row.output }}</pre>
              <details v-if="row.snippet" class="work-progress__code">
                <summary>
                  <RightOutlined aria-hidden="true" /><span>查看处理代码</span
                  ><code>{{ row.step.name }}</code>
                </summary>
                <pre>{{ row.snippet }}</pre>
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
  width: fit-content;
  max-width: 100%;
  margin: 0 0 12px;
  border: 1px solid var(--gray-150);
  border-radius: 18px;
  background: var(--gray-25);
  color: var(--color-text-secondary);
  font-size: 13px;
  line-height: 1.6;
  overflow-wrap: anywhere;
  font-variant-numeric: tabular-nums;
}
.work-progress__total,
.work-progress__recovered {
  font-size: 12px;
  color: var(--color-text-tertiary);
}
.work-progress__recovered {
  color: var(--main-700);
}
.work-progress .work-progress__earlier {
  width: 100%;
  justify-content: center;
  padding: 8px;
  color: var(--main-700);
}
.work-progress.is-open {
  width: min(100%, 720px);
  border-color: var(--gray-200);
  border-radius: 14px;
  overflow: hidden;
  background: var(--bg-container);
}
.work-progress button,
.work-progress summary {
  display: flex;
  align-items: center;
  gap: 8px;
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  text-align: left;
  list-style: none;
  cursor: pointer;
}
.work-progress summary::-webkit-details-marker {
  display: none;
}
.work-progress__bar {
  display: flex;
  align-items: center;
  border-radius: inherit;
}
.is-open .work-progress__bar {
  background: var(--gray-25);
  border-radius: 0;
  border-bottom: 1px solid var(--gray-150);
}
.work-progress .work-progress__toggle {
  flex: 1;
  min-width: 0;
  width: 100%;
  padding: 5px 11px 5px 7px;
  border-radius: inherit;
  white-space: nowrap;
}
.work-progress__toggle:enabled:hover {
  background: var(--gray-50);
}
.work-progress__toggle:disabled {
  cursor: default;
}
.is-open .work-progress__toggle {
  padding: 10px 15px;
  border-radius: 0;
}
.work-progress__icon,
.work-progress__marker {
  display: grid;
  place-items: center;
  flex: none;
  color: var(--main-700);
  font-size: 15px;
}
.work-progress__icon {
  width: 22px;
  height: 22px;
}
.work-progress__heading {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  font-size: 14px;
  font-weight: 500;
  color: var(--color-text);
}
.work-progress__count,
.work-progress__tools,
.work-progress__elapsed,
.work-progress__state,
.work-progress__issues {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: var(--color-text-tertiary);
}
.work-progress__count::before,
.work-progress__tools::before {
  content: '';
  width: 3px;
  height: 3px;
  margin-right: 3px;
  border-radius: 50%;
  background: var(--gray-400);
}
.work-progress__issues {
  color: var(--color-warning-900);
  background: var(--color-warning-50);
  border-radius: 6px;
  padding: 1px 6px;
}
.work-progress__arrow {
  margin-left: auto;
  color: var(--gray-600);
  font-size: 10px;
}
.is-open .work-progress__toggle .work-progress__arrow,
.work-progress__plan[open] .work-progress__arrow,
.work-progress__code[open] > summary > .anticon {
  transform: rotate(90deg);
}
.work-progress .is-error {
  color: var(--color-error-700);
}
.work-progress .is-done {
  color: var(--color-success-700);
  font-size: 13px;
}
.work-progress .is-waiting {
  color: var(--color-warning-900);
}
.work-progress .is-active {
  color: var(--main-700);
}
.work-progress ol {
  list-style: none;
  margin: 0;
}
.work-progress__plan {
  padding: 9px 17px;
  border-bottom: 1px solid var(--gray-150);
}
.work-progress__plan ol {
  display: grid;
  gap: 6px;
  max-height: min(23dvh, 165px);
  overflow: auto;
  margin-top: 9px;
  padding: 0;
}
.work-progress__plan li {
  display: flex;
  align-items: baseline;
  gap: 9px;
}
.work-progress__plan .work-progress__arrow {
  margin-left: 4px;
}
.work-progress__track {
  flex: 0 1 90px;
  height: 4px;
  margin-left: auto;
  border-radius: 4px;
  background: var(--gray-150);
  overflow: hidden;
}
.work-progress__track > span {
  display: block;
  height: 100%;
  background: var(--main-600);
}
.work-progress .work-progress__filter {
  width: fit-content;
  margin-right: 10px;
  flex-shrink: 0;
  padding: 5px 8px;
  font-size: 12px;
  border-radius: 6px;
}
.work-progress__bar:has(.work-progress__filter) .work-progress__arrow {
  margin-left: 2px;
}
.work-progress__filter:hover,
.work-progress__filter[aria-pressed='true'] {
  color: var(--main-700);
  background: var(--main-50);
}
.work-progress__steps {
  max-height: min(42dvh, 390px);
  overflow: auto;
  scrollbar-width: thin;
  overscroll-behavior: contain;
  padding: 13px 18px 13px 15px;
}
.work-progress__steps li {
  display: grid;
  grid-template-columns: 28px minmax(0, 1fr);
  gap: 11px;
  position: relative;
}
.work-progress__steps li:not(:last-child) {
  padding-bottom: 14px;
}
.work-progress__steps li:not(:last-child)::before {
  content: '';
  position: absolute;
  top: 32px;
  bottom: 4px;
  left: 14px;
  border-left: 1px solid var(--gray-200);
}
.work-progress__marker {
  width: 28px;
  height: 28px;
  border-radius: 9px;
  color: var(--gray-700);
  background: var(--gray-50);
}
.is-current .work-progress__marker {
  background: var(--main-50);
  color: var(--main-700);
}
.is-current .work-progress__state {
  color: var(--main-700);
}
.is-problem .work-progress__marker {
  background: var(--color-error-50);
  color: var(--color-error-700);
}
.is-problem .work-progress__state {
  color: var(--color-error-700);
}
.work-progress__row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 3px 8px;
  min-height: 28px;
}
.work-progress__row strong {
  font-weight: 500;
  font-size: 14px;
  color: var(--color-text);
}
.work-progress__state {
  margin-left: auto;
}
.work-progress__steps p {
  margin: 2px 0 0;
  white-space: pre-wrap;
}
.work-progress__steps pre {
  margin: 6px 0 0;
  max-height: 155px;
  overflow: auto;
  padding: 9px 12px;
  border-radius: 9px;
  background: var(--gray-50);
  color: var(--gray-800);
  font: 12px/1.7 var(--workspace-font-mono);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.is-problem .work-progress__body > pre {
  background: var(--color-error-50);
  color: var(--color-error-700);
}
.work-progress__code summary {
  width: fit-content;
  margin-top: 4px;
  font-size: 12px;
}
.work-progress__code summary:hover {
  color: var(--main-700);
}
.work-progress__code summary > .anticon {
  font-size: 10px;
}
.work-progress__code code {
  font: 11px var(--workspace-font-mono);
  color: var(--color-text-tertiary);
}
@media (max-width: 1120px) {
  :global(body:has(.work-progress.is-open) .assistant-float__launcher[aria-expanded='false']) {
    visibility: hidden;
  }
}
@media (max-width: 640px) {
  .work-progress .work-progress__filter {
    padding-inline: 3px;
    gap: 4px;
  }
  .is-open .work-progress__toggle {
    padding-inline: 8px;
  }
  .work-progress__tools,
  .work-progress__total {
    display: none;
  }
  .work-progress__steps {
    padding: 12px 10px;
  }
  .work-progress .work-progress__toggle {
    gap: 6px;
  }
  .work-progress__steps li {
    gap: 8px;
  }
}
@media (max-width: 400px) {
  .work-progress__filter .anticon,
  .work-progress__bar:has(.work-progress__issues) .work-progress__plan-count {
    display: none;
  }
}
@media (max-width: 380px) {
  .work-progress__bar:has(.work-progress__filter) .work-progress__issues,
  .work-progress__bar:has(.work-progress__filter) .work-progress__icon {
    display: none;
  }
}
@media (prefers-reduced-motion: no-preference) {
  .work-progress__arrow,
  .work-progress__code summary > .anticon {
    transition: transform 0.18s ease;
  }
}
</style>
