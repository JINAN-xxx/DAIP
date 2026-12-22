<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { Button as AButton, Textarea as ATextarea } from 'ant-design-vue'
import { CheckOutlined, DownOutlined, UpOutlined } from '@ant-design/icons-vue'
import type { WorkQuestion } from '../api/index.ts'

const props = defineProps<{
  question: WorkQuestion
  open: boolean
  choices: string[]
  text: string
  disabled: boolean
}>()
const emit = defineEmits<{
  'update:open': [open: boolean]
  'update:choices': [choices: string[]]
  submit: [confirmPlan: boolean]
  'update:text': [text: string]
  keydown: [event: KeyboardEvent]
}>()
const editing = ref(false)
const reply = ref<HTMLElement | null>(null)
const hasText = computed(() => Boolean(props.text.trim()))
const plan = computed(() => props.question.kind === 'plan')
const label = computed(() => {
  if (plan.value) return '确认计划'
  if (props.question.kind === 'input') return '补充信息'
  return props.question.multiple ? '选择方案 · 多选' : '选择方案'
})
const fieldLabel = computed(() =>
  plan.value ? '计划修改意见' : props.question.kind === 'choice' ? '其他方案或补充说明' : '补充信息'
)
async function editPlan(): Promise<void> {
  editing.value = true
  await nextTick()
  reply.value?.querySelector('textarea')?.focus()
}
function collapse(event: KeyboardEvent): void {
  if (!event.isComposing && event.keyCode !== 229 && props.open) {
    event.preventDefault()
    emit('update:open', false)
  }
}
function toggle(value: string) {
  if (props.disabled) return
  if (props.choices.includes(value)) {
    emit(
      'update:choices',
      props.choices.filter((item) => item !== value)
    )
  } else {
    emit('update:choices', props.question.multiple ? [...props.choices, value] : [value])
  }
}
</script>

<template>
  <section
    class="work-question"
    role="dialog"
    aria-modal="false"
    aria-label="工作空间提问"
    @keydown.esc.stop="collapse"
  >
    <header>
      <h3>
        <span>{{ question.question }}</span
        ><small v-if="question.multiple">可多选</small>
      </h3>
      <AButton type="text" size="small" :aria-expanded="open" @click="emit('update:open', !open)">
        {{ open ? '稍后处理' : '查看待回复问题' }}
        <DownOutlined v-if="open" aria-hidden="true" />
        <UpOutlined v-else aria-hidden="true" />
      </AButton>
    </header>
    <template v-if="open">
      <div class="work-question__body">
        <p v-if="question.reason">{{ question.reason }}</p>
        <div
          v-if="question.options.length"
          role="group"
          :aria-label="label"
          class="work-question__choices"
        >
          <button
            v-for="(option, index) in question.options"
            :key="option"
            type="button"
            :disabled="disabled"
            :aria-pressed="choices.includes(option)"
            @click="toggle(option)"
          >
            <span class="work-question__number" aria-hidden="true">{{ index + 1 }}</span>
            <span>{{ option }}<small v-if="option === question.recommended">推荐</small></span>
            <CheckOutlined v-if="choices.includes(option)" aria-hidden="true" />
          </button>
        </div>
        <ol v-if="plan">
          <li v-for="(step, index) in question.steps" :key="index">{{ step }}</li>
        </ol>
      </div>
      <div ref="reply" class="work-question__reply">
        <ATextarea
          v-if="!plan || editing || hasText"
          :aria-label="fieldLabel"
          :value="text"
          :disabled="disabled"
          :auto-size="{ minRows: 1, maxRows: 4 }"
          :maxlength="4000"
          :placeholder="
            plan
              ? '你希望怎么调整？'
              : question.options.length
                ? '其他方案或补充说明（可选）'
                : '输入你的回答…'
          "
          @update:value="emit('update:text', $event)"
          @keydown="emit('keydown', $event)"
        />
        <div v-else class="work-question__notice">确认计划不会授予沙盒操作权限。</div>
        <AButton v-if="plan && !editing && !hasText" :disabled="disabled" @click="editPlan"
          >调整计划</AButton
        >
        <AButton v-else-if="plan && !hasText" :disabled="disabled" @click="editing = false"
          >取消修改</AButton
        >
        <AButton
          v-if="!plan || !editing || hasText"
          type="primary"
          :disabled="disabled || (!plan && !hasText && !choices.length)"
          @click="emit('submit', plan && !hasText)"
        >
          {{ plan ? (hasText ? '提交修改意见' : '按计划继续') : '提交回复' }}
        </AButton>
      </div>
    </template>
  </section>
