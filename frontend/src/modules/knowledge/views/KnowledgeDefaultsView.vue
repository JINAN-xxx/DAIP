<script setup lang="ts">
import { useRouter } from 'vue-router'
import { computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import {
  Alert as AAlert,
  Button as AButton,
  Form as AForm,
  FormItem as AFormItem,
  InputNumber as AInputNumber,
  Select as ASelect,
  Spin as ASpin
} from 'ant-design-vue'
import { feedback as message } from '../../../shared/feedback.ts'
import WorkspaceToolbar from '../../../shared/components/WorkspaceToolbar.vue'
import DocumentParsingSettings from '../components/DocumentParsingSettings.vue'
import WorkspacePanel from '../../../shared/components/WorkspacePanel.vue'
import RefreshButton from '../../../shared/components/RefreshButton.vue'
import { errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import { canUseCapability } from '../../identity/public.ts'
import { getModels } from '../../models/public.ts'
import type { ChatModel } from '../../models/public.ts'
import { getKnowledgeDefaults, updateKnowledgeDefaults } from '../api/index.ts'

const router = useRouter()
const scope = new RequestScope(),
  savingScope = new RequestScope()
const loading = ref(false),
  saving = ref(false),
  error = ref('')
const models = ref<ChatModel[]>([])
const writable = computed(() => canUseCapability('knowledge_settings', 'update'))
const form = reactive<{
  default_embed_model_id: string | null
  default_rerank_model_id: string | null
  chunk_size: number | null
  chunk_overlap: number | null
  retrieval_top_k: number | null
  similarity_threshold: number | null
  rerank_score_floor: number | null
  version: number
}>({
  default_embed_model_id: null,
  default_rerank_model_id: null,
  chunk_size: 1000,
  chunk_overlap: 200,
  retrieval_top_k: 8,
  similarity_threshold: 0,
  rerank_score_floor: 0.5,
  version: 1
})
function options(kind: 'embedding' | 'rerank', selected: string | null) {
  const values = models.value
    .filter((model) => model.model_type === kind && model.enabled)
    .map((model) => ({ label: model.name, value: model.id, disabled: false }))
  if (selected && !values.some((item) => item.value === selected))
    values.push({ label: '当前配置模型（不可用，请重新选择）', value: selected, disabled: true })
  return values
}
const embeddingOptions = computed(() => options('embedding', form.default_embed_model_id))
const rerankOptions = computed(() => options('rerank', form.default_rerank_model_id))
async function load() {
  const ticket = scope.replace()
  loading.value = true
  error.value = ''
  try {
    const [defaults, available] = await Promise.all([
      getKnowledgeDefaults(ticket.signal),
      getModels(ticket.signal)
    ])
    if (!ticket.isCurrent()) return
    Object.assign(form, defaults)
    models.value = available
  } catch (failure) {
    if (ticket.isCurrent() && !isAborted(failure)) error.value = errorMessage(failure)
  } finally {
    if (ticket.isCurrent()) loading.value = false
  }
}
async function save() {
  if (loading.value || saving.value || !writable.value) return
  const size = form.chunk_size,
    overlap = form.chunk_overlap,
    topK = form.retrieval_top_k,
    similarity = form.similarity_threshold,
    floor = form.rerank_score_floor
  if (size === null || overlap === null || topK === null || similarity === null || floor === null) {
    error.value = '请填写完整的切片与检索配置'
    return
  }
  if (!Number.isInteger(size) || !Number.isInteger(overlap) || !Number.isInteger(topK)) {
    error.value = '切片大小、重叠大小和检索数量必须为整数'
    return
  }
  if (overlap >= size) {
    error.value = '重叠大小必须小于切片大小'
    return
  }
  if (
    !form.default_rerank_model_id ||
    !models.value.some(
      (model) =>
        model.id === form.default_rerank_model_id && model.model_type === 'rerank' && model.enabled
    )
  ) {
    error.value = '必须选择已启用的默认重排模型'
    return
  }
  const ticket = savingScope.replace()
  saving.value = true
  error.value = ''
  try {
    const result = await updateKnowledgeDefaults(
      {
        expected_version: form.version,
        default_embed_model_id: form.default_embed_model_id,
        default_rerank_model_id: form.default_rerank_model_id,
        chunk_size: size,
        chunk_overlap: overlap,
        retrieval_top_k: topK,
        similarity_threshold: similarity,
        rerank_score_floor: floor
      },
      ticket.signal
    )
    if (!ticket.isCurrent()) return
    Object.assign(form, result)
    void message.success('知识服务配置已保存')
  } catch (failure) {
    if (ticket.isCurrent() && !isAborted(failure)) error.value = errorMessage(failure)
  } finally {
    if (ticket.isCurrent()) saving.value = false
  }
}
onMounted(load)
onBeforeUnmount(() => {
  scope.dispose()
  savingScope.dispose()
})
</script>
<template>
  <section class="knowledge-service-page">
    <WorkspaceToolbar
      page
      title="知识库默认配置"
      subtitle="向量与切片参数用于新建；默认重排用于所有继承默认的知识库"
    >
      <template #actions>
        <AButton v-if="canUseCapability('knowledge', 'read')" @click="router.push('/knowledge')">
          返回知识库
        </AButton>
        <RefreshButton label="刷新知识服务" :loading="loading" :disabled="saving" @click="load" />
        <AButton v-if="writable" type="primary" :loading="saving" :disabled="loading" @click="save"
          >保存配置</AButton
        >
      </template>
    </WorkspaceToolbar>
    <div class="knowledge-service-body">
      <AAlert v-if="error" type="error" :message="error" show-icon />
      <ASpin :spinning="loading">
        <WorkspacePanel>
          <AForm layout="vertical" :disabled="loading || saving || !writable">
            <AFormItem label="默认向量模型" html-for="knowledge-default-embedding">
              <ASelect
                id="knowledge-default-embedding"
                :value="form.default_embed_model_id ?? undefined"
                :options="embeddingOptions"
                allow-clear
                placeholder="选择已启用的向量模型"
                aria-label="默认向量模型"
                @update:value="
                  (value) =>
                    (form.default_embed_model_id = typeof value === 'string' ? value : null)
                "
              />
              <p>
                用于新建知识库。已有知识库继续使用其生效索引绑定的模型，更换时需要重新处理资料。
              </p>
            </AFormItem>
            <AFormItem label="默认重排模型" html-for="knowledge-default-reranker" required>
              <ASelect
                id="knowledge-default-reranker"
                :value="form.default_rerank_model_id ?? undefined"
                :options="rerankOptions"
                placeholder="选择已启用的重排模型"
                aria-label="默认重排模型"
                @update:value="
                  (value) =>
                    (form.default_rerank_model_id = typeof value === 'string' ? value : null)
                "
              />
              <p>
                用于继承默认重排的知识库。修改后新检索使用该模型，无需重建索引；缺少配置或重排失败时不返回未经重排的结果。
              </p>
            </AFormItem>
            <div class="knowledge-default-chunks">
              <AFormItem label="默认切片大小"
                ><AInputNumber
                  :value="form.chunk_size ?? ''"
                  :min="100"
                  :max="4000"
                  :precision="0"
                  aria-label="默认切片大小"
                  @update:value="
                    (value) => (form.chunk_size = typeof value === 'number' ? value : null)
                  "
              /></AFormItem>
              <AFormItem label="默认重叠大小"
                ><AInputNumber
                  :value="form.chunk_overlap ?? ''"
                  :min="0"
                  :max="Math.min(1000, (form.chunk_size ?? 1000) - 1)"
                  :precision="0"
                  aria-label="默认重叠大小"
                  @update:value="
                    (value) => (form.chunk_overlap = typeof value === 'number' ? value : null)
                  "
              /></AFormItem>
            </div>
            <div class="knowledge-default-chunks">
              <AFormItem label="默认检索数量"
                ><AInputNumber
                  :value="form.retrieval_top_k ?? ''"
                  :min="1"
                  :max="15"
                  :precision="0"
                  aria-label="默认检索数量"
                  @update:value="
                    (value) => (form.retrieval_top_k = typeof value === 'number' ? value : null)
                  "
              /></AFormItem>
              <AFormItem label="默认相似度阈值"
                ><AInputNumber
                  :value="form.similarity_threshold ?? ''"
                  :min="-1"
                  :max="1"
                  :step="0.01"
                  aria-label="默认相似度阈值"
                  @update:value="
                    (value) =>
                      (form.similarity_threshold = typeof value === 'number' ? value : null)
                  "
              /></AFormItem>
              <AFormItem label="默认重排分数下限"
                ><AInputNumber
                  :value="form.rerank_score_floor ?? ''"
                  :min="0"
                  :max="1"
                  :step="0.01"
                  aria-label="默认重排分数下限"
                  @update:value="
                    (value) => (form.rerank_score_floor = typeof value === 'number' ? value : null)
                  "
              /></AFormItem>
            </div>
            <p>
              以上检索参数作为会话检索的默认值：检索数量控制最终返回条数上限，相似度阈值过滤低相关候选，重排分数下限过滤精排后的弱相关结果。
            </p>
          </AForm>
          <AAlert
            v-if="!form.default_embed_model_id"
            type="info"
            message="尚未设置默认向量模型，新知识库暂不能创建。"
            show-icon
          />
        </WorkspacePanel>
      </ASpin>
      <DocumentParsingSettings :writable="writable" />
    </div>
  </section>
</template>
<style scoped>
.knowledge-service-body {
  display: grid;
  gap: 16px;
  max-width: 960px;
  padding: 0 28px 28px;
}
.knowledge-service-body :deep(.ant-select) {
  width: 100%;
}
.knowledge-service-body p {
  margin: 8px 0 0;
  color: var(--color-text-secondary);
  font-size: 13px;
  line-height: 1.7;
}
.knowledge-default-chunks {
  display: flex;
  gap: 24px;
}
.knowledge-default-chunks :deep(.ant-input-number) {
  width: 100%;
}
@media (max-width: 640px) {
  .knowledge-service-body {
    padding: 0 16px 16px;
  }
}
</style>
