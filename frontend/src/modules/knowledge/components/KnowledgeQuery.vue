<!-- Adapted from the original knowledge workspace, MIT licensed. -->
<template>
  <section class="knowledge-query">
    <div class="knowledge-query__content">
      <div class="query-intro">
        <p>输入问题，查看知识库中匹配的资料片段。</p>
        <a-button type="text" size="small" aria-label="清空检索结果" @click="emit('refresh')"
          ><ClearOutlined />清空结果</a-button
        >
      </div>

      <div class="query-controls">
        <a-input
          v-model:value="queryText"
          :disabled="loading"
          :maxlength="8000"
          placeholder="输入需要验证的问题"
          aria-label="检索问题"
          @press-enter="submit"
        />
        <a-select
          :disabled="loading || recoverable"
          aria-label="检索方式"
          :value="retrievalValue"
          :options="retrievalOptions"
          @update:value="setRetrieval"
        >
          <template #option="{ value }">
            <a-tooltip :title="retrievalReasons[value as RetrievalPath]">
              <span>{{ retrievalLabels[value as RetrievalPath] }}</span>
            </a-tooltip>
          </template>
        </a-select>
        <a-button
          type="primary"
          :disabled="!queryText.trim() || loading || recoverable"
          :aria-label="loading ? '检索中' : '检索'"
          @click="submit"
        >
          <template #icon>
            <LoadingOutlined v-if="loading" spin />
            <SearchOutlined v-else />
          </template>
          {{ loading ? '检索中' : '检索' }}
        </a-button>
      </div>

      <a-button
        v-if="canDiagnose"
        type="link"
        class="query-advanced-toggle"
        @click="advanced = !advanced"
        >{{ advanced ? '收起高级诊断' : '高级诊断' }}</a-button
      >
      <div v-if="canDiagnose && advanced && diagnostics" class="query-diagnostics">
        <p>
          召回：{{
            retrieval === 'mixed'
              ? '全域知识混合检索（向量 + 图谱结果合并）'
              : retrieval === 'graph'
                ? '知识库图谱检索'
                : Object.values(diagnostics.retrieval_modes).includes('hybrid')
                  ? '向量与关键词混合检索'
                  : '基础向量检索'
          }}
          <template v-if="diagnostics.candidate_count != null">
            · 候选 {{ diagnostics.candidate_count }} 条</template
          ><template v-else> · 候选数未记录</template>
        </p>
        <p v-if="retrieval === 'mixed' && mixedSummary">
          文档找到 {{ mixedSummary.vectorCount }} 段，图谱找到 {{ mixedSummary.graphCount }} 段，
          其中 {{ mixedSummary.overlap }} 段相同。合并后 {{ mixedSummary.merged }} 段，
          图谱补充 {{ mixedSummary.graphOnly }} 段。
        </p>
        <p>
          重排：{{
            {
              not_configured: '未配置',
              pending: '等待中',
              completed: '已完成',
              failed: '重排失败，未返回检索结果',
              fallback: '临时降级，沿用召回顺序',
              no_candidates: '无候选，未重排'
            }[diagnostics.rerank_status]
          }}<span v-if="diagnostics.rerank_milliseconds != null">
            · {{ diagnostics.rerank_milliseconds }} ms</span
          >
        </p>
        <p v-if="diagnostics.rerank_reason">{{ diagnostics.rerank_reason }}</p>
      </div>
      <a-alert
        v-if="retrieval !== 'vector' && graphUnavailableReason"
        class="query-alert"
        type="warning"
        :message="graphUnavailableReason"
        show-icon
      />
      <a-space v-if="loading" class="query-alert"
        ><span>正在准备知识检索</span><a-button @click="emit('cancel')">取消检索</a-button></a-space
      >
      <a-button v-if="recoverable" class="query-alert" @click="emit('recover')">恢复查看</a-button>
      <a-alert v-if="error" class="query-alert" type="error" :message="error" show-icon />
      <template v-if="mixedResult">
        <div class="query-metrics">
          <span>{{ mixedResult.passages.length + ' 条结果' }}</span>
          <span>向量/图谱合并</span>
        </div>
        <article
          v-for="(item, index) in mixedResult.passages"
          :key="item.chunk_id"
          class="query-passage"
          :class="{
            'query-passage--graph-only': item.origin === 'graph',
            'query-passage--both': item.origin === 'both'
          }"
        >
          <div class="query-source">
            <span
              >#{{ index + 1 }} ·
              <a-button
                type="link"
                size="small"
                :aria-label="'查看来源：' + item.title"
                @click="emitMixedSource(item)"
                >{{ item.title }}</a-button
              >
              <span
                class="query-origin"
                :class="{
                  'query-origin--graph': item.origin === 'graph',
                  'query-origin--both': item.origin === 'both'
                }"
              >{{ { vector: '向量', graph: '◉ 图谱', both: '◉ 向量+图谱' }[item.origin] }}</span
              ></span
            >
          </div>
          <p>{{ item.content }}</p>
          <details v-if="canDiagnose && advanced" class="query-source-details">
            <summary>完整来源标识</summary>
            <dl>
              <dt>知识库</dt>
              <dd>{{ item.knowledge_base_id }}</dd>
              <dt>文档</dt>
              <dd>{{ item.document_id }}</dd>
              <dt>原文文件</dt>
              <dd>{{ item.file_id }}</dd>
              <dt>切片</dt>
              <dd>{{ item.chunk_id }}</dd>
              <dt>命中来源</dt>
              <dd>{{ item.origin }}</dd>
            </dl>
          </details>
        </article>
        <WorkspaceState
          v-if="!mixedResult.passages.length"
          kind="empty"
          title="没有检索到相关内容"
        />
      </template>
      <template v-else-if="graphResult">
        <div class="query-metrics">
          <span>{{ graphResult.sources.length + ' 条结果' }}</span>
          <span class="query-metrics--graph">◉ 图谱召回 · 原文切片</span>
        </div>
        <article
          v-for="(source, index) in graphResult.sources"
          :key="source.chunk_id"
          class="query-passage query-passage--graph"
        >
          <div class="query-source">
            <span
              >#{{ index + 1 }} ·
              <a-button
                type="link"
                size="small"
                :aria-label="'查看图谱来源：' + source.document_id"
                @click="emit('graph-source', source)"
                >查看来源</a-button
              >
              <span class="query-origin query-origin--graph">◉ 图谱</span></span
            >
            <span>切片 {{ source.chunk_id.slice(0, 8) }}</span>
          </div>
          <p>{{ source.content }}</p>
          <details v-if="canDiagnose && advanced" class="query-source-details">
            <summary>完整来源标识</summary>
            <dl>
              <dt>文档</dt>
              <dd>{{ source.document_id }}</dd>
              <dt>原文文件</dt>
              <dd>{{ source.file_id }}</dd>
              <dt>切片</dt>
              <dd>{{ source.chunk_id }}</dd>
              <dt>顺序</dt>
              <dd>{{ source.ordinal }}</dd>
              <dt>内容校验</dt>
              <dd>{{ source.content_hash }}</dd>
            </dl>
          </details>
        </article>
        <details v-if="canDiagnose && advanced" class="query-source-details graph-recall-trail">
          <summary>召回实体与关系（诊断）</summary>
          <pre class="query-answer">{{ graphResult.context }}</pre>
        </details>
        <WorkspaceState
          v-if="!graphResult.sources.length"
          kind="empty"
          title="没有检索到相关内容"
          message="图谱召回结果的语义相关度均低于阈值，可尝试换一种表述重新检索。"
        />
      </template>
      <template v-else-if="result">
        <div class="query-metrics">
          <span>{{ result.items.length + ' 条结果' }}</span>
          <span>{{ queryChars }} 字符</span>
          <span>耗时 {{ elapsed }} ms</span>
        </div>

        <article v-for="(item, index) in result.items" :key="item.chunk_id" class="query-passage">
          <div class="query-source">
            <span
              >#{{ index + 1 }} ·
              <a-button
                type="link"
                size="small"
                :aria-label="'查看来源：' + item.title"
                @click="emit('source', item)"
                >{{ item.title }}</a-button
              ></span
            >
          </div>
          <p>{{ item.content }}</p>
          <details v-if="canDiagnose && advanced" class="query-source-details">
            <summary>完整来源标识</summary>
            <dl>
              <dt>知识库</dt>
              <dd>{{ item.knowledge_base_id }}</dd>
              <dt>文档</dt>
              <dd>{{ item.document_id }}</dd>
              <dt>原文文件</dt>
              <dd>{{ item.file_id }}</dd>
              <dt>切片</dt>
              <dd>{{ item.chunk_id }}</dd>
              <template v-if="item.vector_score != null"
                ><dt>向量相似度</dt>
                <dd>{{ item.vector_score.toFixed(4) }}</dd></template
              >
              <template v-if="item.fusion_score != null"
                ><dt>融合分数</dt>
                <dd>{{ item.fusion_score.toFixed(4) }}</dd></template
              >
              <template v-if="item.rerank_score != null"
                ><dt>重排分数</dt>
                <dd>{{ item.rerank_score.toFixed(4) }}</dd></template
              >
              <dt>索引版本</dt>
              <dd>{{ item.index_revision }}</dd>
            </dl>
          </details>
        </article>
        <WorkspaceState v-if="!result.items.length" kind="empty" title="没有检索到相关内容" />
      </template>
      <WorkspaceState
        v-else-if="!loading && !error"
        kind="empty"
        title="验证知识检索效果"
        message="输入问题，查看命中的文档片段、相关性与响应耗时"
      />
    </div>
  </section>