</template>

<style scoped>
.work-question {
  flex: 0 1 auto;
  min-height: 0;
  overflow: auto;
  margin: 0 0 12px;
  padding: 14px 16px;
  border: 1px solid var(--gray-200);
  border-radius: 16px;
  background: var(--bg-container);
  box-shadow:
    0 4px 18px rgb(36 39 51 / 8%),
    0 1px 3px rgb(36 39 51 / 4%);
  color: var(--color-text);
  font-size: 14px;
  line-height: 1.6;
  overflow-wrap: anywhere;
}
.work-question header,
.work-question__reply {
  display: flex;
  align-items: center;
  gap: 10px;
}
.work-question header {
  align-items: flex-start;
}
.work-question header :deep(.ant-btn-text) {
  color: var(--color-text-secondary);
  font-size: 13px;
}
.work-question header :deep(.anticon) {
  font-size: 11px;
}
.work-question h3 {
  flex: 1;
  min-width: 0;
  margin: 0;
  font-size: 15px;
  line-height: 24px;
  font-weight: 600;
}
.work-question__body {
  max-height: min(31dvh, 272px);
  overflow: auto;
  scrollbar-width: thin;
}
.work-question p {
  color: var(--color-text-secondary);
  margin: 4px 0 0;
  white-space: pre-wrap;
}
.work-question ol {
  margin: 8px 0 0;
  padding-left: 22px;
}
.work-question__choices {
  display: grid;
  gap: 3px;
  padding: 9px 0 1px;
}
.work-question__choices button {
  display: grid;
  grid-template-columns: 22px 1fr 16px;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
  padding: 7px 10px;
  text-align: left;
  font: inherit;
  border: 0;
  border-radius: 9px;
  color: inherit;
  background: transparent;
  cursor: pointer;
}
.work-question__number {
  display: grid;
  place-items: center;
  height: 22px;
  border: 1px solid var(--gray-200);
  border-radius: 6px;
  font-size: 12px;
  color: var(--color-text-secondary);
  background: var(--bg-container);
}
.work-question__choices button:enabled:hover {
  background: var(--gray-50);
}
.work-question__choices button[aria-pressed='true'],
.work-question__choices button[aria-pressed='true']:hover {
  color: var(--main-700);
  background: var(--main-50);
}
.work-question__choices button[aria-pressed='true'] .work-question__number {
  color: var(--bg-container);
  border-color: var(--main-700);
  background: var(--main-700);
}
.work-question h3 small,
.work-question__choices small {
  margin-left: 8px;
  color: var(--main-700);
  font-size: 12px;
  white-space: nowrap;
}
.work-question__reply {
  margin-top: 12px;
  align-items: flex-end;
}
.work-question__reply :deep(textarea) {
  min-width: 0;
  padding: 7px 11px;
  font-size: 14px;
  line-height: 22px;
  border-radius: 10px;
}
.work-question__reply :deep(.ant-btn) {
  height: 38px;
  border-radius: 10px;
  flex-shrink: 0;
}
.work-question__notice {
  flex: 1;
  align-self: center;
  color: var(--color-text-secondary);
  font-size: 12px;
}
/* On narrow screens the floating launcher would cover the right edge of the answer field. */
@media (max-width: 1320px) {
  :global(body:has(.work-question__body) .assistant-float__launcher[aria-expanded='false']) {
    visibility: hidden;
  }
}
@media (max-width: 560px) {
  .work-question {
    padding: 12px;
  }
  .work-question__reply {
    gap: 8px;
    flex-wrap: wrap;
    justify-content: flex-end;
  }
  .work-question__notice {
    flex: 1 0 100%;
  }
  .work-question__reply :deep(textarea) {
    flex: 1 1 150px;
    font-size: 16px;
  }
  .work-question__choices button {
    min-height: 44px;
  }
}
@media (prefers-reduced-motion: no-preference) {
  .work-question {
    animation: question-enter 0.18s ease-out;
  }
  @keyframes question-enter {
    from {
      opacity: 0;
      transform: translateY(5px);
    }
  }
}
</style>
