<template>
  <section class="api-docs-page">
    <WorkspaceToolbar title="API 说明">
      <template #actions>
        <a-button :href="docsUrl" target="_blank">在线调试</a-button>
        <a-button @click="$emit('close')">返回开发接入</a-button>
      </template>
    </WorkspaceToolbar>
    <div class="api-docs-layout">
      <nav class="api-docs-nav" aria-label="API 文档目录">
        <a-radio-group
          v-model:value="group"
          class="api-docs-nav__groups"
          aria-label="API 分组"
          button-style="solid"
        >
          <a-radio-button value="resources">资源 API</a-radio-button>
          <a-radio-button value="inference">推理 API</a-radio-button>
        </a-radio-group>
        <div class="api-docs-nav__sections">
          <ApiDocsNavigation
            :nodes="navigation"
            :selected-id="selectedId"
            :expanded-ids="expandedIds"
            @select="selectSection"
            @toggle="toggleFolder"
          />
        </div>
      </nav>
      <div ref="content" class="api-docs-content">
        <section id="api-overview" class="api-docs-intro api-doc-anchor">
          <h2>{{ group === 'resources' ? '资源 API' : '推理 API' }} 接入</h2>
          <p v-if="group === 'resources'">文件、知识库和个人技能接口使用 Bearer 访问密钥。</p>
          <p v-else>使用 Bearer 访问密钥调用模型、智能体及已授权的 MCP 工具。</p>
          <div class="api-doc-code">
            <div class="api-doc-code__title">
              <span>当前调用地址</span><button @click="copy(apiBase)">复制地址</button>
            </div>
            <pre>{{ apiBase }}</pre>
          </div>
        </section>
        <section id="api-auth" class="api-doc-section">
          <h2>鉴权与授权</h2>
          <p class="api-doc-description">
            发送 Authorization: Bearer $API_KEY。Console Cookie 不作为资源或推理鉴权。Key Scope
            与签发时选定的对象共同生效。资源访问还须满足当前应用授权和资源 ACL。
          </p>
          <p class="api-doc-description">
            密钥按模型、智能体和资源动作分别授权。智能体和知识检索的内部模型调用按实际用量计费，资源操作独立按请求频率限制。
          </p>
        </section>
        <section id="api-protocol" class="api-doc-section">
          <h2>{{ group === 'resources' ? '版本、幂等与操作' : '推理错误与重试' }}</h2>
          <p v-if="group === 'resources'" class="api-doc-description">
            资源操作可省略 Idempotency-Key，每次按新提交处理，不保证跨请求去重。需要可靠重试时，
            为同一业务操作生成一次 UUID 并在重试时复用；相同应用、操作和键的内容不同返回 409。
            请求身份永久保留，响应快照保留 24 小时，过期重放返回 409 和当前允许的原结果引用；
            operation GET 可长期读取，仍复核当前 Scope 与 ACL。
          </p>
          <p v-if="group === 'resources'" class="api-doc-description">
            资源文件的元数据、内容下载和变更响应使用同一文件强版本 ETag，可原样用于 If-Match；缺少为
            428，陈旧为 412。 技能不可变原包下载的 ETag 是内容 SHA256，不能用作技能状态版本。202
            表示已接纳，按 Location 查询 operation，建议至少间隔一秒。cancel_requested
            只表示取消意图，partially_succeeded 仍须检查失败项。
          </p>
          <p v-if="group === 'resources'" class="api-doc-description">
            列表使用 items / next_cursor / has_more，默认 20、最多 100。资源错误为 error.code /
            message / details / request_id，响应带 X-Request-ID；429 按 Retry-After 等待。下载支持单
            Range 与 Content-Range。X-Request-ID 仅用于追踪，资源 id
            用于后续访问，均不能代替重试键。
          </p>
          <p v-if="group === 'resources'" class="api-doc-description">
            异步结果以 operation 或运行的终态为准。资源 API 接纳的知识任务继续使用所属 Key
            查询返回的 operation 地址，控制台 Cookie 和原生任务 ID 不能替代该入口。
          </p>
          <p v-else class="api-doc-description">
            模型和智能体接口的错误响应包含 <code>error.code</code> 与 <code>error.message</code>。
            上游拒绝参数时返回 <code>provider_invalid_request</code>，请按模型能力调整参数。 MCP
            方法错误使用 JSON-RPC <code>error</code>，请同时检查 HTTP 状态和响应正文。
          </p>
          <p class="api-doc-description">
            运行错误 execution_conflict / execution_unavailable
            表示执行阶段的数据库问题，execution_failed
            表示模型调用前的内部准备异常，inference_failed
            表示模型调用开始后未正常完成。请结合具体消息和 运行／用量状态判断是否重试；用量为
            unknown 时保留预占，先核对原结果，避免直接重发模型请求。
          </p>
          <p class="api-doc-description">
            <code>provider_insufficient_balance</code> 表示模型服务商欠费或余额不足，
            <code>provider_quota_exhausted</code> 表示服务商额度已用尽。请联系管理员处理服务商账号，
            增加 DAIP 积分无法恢复上游额度。<code>provider_rate_limited</code>
            表示服务商限制请求，请降低调用频率或稍后重试。
          </p>
          <pre v-if="group === 'resources'">{{ resourceError }}</pre>
        </section>
        <section v-if="group === 'resources'" id="api-recipes" class="api-doc-section">
          <h2>资源接入顺序</h2>
          <p class="api-doc-description">
            先设置 API_KEY 和 FILE_PATH，无需手动生成请求 UUID。知识入库：上传文件 → 从响应取
            FILE_ID → 创建知识库（EMBED_MODEL_ID）→ 从响应取 BASE_ID → 文件入库 → 按 Location 轮询 →
            检索。每个操作下均提供对应 curl，原始文件须已授权给当前应用。
          </p>
          <p class="api-doc-description">
            知识文档下载返回原文件字节，请按文件保存；Content-Type 随原文件类型变化。
            删除知识库若返回 409 knowledge_referenced，先解除关联；确认影响后才使用
            confirm_references=true，默认请求不会跳过引用保护。
          </p>
          <p class="api-doc-description">
            个人技能：将 FILE_PATH 设为 SKILL.md 或 ZIP 上传 → 预检 file_id → 检查 action /
            expected_version → 使用 DRAFT_ID 确认 → 保存 id、current_revision_id 和
            resource_version。内容版本不可原地覆盖，启停用资源版本 ETag，修订引用使用 revision_id。
          </p>
          <pre>
