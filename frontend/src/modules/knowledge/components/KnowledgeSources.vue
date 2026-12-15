<script setup lang="ts">
import { computed, onBeforeUnmount, reactive } from 'vue'
import { Alert as AAlert, Button as AButton, Modal as AModal, Spin as ASpin } from 'ant-design-vue'
import { MarkdownRender } from 'markstream-vue'
import 'markstream-vue/index.css'
import { copyMarkdownCode } from '../../../shared/markdownClipboard.ts'
import { errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import { saveBlob } from '../../files/public.ts'
import { downloadDocument, previewDocument } from '../api/index.ts'
import type { KnowledgeHit } from '../api/index.ts'
import { groupKnowledgeSources } from '../citations.ts'
import type { KnowledgeSourceDocument } from '../citations.ts'
import { formatSourceMarkdown } from '../sourceMarkdown.ts'
const props = defineProps<{ sources: KnowledgeHit[] }>()
const sourceDocuments = computed(() => groupKnowledgeSources(props.sources))
const openFragments = reactive(new Set<string>())
function toggleFragments(key: string, event: Event): void {
  if (event.currentTarget instanceof HTMLDetailsElement && event.currentTarget.open) {
    openFragments.add(key)
  } else {
    openFragments.delete(key)
  }
}
const preview = reactive({
  document: null as KnowledgeSourceDocument | null,
  text: '',
  loading: false,
  error: '',
  downloading: false
})
const previewSource = computed(() => preview.document?.source)
const scope = new RequestScope(),
  downloadScope = new RequestScope()
function close(): void {
  scope.replace()
  downloadScope.replace()
  preview.document = null
  preview.downloading = false
}
async function show(document: KnowledgeSourceDocument): Promise<void> {
  close()
  const hit = document.source
  Object.assign(preview, { document, text: '', loading: !hit.citation_only, error: '' })
  if (hit.citation_only) return
  const ticket = scope.current()
  try {
    const value = await previewDocument(hit.knowledge_base_id, hit.document_id, ticket.signal)
    if (ticket.isCurrent()) preview.text = value.text
  } catch (reason) {
    if (ticket.isCurrent() && !isAborted(reason)) preview.error = errorMessage(reason)
  } finally {
    if (ticket.isCurrent()) preview.loading = false
  }
}
async function download(): Promise<void> {
  const hit = previewSource.value
  if (!hit?.file_id || hit.citation_only || preview.downloading) return
  const ticket = downloadScope.replace()
  preview.downloading = true
  preview.error = ''
  try {
    const blob = await downloadDocument(hit.knowledge_base_id, hit.document_id, ticket.signal)
    if (ticket.isCurrent()) saveBlob(blob, hit.title)
  } catch (reason) {
    if (ticket.isCurrent() && !isAborted(reason)) preview.error = errorMessage(reason)
  } finally {
    if (ticket.isCurrent()) preview.downloading = false
  }
}
defineExpose({
  showCitation: async (number: number) => {
    const document = sourceDocuments.value.find((item) => item.number === number)
    if (document) await show(document)
  }
})
onBeforeUnmount(() => {
  scope.dispose()
  downloadScope.dispose()
})
</script>
<template>
  <details v-if="sourceDocuments.length" class="knowledge-sources">
    <summary>知识来源 · {{ sourceDocuments.length }}</summary>
    <ol class="knowledge-sources__documents">
      <li
        v-for="document in sourceDocuments"
        :key="document.key"
        class="knowledge-sources__document"
      >
        <a-button
          type="link"
          size="small"
          class="knowledge-sources__title"
          :aria-label="'查看来源：' + document.source.title"
          @click="show(document)"
          >[{{ document.number }}] {{ document.source.title }}</a-button
        >
        <details
          class="knowledge-sources__fragments"
          @toggle="toggleFragments(document.key, $event)"
        >
          <summary>命中 {{ document.hits.length }} 个片段</summary>
          <ol v-if="openFragments.has(document.key)">
            <li
              v-for="hit in document.hits"
              :key="hit.chunk_id"
              class="knowledge-sources__markdown"
            >
              <MarkdownRender
                :content="formatSourceMarkdown(hit.content)"
                html-policy="safe"
                :final="true"
                @copy="copyMarkdownCode"
              />
            </li>
          </ol>
        </details>
      </li>
    </ol>
  </details>
  <a-modal
    :open="!!preview.document"
    :title="previewSource?.title"
    centered
    width="min(900px, calc(100vw - 32px))"
    @cancel="close"
    ><a-spin :spinning="preview.loading"
      ><a-alert v-if="preview.error" type="error" :message="preview.error" show-icon />
      <div v-else-if="preview.document && !preview.loading" class="knowledge-sources__preview">
        <template v-if="previewSource?.citation_only">
          <section
            v-for="hit in preview.document.hits"
            :key="hit.chunk_id"
            class="knowledge-sources__markdown knowledge-sources__excerpt"
          >
            <MarkdownRender
              :content="formatSourceMarkdown(hit.content)"
              html-policy="safe"
              :final="true"
              @copy="copyMarkdownCode"
            />
          </section>
        </template>
        <div v-else class="knowledge-sources__markdown">
          <MarkdownRender
            :content="formatSourceMarkdown(preview.text)"
            html-policy="safe"
            :final="true"
            @copy="copyMarkdownCode"
          />
        </div>
      </div>
    </a-spin>
    ><template #footer
      ><a-button @click="close">关闭</a-button
      ><a-button
        v-if="previewSource && !previewSource.citation_only"
        :loading="preview.downloading"
        :disabled="preview.loading || !!preview.error"
        @click="download"
        >下载资料</a-button
      ></template
    ></a-modal
  >
</template>
<style scoped>
.knowledge-sources {
  margin-top: 12px;
  color: var(--color-text-secondary);
  font-size: 13px;
}
.knowledge-sources summary {
  cursor: pointer;
}
.knowledge-sources__documents {
  margin: 8px 0;
  padding-left: 0;
  list-style: none;
}
.knowledge-sources__document {
  margin-bottom: 10px;
}
.knowledge-sources__title {
  max-width: 100%;
  height: auto;
  padding: 0;
  white-space: normal;
  text-align: left;
  overflow-wrap: anywhere;
  vertical-align: top;
}
.knowledge-sources__fragments {
  margin-top: 3px;
  font-size: var(--workspace-font-size-caption);
}
.knowledge-sources__fragments > ol {
  display: grid;
  gap: 10px;
  max-height: 320px;
  margin: 8px 0 0;
  padding: 12px;
  overflow: auto;
  list-style: none;
  border: 1px solid var(--gray-150);
  border-radius: var(--workspace-radius-sm);
  background: var(--gray-10);
}
.knowledge-sources__preview {
  max-height: 65dvh;
  min-width: 0;
  overflow: auto;
  padding: 4px 8px 4px 0;
}
.knowledge-sources__markdown {
  min-width: 0;
  max-width: 100%;
  overflow-x: auto;
  overflow-wrap: anywhere;
  color: var(--color-text);
}
.knowledge-sources__markdown :deep(.markstream-vue) {
  --ms-font-sans: var(--workspace-font-family);
  --ms-font-mono: var(--workspace-font-mono);
  --ms-text-body: var(--workspace-font-size-body);
  --ms-leading-body: 1.7;
}
.knowledge-sources__markdown :deep(img) {
  max-width: 100%;
  height: auto;
}
.knowledge-sources__excerpt + .knowledge-sources__excerpt,
.knowledge-sources__fragments > ol > li + li {
  padding-top: 12px;
  border-top: 1px solid var(--gray-150);
}
.knowledge-sources__excerpt {
  padding-bottom: 12px;
}
</style>