</template>

<script setup lang="ts">
import { LoadingOutlined, ClearOutlined, SearchOutlined } from '@ant-design/icons-vue'
import {
  Alert as AAlert,
  Button as AButton,
  Input as AInput,
  Select as ASelect,
  Space as ASpace,
  Tooltip as ATooltip
} from 'ant-design-vue'
import { computed, ref, watch } from 'vue'
import WorkspaceState from '../../../shared/components/WorkspaceState.vue'
import type { KnowledgeBase, KnowledgeHit, RetrievalDiagnostics } from '../api/index.ts'
import type { GraphQueryResult, GraphSource } from '../api/graph.ts'
import type { MixedPassage, MixedResult, RetrievalPath } from '../composables/useKnowledgeQuery.ts'
const props = defineProps<{
  database: KnowledgeBase
  retrieval: RetrievalPath
  graphResult?: GraphQueryResult | null
  mixedResult?: MixedResult | null
  graphAvailable: boolean
  graphReady: boolean
  graphStateReady: boolean
  result: { items: KnowledgeHit[]; diagnostics?: RetrievalDiagnostics | null | undefined } | null
  loading: boolean
  error: string
  elapsed: number
  recoverable: boolean
}>()
const emit = defineEmits<{
  back: []
  refresh: []
  navigate: [view: string]
  query: [text: string, target: RetrievalPath]
  'select-retrieval': [value: RetrievalPath]
  'graph-source': [source: GraphSource]
  cancel: []
  recover: []
  source: [hit: KnowledgeHit]
}>()
const canDiagnose = computed(() => props.database.can_manage)
const diagnostics = computed(
  () =>
    props.mixedResult?.diagnostics ??
    props.graphResult?.diagnostics ??
    props.result?.diagnostics ??
    null
)
const mixedSummary = computed(() => {
  if (props.retrieval !== 'mixed' || !props.mixedResult) return null
  const passages = props.mixedResult.passages
  const overlap = passages.filter((p) => p.origin === 'both').length
  const vectorOnly = passages.filter((p) => p.origin === 'vector').length
  const graphOnly = passages.filter((p) => p.origin === 'graph').length
  return {
    vectorCount: vectorOnly + overlap,
    graphCount: graphOnly + overlap,
    overlap,
    merged: passages.length,
    graphOnly
  }
})
const advanced = ref(false)
const queryText = ref('')
const retrievalValue = computed(() => props.retrieval)
const graphUnavailableReason = computed(() => graphUnavailableReasonFor(props.retrieval))
const retrievalLabels: Record<RetrievalPath, string> = {
  vector: '向量和关键词检索',
  graph: '知识库图谱检索',
  mixed: '全域知识混合检索'
}
const retrievalReasons = computed<Record<RetrievalPath, string>>(() => ({
  vector: '',
  graph: graphUnavailableReasonFor('graph'),
  mixed: graphUnavailableReasonFor('mixed')
}))
const retrievalOptions = computed(() =>
  (['vector', 'graph', 'mixed'] as const).map((value) => ({
    value,
    label: retrievalLabels[value],
    disabled: retrievalReasons.value[value] !== ''
  }))
)
function graphUnavailableReasonFor(path: RetrievalPath): string {
  if (path === 'vector') return ''
  if (!props.graphAvailable) return '未接入图谱运行服务'
  if (!props.database.enable_knowledge_graph) return '未启用知识图谱'
  if (!props.graphStateReady) return '正在读取图谱配置，请稍候重试'
  if (!props.graphReady) return '图谱尚未构建完成，请先到知识图谱页执行构建'
  return ''
}
const queryChars = computed(() =>
  (props.result?.items ?? []).reduce((count, item) => count + item.content.length, 0)
)
function setRetrieval(value: unknown): void {
  if (value === 'vector' || value === 'graph' || value === 'mixed') emit('select-retrieval', value)
}
function emitMixedSource(item: MixedPassage): void {
  emit('source', {
    chunk_id: item.chunk_id,
    document_id: item.document_id,
    file_id: item.file_id,
    source_id: item.source_id,
    knowledge_base_id: item.knowledge_base_id,
    index_revision: item.index_revision,
    title: item.title,
    content: item.content,
    score: 0
  })
}
function submit(): void {
  if (queryText.value.trim() && !props.loading)
    emit('query', queryText.value.trim(), retrievalValue.value)
}
watch(
  () => props.database.id,
  () => {
    queryText.value = ''
  }
)
</script>
<style scoped lang="scss">
.knowledge-query {
  display: flex;
  min-width: 0;
  min-height: 0;
  height: 100%;
  flex-direction: column;
}