export API_KEY='你的访问密钥'
export FILE_PATH='./notes.txt'
# If-Match 示例：export ETAG='"file-1"'</pre
          >
        </section>
        <section v-else id="api-recipes" class="api-doc-section">
          <h2>模型接入顺序</h2>
          <p class="api-doc-description">
            在「开发接入」签发带 <code>models:invoke</code> 的 Key，并选中允许直调的模型。 用
            <code>GET /v1/models</code> 查询该 Key 可用的模型，将返回的
            <code>data[].id</code> 设为示例中的 <code>MODEL_ID</code>。已知 ID 时可用
            <code>GET /v1/models/{model_id}</code> 查询详情。
          </p>
          <p class="api-doc-description">
            对话生成使用 <code>/v1/chat/completions</code>，向量生成使用
            <code>/v1/embeddings</code>，文本重排使用 <code>/v1/rerank</code>。 每个接口的字段和
            curl 示例见目录中的「模型调用」。也可以通过
            <code>/v1/responses</code> 发起单次推理或回传工具结果。
          </p>
        </section>
        <section v-if="group === 'inference'" id="api-streaming" class="api-doc-section">
          <h2>流式调用</h2>
          <p class="api-doc-description">
            Chat Completions 的增量在 <code>choices[].delta</code>，成功结束时发送
            <code>data: [DONE]</code>。Responses 使用
            <code>response.output_text.delta</code> 等命名事件，成功结束时发送
            <code>response.completed</code>。模型直调可用 <code>max_completion_tokens</code> 或
            <code>max_tokens</code> 设置输出上限，实际值以模型配置为上限。 设置
            <code>stream_options.include_usage</code> 后，结束前会收到一条用量帧。
          </p>
          <p class="api-doc-description">
            视觉模型可在 <code>messages[].content</code> 中接收文本和图片，图片支持 HTTPS URL 或
            Base64。 <code>response_format.type=json_object</code> 请求 JSON 对象。模型返回
            <code>tool_calls</code> 时，由客户端执行工具，并用 <code>tool_call_id</code> 回传结果。
            <code>thinking_budget</code> 由所选上游模型支持情况决定。
          </p>
          <p class="api-doc-description">
            Responses 多轮调用通过 <code>input</code> 回传历史。函数执行后添加
            <code>function_call_output</code>，沿用原 <code>call_id</code>。两种模型直调接口均可使用
            <code>store: false</code>。
          </p>
          <p class="api-doc-description">
            智能体调用须提供 Idempotency-Key 或
            client_request_id（UUID）。同一回合重试沿用原请求体和 UUID。续聊时沿用 user 和
            conversation_id，为新回合生成新 UUID。默认在同一连接返回回答，等待知识准备超过 30 秒返回
            504。
          </p>
          <p class="api-doc-description">
            智能助手可按需查询北京时间或执行已授权的技能脚本。应用所属账号缺少脚本执行权限时，助手仍可返回
            HTTP 200 和文字答复。未调用脚本时，JSON 和 SSE 结束帧均省略
            <code>skill_execution</code> 和 <code>output_files</code>。需要文件时，请从
            <code>output_files</code> 取得文件编号，用原密钥、请求编号和相同的
            <code>user</code> 下载。工具后的模型调用计入本轮 <code>usage</code>。
          </p>
          <p class="api-doc-description">
            发送 Prefer: respond-async 可在需要知识准备时收到 202。使用同一 Key 按 polling_url
            轮询。run.status 为 completed 时从 run.text 读取完整回答。需要标准 JSON 或 SSE
            时，移除该请求头并重发原请求。
          </p>
          <p class="api-doc-description">
            知识准备期间断线，已接纳的准备可继续。生成期间断线，已有登记成果文件的回合继续执行，否则请求取消。
            用原密钥、相同的 <code>user</code> 和请求 UUID
            查询状态。回合完成后原样重试可取回原文件，
            不重复执行脚本或扣费。主动停止仍会请求取消在途回合。失败或取消后，请先核实业务结果再发起新回合。
          </p>
          <p class="api-doc-description">
            <code>stream_options.include_progress</code> 开启 <code>progress</code> 事件，
            报告知识准备、生成和沙盒执行状态。提前开始 SSE 后，准备等待超时会通过流内错误返回。
            <code>stream_options.include_usage</code> 在 <code>[DONE]</code> 前发送已确认的 Token
            用量， 该帧的 <code>choices</code> 为空，供应商未确认的用量字段为 <code>null</code>。
          </p>
        </section>
        <WorkspaceState v-if="loading" kind="loading" />
        <WorkspaceState v-else-if="error" kind="error" :message="error" @retry="load" />
        <section
          v-for="item in documents"
          v-else
          :id="`api-${item.id}`"
          :key="item.id"
          class="api-doc-section"
        >
          <div class="api-doc-section__header">
            <span class="method" :class="`method--${item.method.toLowerCase()}`">{{
              item.method
            }}</span
            ><code>{{ item.path }}</code>
          </div>
          <h2>{{ item.title }}</h2>
          <p class="api-doc-description">{{ item.description }}</p>
          <p v-if="item.scopes.length" class="api-doc-description">
            密钥权限 {{ item.scopes.join('、')
            }}<span v-if="item.scopeMode">，按原生操作类型要求：{{ item.scopeMode }}</span>
          </p>
          <h3 v-if="item.fields.length" class="api-doc-subtitle">请求字段</h3>
          <table v-if="item.fields.length" class="api-doc-fields">
            <thead>
              <tr>
                <th>字段</th>
                <th>类型</th>
                <th>必填</th>
                <th>说明</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="field in item.fields" :key="field.name">
                <td>
                  <code>{{ field.name }}</code>
                </td>
                <td>{{ field.type }}</td>
                <td>{{ field.required ? '是' : '否' }}</td>
                <td>{{ field.description }}</td>
              </tr>
            </tbody>
          </table>
          <template v-for="response in item.responseFields" :key="response.status">
            <h3 class="api-doc-subtitle">{{ response.status }} 响应字段</h3>
            <table class="api-doc-fields">
              <thead>
                <tr>
                  <th>字段</th>
                  <th>类型</th>
                  <th>说明</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="field in response.fields" :key="field.name">
                  <td>
                    <code>{{ field.name }}</code>
                  </td>
                  <td>{{ field.type }}</td>
                  <td>{{ field.description }}</td>
                </tr>
              </tbody>
            </table>
          </template>
          <div class="api-doc-code">
            <div class="api-doc-code__title">
              <span>curl</span><button @click="copy(renderCode(item.curlExample))">复制示例</button>
            </div>
            <pre>{{ renderCode(item.curlExample) }}</pre>
          </div>
          <details
            v-for="example in item.responseExamples"
            :key="example.status + example.format + example.summary"
            class="api-doc-example"
          >
            <summary>
              {{ example.status }} 返回示例 · {{ example.format }}
              <span v-if="example.summary">（{{ example.summary }}）</span>
            </summary>
            <pre>{{ example.text }}</pre>
          </details>
          <h3 class="api-doc-subtitle">响应状态与头</h3>
          <pre>{{ item.responses }}</pre>
        </section>
      </div>
    </div>
  </section>
