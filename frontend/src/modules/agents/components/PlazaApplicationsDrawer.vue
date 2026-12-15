<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Button as AButton, Textarea as ATextarea, Select as ASelect } from 'ant-design-vue'
import ApprovalApplicationRow from '../../../shared/components/ApprovalApplicationRow.vue'
import ResourceDrawer from '../../../shared/components/ResourceDrawer.vue'
import WorkspaceState from '../../../shared/components/WorkspaceState.vue'
import { errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import {
  listPlazaApplications,
  listPlazaDepartments,
  resolvePlazaApplication
} from '../api/index.ts'
import type { PlazaApplication } from '../api/index.ts'

const props = defineProps<{ open: boolean; review: boolean }>()
const emit = defineEmits<{ close: []; changed: [] }>()
const scope = new RequestScope()
const rows = ref<PlazaApplication[]>([])
const departments = ref<{ id: string; name: string }[]>([])
const selected = ref<PlazaApplication | null>(null)
const department = ref('')
const note = ref('')
const offset = ref(0)
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const options = computed(() => [
  { value: '', label: '全员' },
  ...departments.value.map(({ id, name }) => ({ value: id, label: name }))
])
function select(row: PlazaApplication): void {
  selected.value = selected.value?.id === row.id ? null : row
  department.value = row.departmentId ?? ''
  note.value = ''
}

async function load(): Promise<void> {
  const ticket = scope.replace()
  loading.value = true
  error.value = ''
  try {
    const [items, choices] = await Promise.all([
      listPlazaApplications(props.review, offset.value, ticket.signal),
      props.review ? listPlazaDepartments(ticket.signal) : Promise.resolve([])
    ])
    if (ticket.isCurrent()) {
      rows.value = items
      departments.value = choices
    }
  } catch (reason) {
    if (ticket.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  } finally {
    if (ticket.isCurrent()) loading.value = false
  }
}

function turnPage(step: number): void {
  offset.value += step
  selected.value = null
  void load()
}

async function decide(approve?: boolean): Promise<void> {
  const row = selected.value
  if (!row || row.status !== 'pending' || saving.value || (approve === false && !note.value.trim()))
    return
  const ticket = scope.replace()
  saving.value = true
  error.value = ''
  try {
    await resolvePlazaApplication(
      row.id,
      props.review ? 'review' : 'withdraw',
      approve === undefined
        ? null
        : {
            approve,
            department_id: department.value || null,
            note: note.value.trim()
          },
      ticket.signal
    )
    if (ticket.isCurrent()) {
      selected.value = null
      emit('changed')
      saving.value = false
      await load()
    }
  } catch (reason) {
    if (ticket.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  } finally {
    if (ticket.isCurrent()) saving.value = false
  }
}
watch(
  () => props.open,
  (open) => {
    scope.replace()
    saving.value = loading.value = false
    rows.value = []
    selected.value = null
    offset.value = 0
    if (open) void load()
  }
)
onBeforeUnmount(() => scope.dispose())
</script>

<template>
  <ResourceDrawer :open="open" :title="review ? '上架审批' : '我的上架申请'" @close="emit('close')">
    <p v-if="error" class="run-error" role="alert">{{ error }}</p>
    <WorkspaceState v-if="loading" kind="loading" />
    <WorkspaceState v-else-if="!rows.length && !error" kind="empty" title="暂无申请" />
    <ul v-else class="applications">
      <li v-for="row in rows" :key="row.id">
        <ApprovalApplicationRow
          :name="row.config.name"
          :status="row.status"
          :version="row.agentVersion"
          :owner="review ? row.ownerName || '账号不可用' : ''"
          :created-at="row.createdAt"
          :reviewer="row.reviewerName"
          :reviewer-username="review ? row.reviewerUsername : ''"
          :reviewed-at="review || row.status === 'rejected' ? row.reviewedAt : ''"
          :expanded="selected?.id === row.id"
          :disabled="saving"
          @toggle="select(row)"
        />
        <section v-if="selected?.id === row.id" class="application-details">
          <p><strong>申请理由</strong> {{ selected.reason }}</p>
          <p v-if="selected.reviewNote">
            <strong>{{ selected.status === 'rejected' ? '驳回原因' : '审批意见' }}</strong>
            {{ selected.reviewNote }}
          </p>
          <p v-if="selected.config.knowledgeBaseIds.length">
            <strong>来源展示</strong>
            {{ selected.allowSourceDisplay ? '展示文档名和引用片段' : '按知识库权限展示' }}
          </p>
          <template v-if="review">
            <dl class="application-resources">
              <dt>申请人</dt>
              <dd>
                {{ selected.ownerName || '账号不可用' }}
                <small
                  v-if="selected.ownerUsername && selected.ownerUsername !== selected.ownerName"
                >
                  {{ selected.ownerUsername }}
                </small>
              </dd>
              <dt>模型</dt>
              <dd>{{ selected.modelName || '模型不可用' }}</dd>
              <template v-if="selected.knowledgeBaseNames.length">
                <dt>知识库</dt>
                <dd>
                  {{ selected.knowledgeBaseNames.join('、') }}
                  <small>{{ selected.allowKnowledge ? '已授权检索' : '未授权检索' }}</small>
                </dd>
              </template>
            </dl>
            <p v-if="selected.config.systemPrompt" class="application-prompt">
              {{ selected.config.systemPrompt }}
            </p>
            <template v-if="selected.status === 'pending'">
              <label for="review-department">广场可见范围</label>
              <ASelect
                id="review-department"
                :value="department"
                :options="options"
                @update:value="
                  (value) => {
                    if (typeof value === 'string') department = value
                  }
                "
              />
              <label for="review-note">审批意见</label>
              <a-textarea id="review-note" v-model:value="note" :maxlength="500" :rows="3" />
              <div class="application-actions">
                <AButton danger :disabled="saving || !note.trim()" @click="decide(false)"
                  >驳回</AButton
                >
                <AButton type="primary" :loading="saving" @click="decide(true)">批准上架</AButton>
              </div>
            </template>
          </template>
          <AButton v-else-if="selected.status === 'pending'" :loading="saving" @click="decide()"
            >撤回申请</AButton
          >
        </section>
      </li>
    </ul>
    <div v-if="offset || rows.length === 20" class="application-actions">
      <AButton :disabled="offset === 0 || loading || saving" @click="turnPage(-20)">上一页</AButton>
      <AButton :disabled="rows.length < 20 || loading || saving" @click="turnPage(20)"
        >下一页</AButton
      >
    </div>
  </ResourceDrawer>
</template>

<style scoped>
.applications {
  display: grid;
  gap: 8px;
  margin: 0 0 12px;
  padding: 0;
  list-style: none;
}
.application-details {
  display: grid;
  gap: 8px;
  margin-top: 6px;
  padding: 12px;
  border-radius: 8px;
  background: var(--gray-50);
  overflow-wrap: anywhere;
}
.application-details p {
  margin: 0;
}
.application-resources {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  gap: 8px 14px;
  margin: 4px 0;
  padding: 12px;
  border: 1px solid var(--gray-150);
  border-radius: 8px;
}
.application-resources dt,
.application-resources small {
  color: var(--color-text-secondary);
}
.application-resources dd {
  margin: 0;
}
.application-resources small {
  display: block;
}
.application-prompt {
  white-space: pre-wrap;
  max-height: 240px;
  overflow: auto;
}
.application-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
</style>