.knowledge-query__content {
  min-width: 0;
  min-height: 0;
  flex: 1;
  overflow: auto;
  padding: 20px 0 28px;
}

.query-intro {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-bottom: 14px;
}
.query-intro p {
  margin: 0;
  font-size: 13px;
  color: var(--color-text-secondary);
}
.query-intro :deep(.ant-btn) {
  color: var(--color-text-secondary);
  font-size: 12px;
}
.query-controls {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 14px;
  border: 1px solid var(--gray-150);
  border-radius: 8px;
  background: var(--bg-container);
}
.query-controls > :deep(.ant-input) {
  flex: 1;
  min-width: 0;
}
.query-controls > :deep(.ant-select) {
  width: 180px;
  flex: none;
}
.query-controls > :deep(.ant-btn) {
  flex: none;
  align-self: stretch;
}

.query-diagnostics {
  margin-top: 12px;
  padding: 12px 16px;
  background: var(--gray-50);
  font-size: 13px;
  color: var(--color-text-secondary);
}
.query-advanced-toggle {
  margin-top: 8px;
}
.query-alert {
  margin-top: 14px;
}

.query-metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 10px 20px;
  margin: 18px 0 8px;
  color: var(--color-text-secondary);
  font-size: 13px;
}

.query-passage {
  margin-top: 14px;
  padding: 18px;
  border: 1px solid var(--gray-150);
  border-radius: 8px;
  background: var(--bg-container);
}