</template>
<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  Button as AButton,
  RadioGroup as ARadioGroup,
  RadioButton as ARadioButton
} from 'ant-design-vue'
import { feedback as message } from '../../../shared/feedback.ts'
import WorkspaceToolbar from '../../../shared/components/WorkspaceToolbar.vue'
import WorkspaceState from '../../../shared/components/WorkspaceState.vue'
import { errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import { copyText, parseApiDocAnchor } from '../apiDocs.ts'
import { loadApiDocuments } from '../api/index.ts'
import type { ApiDocument } from '../apiDocs.ts'
import { apiDocAncestorIds, buildApiDocNavigation } from '../apiDocsNavigation.ts'
import ApiDocsNavigation from './ApiDocsNavigation.vue'
defineEmits<{ close: [] }>()
const route = useRoute(),
  router = useRouter()
const group = computed<'resources' | 'inference'>({
  get: () => (route.query.apiGroup === 'inference' ? 'inference' : 'resources'),
  set: (value) => {
    void router.replace({ query: { ...route.query, apiGroup: value }, hash: '' })
  }
})
const documents = ref<ApiDocument[]>([]),
  loading = ref(false),
  error = ref(''),
  selectedId = ref('api-overview'),
  expandedIds = ref<string[]>(['guide'])
const scope = new RequestScope()
const content = ref<HTMLElement | null>(null)
const apiBase = computed(
  () => `${window.location.origin}${group.value === 'resources' ? '/api/v1' : '/v1'}`
)
const docsUrl = computed(() => `/api/developer/docs/${group.value}`)
const navigation = computed(() => buildApiDocNavigation(documents.value, group.value))
const anchors = computed(() => [
  'api-overview',
  'api-auth',
  'api-protocol',
  'api-recipes',
  ...(group.value === 'inference' ? ['api-streaming'] : []),
  ...documents.value.map((item) => `api-${item.id}`)
])
watch([navigation, selectedId], () => {
  expandedIds.value = [
    ...new Set([...expandedIds.value, ...apiDocAncestorIds(navigation.value, selectedId.value)])
  ]
})
const resourceError = JSON.stringify(
  {
    error: {
      code: 'precondition_failed',
      message: '资源已变化',
      details: null,
      request_id: '服务端请求 UUID'
    }
  },
  null,
  2
)
function renderCode(code: string): string {
  return code.replaceAll('{{ORIGIN}}', window.location.origin)
}
function selectSection(anchor: string): void {
  selectedId.value = anchor
}
function toggleFolder(id: string, open: boolean): void {
  if (open && !expandedIds.value.includes(id)) expandedIds.value = [...expandedIds.value, id]
  else if (!open && expandedIds.value.includes(id))
    expandedIds.value = expandedIds.value.filter((value) => value !== id)
}
function syncSection(): void {
  selectedId.value = parseApiDocAnchor(window.location.hash, anchors.value)
}
async function copy(text: string): Promise<void> {
  if (await copyText(text)) void message.success('已复制')
  else void message.error('复制失败，请手动复制')
}
async function load(): Promise<void> {
  const ticket = scope.replace()
  loading.value = true
  error.value = ''
  documents.value = []
  try {
    const result = await loadApiDocuments(group.value, ticket.signal)
    if (ticket.isCurrent()) {
      documents.value = result
      syncSection()
    }
  } catch (reason) {
    if (ticket.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  } finally {
    if (ticket.isCurrent()) {
      loading.value = false
      await nextTick()
      if (ticket.isCurrent() && !error.value) {
        if (selectedId.value === 'api-overview') content.value?.scrollTo({ top: 0 })
        else document.getElementById(selectedId.value)?.scrollIntoView({ block: 'start' })
      }
    }
  }
}
watch(
  group,
  () => {
    expandedIds.value = group.value === 'inference' ? ['models'] : ['guide']
    void load()
  },
  { immediate: true }
)
onMounted(() => window.addEventListener('hashchange', syncSection))
onBeforeUnmount(() => {
  scope.dispose()
  window.removeEventListener('hashchange', syncSection)
})
</script>
<style scoped lang="scss">
.api-doc-example > summary {
  cursor: pointer;
  color: var(--color-text-secondary);
  padding: 6px 0;
}
.api-docs-page {
  display: flex;
  height: 100%;
  min-height: 0;
  flex-direction: column;
  color: var(--color-text);
  font-family: var(--workspace-font-family);
  font-size: var(--workspace-font-size-body);
  font-weight: var(--workspace-font-weight-regular);
  line-height: var(--workspace-line-height);
}
.api-docs-layout {
  display: grid;
  min-height: 0;
  flex: 1;
  grid-template-columns: 260px minmax(0, 1fr);
  gap: 20px;
  margin: 0 var(--workspace-space-6) var(--workspace-space-6);
}
.api-docs-nav {
  display: flex;
  min-height: 0;
  flex-direction: column;
  padding: 10px 8px 8px;
  border: 1px solid var(--gray-150);
  border-radius: 8px;
  background: var(--bg-container);
}
.api-docs-nav__groups {
  display: flex;
  flex-shrink: 0;
  margin: 0 2px 8px;
}
.api-docs-nav__groups :deep(.ant-radio-button-wrapper) {
  flex: 1 1 0;
  text-align: center;
}
.api-docs-nav__sections {
  min-height: 0;
  overflow-y: auto;
}
.api-docs-content {
  min-width: 0;
  overflow: auto;
  padding: 22px 32px 48px;
  border: 1px solid var(--gray-150);
  border-radius: 8px;
  background: var(--bg-container);
}
.api-docs-intro {
  max-width: 920px;
  padding-bottom: 18px;
  border-bottom: 1px solid var(--gray-150);
  color: var(--color-text-secondary);
  line-height: var(--workspace-line-height);
}
.api-docs-intro h2 {
  margin: 0 0 8px;
  color: var(--color-text);
  font-size: var(--workspace-font-size-section);
  line-height: var(--workspace-line-height);
  font-weight: var(--workspace-font-weight-medium);
}
.api-doc-anchor {
  scroll-margin-top: 16px;
}
.api-docs-intro p {
  margin: 0 0 8px;
}
.api-docs-content code {
  font-family: var(--workspace-font-mono);
  font-size: var(--workspace-font-size-helper);
}
.api-docs-content pre {
  font-family: var(--workspace-font-mono);
  font-size: var(--workspace-font-size-helper);
  font-weight: var(--workspace-font-weight-regular);
  margin: 8px 0 0;
  overflow: auto;
  padding: 12px 14px;
  border: 1px solid var(--gray-150);
  background: var(--gray-10);
  color: var(--color-text);
  line-height: var(--workspace-line-height);
  white-space: pre-wrap;
}
.api-doc-section {
  max-width: 920px;
  padding: 28px 0;
  border-bottom: 1px solid var(--gray-150);
  scroll-margin-top: 16px;
}
.api-doc-section__header {
  display: flex;
  align-items: center;
  gap: 10px;
  color: var(--color-text-secondary);
}
.api-doc-section h2 {
  margin: 12px 0 4px;
  font-size: var(--workspace-font-size-section);
  line-height: var(--workspace-line-height);
  font-weight: var(--workspace-font-weight-medium);
}
.api-doc-description {
  margin: 0 0 14px;
  color: var(--color-text-secondary);
  line-height: var(--workspace-line-height);
}
.api-doc-subtitle {
  margin: 18px 0 8px;
  font-size: var(--workspace-font-size-helper);
  font-weight: var(--workspace-font-weight-semibold);
}
.method {
  display: inline-flex;
  min-width: 48px;
  justify-content: center;
  padding: 3px 7px;
  border-radius: 3px;
  font-family: var(--workspace-font-mono);
  font-size: var(--workspace-font-size-caption);
  font-weight: var(--workspace-font-weight-semibold);
}
.method--get {
  background: var(--color-success-50);
  color: var(--color-success-700);
}
.method--post {
  background: var(--color-warning-50);
  color: var(--color-warning-900);
}
.stream-label {
  color: var(--color-success-700);
  font-size: var(--workspace-font-size-caption);
}
.api-doc-fields {
  width: 100%;
  border-collapse: collapse;
  font-family: inherit;
  font-size: var(--workspace-font-size-body);
  line-height: var(--workspace-line-height);
}
.api-doc-fields th,
.api-doc-fields td {
  padding: 9px 10px;
  border-bottom: 1px solid var(--gray-150);
  text-align: left;
  vertical-align: top;
}
.api-doc-fields th {
  background: var(--gray-10);
  color: var(--color-text-secondary);
  font-weight: var(--workspace-font-weight-medium);
}
.api-doc-code {
  margin-top: 16px;
}
.api-doc-code__title {
  display: flex;
  align-items: center;
  justify-content: space-between;
  color: var(--color-text-secondary);
  font-size: var(--workspace-font-size-caption);
}
.api-doc-code__title button {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 0;
  border: 0;
  background: transparent;
  color: var(--main-700);
  cursor: pointer;
}
@media (max-width: 760px) {
  .api-docs-layout {
    grid-template-columns: 1fr;
    grid-template-rows: minmax(0, auto) minmax(0, 1fr);
    gap: 12px;
    margin: 0 16px 16px;
  }
  .api-docs-nav {
    max-height: min(28dvh, 220px);
    border-right: 0;
    border-bottom: 1px solid var(--gray-150);
    padding: 8px;
  }
  .api-docs-content {
    padding: 18px 16px 36px;
  }
}
</style>
