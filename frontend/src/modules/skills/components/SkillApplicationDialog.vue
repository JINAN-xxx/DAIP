<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from 'vue'
import { Alert as AAlert, Modal as AModal, Textarea as ATextarea } from 'ant-design-vue'
import { errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import { applyPlatformSkill } from '../api/index.ts'
import type { Skill } from '../api/index.ts'

const props = defineProps<{ skill: Skill | null }>()
const emit = defineEmits<{ close: []; submitted: [] }>()
const scope = new RequestScope()
const reason = ref('')
const saving = ref(false)
const error = ref('')

watch(
  () => props.skill,
  () => {
    scope.replace()
    reason.value = ''
    saving.value = false
    error.value = ''
  }
)

async function submit(): Promise<void> {
  if (!props.skill || !reason.value.trim() || saving.value) return
  const ticket = scope.replace()
  saving.value = true
  error.value = ''
  try {
    await applyPlatformSkill(props.skill, reason.value.trim(), ticket.signal)
    if (ticket.isCurrent()) emit('submitted')
  } catch (failure) {
    if (ticket.isCurrent() && !isAborted(failure)) error.value = errorMessage(failure)
  } finally {
    if (ticket.isCurrent()) saving.value = false
  }
}

onBeforeUnmount(() => scope.dispose())
</script>

<template>
  <a-modal
    :open="skill !== null"
    :title="skill?.platformRevisionId ? '申请更新上架版本' : '申请上架'"
    ok-text="提交申请"
    cancel-text="取消"
    :ok-button-props="{ disabled: !reason.trim() }"
    :confirm-loading="saving"
    :closable="!saving"
    :mask-closable="!saving"
    :keyboard="!saving"
    :cancel-button-props="{ disabled: saving }"
    @ok="submit"
    @cancel="emit('close')"
  >
    <div v-if="skill" class="application-form">
      <AAlert v-if="error" type="error" :message="error" show-icon />
      <p>{{ skill.skillName }} · {{ skill.version }}</p>
      <p v-if="skill.fileCount > 1">审批通过后，脚本和资源将随当前版本一起上架。</p>
      <label for="skill-application-reason">申请理由</label>
      <a-textarea
        id="skill-application-reason"
        v-model:value="reason"
        :maxlength="500"
        :rows="4"
        :disabled="saving"
      />
    </div>
  </a-modal>
</template>

<style scoped>
.application-form {
  display: grid;
  gap: 8px;
}
.application-form p {
  margin: 0;
  overflow-wrap: anywhere;
}
</style>