.query-source {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 8px;
  color: var(--color-text-secondary);
  font-size: 12px;
  overflow-wrap: anywhere;
}

.query-passage p,
.query-answer {
  margin: 10px 0 0;
  color: var(--color-text);
  font: inherit;
  line-height: 1.8;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}

.query-source-details {
  margin-top: 14px;
  color: var(--color-text-secondary);
  font-size: 12px;
}

.graph-recall-trail .query-answer {
  max-height: 320px;
  overflow: auto;
}
.query-source-details summary {
  cursor: pointer;
}
.query-source-details dl {
  display: grid;
  grid-template-columns: 80px minmax(0, 1fr);
  gap: 8px;
  margin: 12px 0 0;
}
.query-source-details dt,
.query-source-details dd {
  margin: 0;
  overflow-wrap: anywhere;
}
.query-answer {
  min-height: 100px;
  padding: 14px 0;
}

@media (max-width: 860px) {
  .query-controls {
    flex-wrap: wrap;
  }
  .query-controls > :deep(.ant-select) {
    flex: 1;
    width: auto;
  }
}

@media (max-width: 600px) {
  .knowledge-query__content {
    padding: 16px 0;
  }

  .query-controls {
    flex-direction: column;
    align-items: stretch;
  }

  .query-controls > :deep(.ant-select) {
    width: 100%;
  }

  .query-controls :deep(.ant-btn) {
    width: 100%;
  }
}
</style>