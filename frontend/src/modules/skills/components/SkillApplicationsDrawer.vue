<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Alert as AAlert, Button as AButton, Textarea as ATextarea } from 'ant-design-vue'
import ApprovalApplicationRow from '../../../shared/components/ApprovalApplicationRow.vue'
import ResourceDrawer from '../../../shared/components/ResourceDrawer.vue'
import WorkspaceState from '../../../shared/components/WorkspaceState.vue'
import { errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import {
  getSkillApplicationContent,
  listSkillApplications,
  resolveSkillApplication,
  skillApplicationPackageUrl
} from '../api/index.ts'
import type { SkillApplication } from '../api/index.ts'

const props = defineProps<{ mode: 'mine' | 'review' | null }>()
const emit = defineEmits<{ close: []; changed: [] }>()
const listScope = new RequestScope()
const detailScope = new RequestScope()
const review = computed(() => props.mode === 'review')
const rows = ref<SkillApplication[]>([])
const selected = ref<SkillApplication | null>(null)
const content = ref('')
const note = ref('')
const offset = ref(0)
const loading = ref(false)
const previewLoading = ref(false)
const saving = ref(false)
const error = ref('')
const detailError = ref('')
const pageSize = 20

function resetDetail(): void {
  detailScope.replace()
  selected.value = null
  content.value = note.value = detailError.value = ''
  saving.value = previewLoading.value = false
}

async function load(): Promise<void> {
  const ticket = listScope.replace()
  loading.value = true
  error.value = ''
  try {
    const items = await listSkillApplications(review.value, offset.value, ticket.signal)
    if (ticket.isCurrent()) rows.value = items
  } catch (failure) {
    if (ticket.isCurrent() && !isAborted(failure)) error.value = errorMessage(failure)
  } finally {
    if (ticket.isCurrent()) loading.value = false
  }
}

async function select(row: SkillApplication): Promise<void> {
  resetDetail()
  selected.value = row
  const ticket = detailScope.replace()
  previewLoading.value = true
  try {
    const text = await getSkillApplicationContent(row.id, review.value, ticket.signal)
    if (ticket.isCurrent()) content.value = text
  } catch (failure) {
    if (ticket.isCurrent() && !isAborted(failure)) detailError.value = errorMessage(failure)
  } finally {
    if (ticket.isCurrent()) previewLoading.value = false
  }
}

function turnPage(step: number): void {
  offset.value += step
  resetDetail()
  void load()
}

async function decide(approve?: boolean): Promise<void> {
  const row = selected.value
  if (
    !row ||
    row.status !== 'pending' ||
    previewLoading.value ||
    saving.value ||
    (approve === false && !note.value.trim())
  )
    return
  const ticket = detailScope.replace()
  saving.value = true
  detailError.value = ''
  try {
    const updated = await resolveSkillApplication(
      row.id,
      approve === undefined ? null : { approve, note: note.value.trim() },
      ticket.signal
    )
    if (ticket.isCurrent()) {
      selected.value = {
        ...row,
        ...updated,
        ownerName: row.ownerName,
        ownerUsername: row.ownerUsername
      }
      emit('changed')
      await load()
    }
  } catch (failure) {
    if (ticket.isCurrent() && !isAborted(failure)) detailError.value = errorMessage(failure)
  } finally {
    if (ticket.isCurrent()) saving.value = false
  }
}

watch(
  () => props.mode,
  (mode) => {
    listScope.replace()
    resetDetail()
    rows.value = []
    offset.value = 0
    loading.value = false
    error.value = ''
    if (mode) void load()
  },
  { immediate: true }
)
onBeforeUnmount(() => {
  listScope.dispose()
  detailScope.dispose()
})
</script>

<template>
  <ResourceDrawer
    :open="mode !== null"
    :title="review ? '上架审批' : '我的上架申请'"
    @close="emit('close')"
  >
    <WorkspaceState v-if="loading" kind="loading" />
    <WorkspaceState v-else-if="error" kind="error" :message="error" @retry="load" />
    <WorkspaceState v-else-if="!rows.length" kind="empty" title="暂无申请" />
    <ul v-else class="application-list">
      <li v-for="row in rows" :key="row.id">
        <ApprovalApplicationRow
          :name="row.name"
          :status="row.status"
          :version="row.version"
          :owner="review ? row.ownerName || '账号不可用' : ''"
          :created-at="row.createdAt"
          :reviewer="row.reviewerName"
          :reviewer-username="review ? row.reviewerUsername : ''"
          :reviewed-at="review || row.status === 'rejected' ? row.reviewedAt : ''"
          :expanded="selected?.id === row.id"
          :disabled="saving"
          @toggle="selected?.id === row.id ? resetDetail() : select(row)"
        />
        <section v-if="selected?.id === row.id" class="application-details">
          <dl>
            <template v-if="review">
              <dt>申请人</dt>
              <dd>
                {{ selected.ownerName || '账号不可用' }}
                <span
                  v-if="selected.ownerUsername && selected.ownerUsername !== selected.ownerName"
                >
                  （{{ selected.ownerUsername }}）
                </span>
              </dd>
            </template>
            <dt>申请理由</dt>
            <dd>{{ selected.reason }}</dd>
            <template v-if="selected.reviewNote">
              <dt>{{ selected.status === 'rejected' ? '驳回原因' : '审批意见' }}</dt>
              <dd>{{ selected.reviewNote }}</dd>
            </template>
          </dl>
          <AAlert v-if="detailError" type="error" show-icon :message="detailError" />
          <WorkspaceState v-if="previewLoading" kind="loading" />
          <pre v-else-if="content" aria-label="送审技能正文">{{ content }}</pre>
          <AButton v-else-if="detailError" :disabled="saving" @click="select(selected)"
            >重新加载正文</AButton
          >
          <AButton v-if="review" :href="skillApplicationPackageUrl(selected.id)">
            下载送审技能包
          </AButton>
          <template v-if="selected.status === 'pending'">
            <template v-if="review">
              <label for="skill-review-note">审批意见</label>
              <a-textarea
                id="skill-review-note"
                v-model:value="note"
                :maxlength="500"
                :rows="3"
                :disabled="saving"
              />
              <div class="application-actions">
                <AButton
                  danger
                  :disabled="previewLoading || saving || !note.trim()"
                  @click="decide(false)"
                  >驳回</AButton
                >
                <AButton type="primary" :disabled="!content" :loading="saving" @click="decide(true)"
                  >批准上架</AButton
                >
              </div>
            </template>
            <div v-else class="application-actions">
              <AButton :disabled="previewLoading" :loading="saving" @click="decide()"
                >撤回申请</AButton
              >
            </div>
          </template>
        </section>
      </li>
    </ul>
    <div v-if="offset || rows.length === pageSize" class="application-actions">
      <AButton :disabled="!offset || loading || saving" @click="turnPage(-pageSize)"
        >上一页</AButton
      >
      <AButton :disabled="rows.length < pageSize || loading || saving" @click="turnPage(pageSize)"
        >下一页</AButton
      >
    </div>
  </ResourceDrawer>
</template>

<style scoped>
.application-list {
  display: grid;
  gap: 8px;
  margin: 0 0 12px;
  padding: 0;
  list-style: none;
}
.application-details {
  display: grid;
  gap: 10px;
  margin-top: 6px;
  padding: 12px;
  border-radius: 8px;
  background: var(--gray-50);
  overflow-wrap: anywhere;
}
.application-details dl,
.application-details dd,
.application-details pre {
  margin: 0;
}
.application-details dl {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  gap: 8px 12px;
}
.application-details dt {
  color: var(--color-text-secondary);
}
.application-details pre {
  max-height: 280px;
  overflow: auto;
  padding: 12px;
  border: 1px solid var(--gray-150);
  border-radius: 8px;
  white-space: pre-wrap;
}
.application-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
</style>
