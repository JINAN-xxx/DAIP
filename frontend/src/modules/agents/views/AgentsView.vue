<!-- Adapted from original agent UI, MIT licensed. -->
<template>
  <main class="app-container agent-management-page">
    <WorkspaceToolbar class="agent-toolbar" title="智能助手">
      <template #actions>
        <div class="agent-toolbar-buttons">
          <WorkspaceDropdown v-if="canReviewPlaza && canApplyToPlaza" :trigger="['click']">
            <a-button>上架管理</a-button>
            <template #overlay>
              <a-menu>
                <a-menu-item key="review" @click="openApplications(true)"
                  ><AuditOutlined aria-hidden="true" />上架审批</a-menu-item
                >
                <a-menu-item key="mine" @click="openApplications(false)"
                  ><FileTextOutlined aria-hidden="true" />我的上架申请</a-menu-item
                >
              </a-menu>
            </template>
          </WorkspaceDropdown>
          <a-button v-else-if="canReviewPlaza" @click="openApplications(true)">上架审批</a-button>
          <a-button v-else-if="canApplyToPlaza" @click="openApplications(false)">
            上架申请
          </a-button>
          <a-button
            v-if="tab === 'mine' && canUseCapability('agents', 'create')"
            type="primary"
            aria-label="新建智能助手"
            @click="openEditor()"
            ><template #icon><PlusOutlined /></template>新建智能助手</a-button
          >
          <RefreshButton
            label="刷新智能助手"
            :loading="tab === 'mine' ? loading : plazaLoading"
            @click="refreshActive"
          />
        </div>
      </template>
    </WorkspaceToolbar>
    <a-alert
      v-if="publicationError"
      class="agent-publication-error"
      type="error"
      show-icon
      closable
      :message="publicationError"
      @close="publicationError = ''"
    />
    <a-tabs
      class="agent-tabs"
      :active-key="tab"
      :destroy-inactive-tab-pane="false"
      @update:active-key="switchTab"
    >
      <template #tabBarExtraContent>
        <a-input
          v-model:value="activeKeyword"
          class="agent-tab-search"
          :maxlength="100"
          allow-clear
          :placeholder="searchLabel"
          :aria-label="searchLabel"
          @press-enter="searchActive"
        >
          <template #prefix><SearchOutlined aria-hidden="true" /></template>
        </a-input>
      </template>
      <a-tab-pane key="plaza" tab="助手广场">
        <AssistantPlaza
          v-if="identity"
          :key="identity.id"
          ref="plazaPanel"
          class="agent-content"
          @loading="plazaLoading = $event"
          @unpublish="emergencyUnpublish"
        />
      </a-tab-pane>
      <a-tab-pane key="mine" tab="我的助手">
        <section class="agent-content" :aria-busy="loading">
          <div class="agent-controls">
            <div class="agent-filter-summary">
              <div class="agent-status-filters" role="group" aria-label="按启用状态筛选智能助手">
                <button
                  v-for="item in statusFilters"
                  :key="item.value"
                  type="button"
                  class="agent-status-filter"
                  :aria-label="item.label"
                  :aria-pressed="statusFilter === item.value"
                  @click="filterByStatus(item.value)"
                >
                  {{ item.label }}
                  <span>{{ statusCounts[item.value] ?? '—' }}</span>
                </button>
              </div>
              <span class="agent-total" aria-live="polite">共 {{ total }} 个</span>
            </div>
          </div>
          <WorkspaceState v-if="loading && !agents.length" kind="loading" />
          <WorkspaceState
            v-else-if="error && !agents.length"
            kind="error"
            :message="error"
            @retry="load"
          />
          <WorkspaceState
            v-else-if="!agents.length"
            kind="empty"
            :title="
              statusFilter !== 'all' || query.keyword.trim() ? '没有匹配的智能助手' : '暂无智能助手'
            "
            :message="
              statusFilter !== 'all' || query.keyword.trim()
                ? '调整启用状态或搜索关键词后重试'
                : '创建一个智能助手，配置模型、技能与知识库后即可开始使用'
            "
          />
          <template v-else>
            <a-alert v-if="error" class="agent-alert" type="warning" :message="error" show-icon />
            <ResourceCardGrid class="agent-grid">
              <ResourceCard
                v-for="agent in agents"
                :key="agent.agentId"
                class="agent-card"
                :title="agent.name"
                :status="agent.status === 'enabled' ? '已启用' : '未启用'"
                :tone="agent.status === 'enabled' ? 'positive' : 'neutral'"
                compact
              >
                <template #icon><RobotOutlined /></template>
                <p class="agent-card__description" :title="agent.description || '暂无描述'">
                  {{ agent.description || '暂无描述，添加一段说明，让团队了解智能助手的用途。' }}
                </p>
                <div class="agent-card__metadata">
                  <span><ThunderboltOutlined />{{ agent.skillSlugs.length }} 个技能</span>
                  <span><DatabaseOutlined />{{ agent.knowledgeBaseIds.length }} 个知识库</span>
                  <span v-if="agent.plazaVersion">已上架</span>
                </div>
                <template #footer-info>
                  <span :title="agent.updatedAt ? formatUpdatedAt(agent.updatedAt, true) : ''">
                    {{ agent.updatedAt ? `更新于 ${formatUpdatedAt(agent.updatedAt)}` : '已保存' }}
                  </span>
                </template>
                <template #actions>
                  <a-button
                    v-if="canUseCapability('agents', 'read')"
                    size="small"
                    type="text"
                    class="resource-card-primary"
                    :aria-label="canEdit(agent) ? '编辑智能助手' : '查看智能助手配置'"
                    @click="openEditor(agent)"
                    >{{ canEdit(agent) ? '编辑' : '查看' }}</a-button
                  >
                  <a-button
                    v-if="!canEdit(agent) && canUseCapability('agents', 'use')"
                    size="small"
                    type="text"
                    aria-label="使用"
                    @click="openAgentChat(agent)"
                    >使用</a-button
                  >
                  <WorkspaceMoreMenu
                    v-if="agentActions(agent).length"
                    :items="agentActions(agent)"
                    @command="agentCommand($event, agent)"
                  />
                </template>
              </ResourceCard>
              <button
                v-if="
                  canUseCapability('agents', 'create') &&
                  displayedQuery.status === 'all' &&
                  !displayedQuery.keyword.trim()
                "
                class="create-agent-card"
                type="button"
                @click="openEditor()"
              >
                <span class="create-agent-card__icon"><PlusOutlined /></span>
                <span>创建新的智能助手</span>
                <span class="create-agent-card__hint">配置专属助手，连接技能与知识库</span>
              </button>
            </ResourceCardGrid>
            <a-pagination
              v-if="total > query.pageSize"
              v-model:current="query.pageNum"
              :page-size="query.pageSize"
              :total="total"
              :show-size-changer="false"
              size="small"
              @change="load"
            />
          </template>
        </section>
      </a-tab-pane>
    </a-tabs>
    <AgentPreviewDrawer v-model="previewOpen" :agent="toolAgent" />
    <AgentApiDrawer v-model="apiOpen" :agent="toolAgent" />
    <PlazaPublishDialog
      :agent="publishingAgent"
      @close="publishingAgent = null"
      @published="publicationSaved"
    />
    <PlazaApplicationsDrawer
      :open="applicationsOpen && (reviewApplications ? canReviewPlaza : canReadApplications)"
      :review="reviewApplications"
      @close="applicationsOpen = false"
      @changed="publicationSaved"
    />
  </main>
</template>

<script setup lang="ts">
import WorkspaceDropdown from '../../../shared/components/WorkspaceDropdown.vue'
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { useTimeoutFn } from '@vueuse/core'
import { useRoute, useRouter } from 'vue-router'
import {
  Alert as AAlert,
  Button as AButton,
  Input as AInput,
  Menu as AMenu,
  MenuItem as AMenuItem,
  Pagination as APagination,
  Tabs as ATabs,
  TabPane as ATabPane
} from 'ant-design-vue'
import {
  ApiOutlined,
  AuditOutlined,
  BugOutlined,
  CloudUploadOutlined,
  DatabaseOutlined,
  FileTextOutlined,
  MessageOutlined,
  PauseCircleOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  RobotOutlined,
  SearchOutlined,
  SyncOutlined,
  ThunderboltOutlined,
  VerticalAlignBottomOutlined
} from '@ant-design/icons-vue'
import WorkspaceState from '../../../shared/components/WorkspaceState.vue'
import WorkspaceToolbar from '../../../shared/components/WorkspaceToolbar.vue'
import RefreshButton from '../../../shared/components/RefreshButton.vue'
import ResourceCard from '../../../shared/components/ResourceCard.vue'
import ResourceCardGrid from '../../../shared/components/ResourceCardGrid.vue'
import WorkspaceMoreMenu from '../../../shared/components/WorkspaceMoreMenu.vue'
import type { MenuAction } from '../../../shared/components/WorkspaceMoreMenu.vue'
import { errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import {
  disableAgent,
  enableAgent,
  getAgent,
  getAgentKnowledgePolicy,
  listAgents,
  unpublishAssistant
} from '../api/index.ts'
import type { Agent, PlazaAssistant } from '../api/index.ts'
import { identity, canUseCapability, canUseModule } from '../../identity/public.ts'
import AgentPreviewDrawer from '../components/AgentPreviewDrawer.vue'
import AgentApiDrawer from '../components/AgentApiDrawer.vue'
import AssistantPlaza from '../components/AssistantPlaza.vue'
import PlazaPublishDialog from '../components/PlazaPublishDialog.vue'
import PlazaApplicationsDrawer from '../components/PlazaApplicationsDrawer.vue'
import { useConfirmation } from '../../../shared/composables/useConfirmation.ts'
const agents = ref<Agent[]>([]),
  total = ref(0),
  loading = ref(false),
  error = ref('')
const query = reactive({ keyword: '', pageNum: 1, pageSize: 12 })
type StatusFilter = 'all' | Agent['status']
const statusFilters: { value: StatusFilter; label: string }[] = [
  { value: 'all', label: '全部' },
  { value: 'enabled', label: '已启用' },
  { value: 'disabled', label: '未启用' }
]
const statusFilter = ref<StatusFilter>('all')
const displayedQuery = reactive<{ status: StatusFilter; keyword: string }>({
  status: 'all',
  keyword: ''
})
let countedKeyword = ''
const statusCounts = reactive<Record<StatusFilter, number | null>>({
  all: null,
  enabled: null,
  disabled: null
})
const route = useRoute(),
  router = useRouter()
const tab = computed(() => (route.query.tab === 'mine' ? 'mine' : 'plaza'))
const plazaKeyword = ref('')
const activeKeyword = computed({
  get: () => (tab.value === 'mine' ? query.keyword : plazaKeyword.value),
  set: (value: string) => {
    if (tab.value === 'mine') {
      query.keyword = value
      mineSearch.start()
    } else {
      plazaKeyword.value = value
      plazaSearch.start()
    }
  }
})
const searchLabel = computed(() => (tab.value === 'mine' ? '搜索智能助手' : '搜索广场助手'))
const plazaLoading = ref(false)
const plazaPanel = ref<InstanceType<typeof AssistantPlaza> | null>(null)
const mineSearch = useTimeoutFn(searchMine, 250, { immediate: false })
const plazaSearch = useTimeoutFn(searchPlaza, 250, { immediate: false })
let mineLoaded = false
const { confirm } = useConfirmation()
const plazaScope = new RequestScope()
const publicationError = ref('')
const publishingAgent = ref<Agent | null>(null)
const canApplyToPlaza = computed(() => canUseCapability('agents', 'plaza_publish'))
const canReviewPlaza = computed(() => canUseCapability('agents', 'plaza_review'))
const canReadApplications = computed(() => canUseCapability('agents', 'read'))
const applicationsOpen = ref(false)
const reviewApplications = ref(false)
function openApplications(review: boolean): void {
  if (!(review ? canReviewPlaza.value : canReadApplications.value)) return
  reviewApplications.value = review
  applicationsOpen.value = true
}
function switchTab(value: string | number): void {
  void router.replace({ query: { ...route.query, tab: value === 'mine' ? 'mine' : undefined } })
}
function refreshActive(): void {
  const pendingSearch = tab.value === 'plaza' ? plazaSearch : mineSearch
  if (pendingSearch.isPending.value) {
    searchActive()
    return
  }
  if (tab.value === 'plaza') plazaPanel.value?.refresh()
  else void load()
}
const previewOpen = ref(false),
  apiOpen = ref(false),
  toolAgent = ref<Agent | null>(null),
  statusChangingId = ref('')
const listScope = new RequestScope(),
  toolScope = new RequestScope(),
  statusScope = new RequestScope()
function canEdit(agent: Agent): boolean {
  return canUseCapability('agents', 'update') && identity.value?.id === agent.ownerId
}
function canToggleAgent(agent: Agent): boolean {
  return canUseCapability('agents', 'publish') && identity.value?.id === agent.ownerId
}
function canManagePublication(agent: Agent): boolean {
  return canApplyToPlaza.value && identity.value?.id === agent.ownerId
}
function formatUpdatedAt(value: string, full = false): string {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '—'
  return full
    ? date.toLocaleString('zh-CN', { hour12: false })
    : date.toLocaleDateString('zh-CN', { month: 'long', day: 'numeric' })
}
function agentActions(agent: Agent): MenuAction[] {
  return [
    ...(canEdit(agent) && canUseCapability('agents', 'use')
      ? [{ command: 'chat', label: '使用', icon: MessageOutlined }]
      : []),
    ...(canToggleAgent(agent)
      ? [
          {
            command: 'toggle-status',
            label: agent.status === 'enabled' ? '停用' : '启用',
            icon: agent.status === 'enabled' ? PauseCircleOutlined : PlayCircleOutlined,
            disabledReason: statusChangingId.value ? '正在更新状态' : ''
          }
        ]
      : []),
    ...(canManagePublication(agent)
      ? [
          ...(agent.status === 'enabled'
            ? [
                {
                  command: 'plaza-publish',
                  label: agent.plazaVersion ? '申请更新' : '申请上架',
                  icon: agent.plazaVersion ? SyncOutlined : CloudUploadOutlined
                }
              ]
            : [])
        ]
      : []),
    ...(agent.plazaVersion && identity.value?.id === agent.ownerId
      ? [{ command: 'plaza-unpublish', label: '下架广场', icon: VerticalAlignBottomOutlined }]
      : []),
    ...(canUseCapability('agents', 'debug')
      ? [{ command: 'preview', label: '调试', icon: BugOutlined }]
      : []),
    ...(canUseModule('developer') && agent.status === 'enabled'
      ? [{ command: 'api', label: 'API', icon: ApiOutlined }]
      : [])
  ]
}
function agentCommand(command: string, agent: Agent): void {
  if (command === 'chat' && canUseCapability('agents', 'use')) openAgentChat(agent)
  else if (command === 'toggle-status') void toggleAgentStatus(agent)
  else if (command === 'preview') void openAgentTool(agent, 'preview')
  else if (command === 'api' && agent.status === 'enabled') void openAgentTool(agent, 'api')
  else if (command === 'plaza-unpublish' && identity.value?.id === agent.ownerId) {
    void removePublication(agent)
  } else if (canManagePublication(agent)) {
    if (command === 'plaza-publish' && agent.status === 'enabled') publishingAgent.value = agent
  }
}
async function toggleAgentStatus(agent: Agent): Promise<void> {
  if (!canToggleAgent(agent) || statusChangingId.value) return
  const context = statusScope.replace()
  const disabling = agent.status === 'enabled'
  statusChangingId.value = agent.agentId
  try {
    if (disabling && !(await confirm('停用后将暂停新的正式对话和 API 调用。继续停用？'))) return
    if (!disabling && agent.knowledgeBaseIds.length)
      await getAgentKnowledgePolicy(agent.knowledgeBaseIds, context.signal)
    if (!context.isCurrent() || !canToggleAgent(agent)) return
    const change = disabling ? disableAgent : enableAgent
    await change(agent.agentId, agent.version, context.signal)
    if (context.isCurrent()) await load()
  } catch (reason) {
    if (context.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  } finally {
    if (context.isCurrent()) statusChangingId.value = ''
  }
}
function emergencyUnpublish(assistant: PlazaAssistant): void {
  if (identity.value?.is_admin) void removePublication(assistant, true)
}
async function publicationSaved(): Promise<void> {
  publishingAgent.value = null
  publicationError.value = ''
  plazaPanel.value?.refresh()
  mineLoaded = false
  if (tab.value === 'mine') await load()
}
function removePublication(
  agent: Pick<PlazaAssistant, 'agentId' | 'name' | 'plazaVersion'>,
  emergency = false
): Promise<void> | undefined {
  const version = agent.plazaVersion
  if (version == null) return
  return changePublication(agent.name, emergency ? '紧急下架' : '下架广场', (signal) =>
    unpublishAssistant(agent.agentId, version, signal)
  )
}
async function changePublication(
  name: string,
  action: '下架广场' | '紧急下架',
  submit: (signal: AbortSignal) => Promise<unknown>
): Promise<void> {
  const context = plazaScope.replace()
  const effect = '用户将无法发送新消息，历史对话仍可查看。'
  if (!(await confirm(`是否对「${name}」执行${action}？${effect}`)) || !context.isCurrent()) return
  publicationError.value = ''
  try {
    await submit(context.signal)
    if (context.isCurrent()) await publicationSaved()
  } catch (reason) {
    if (context.isCurrent() && !isAborted(reason)) publicationError.value = errorMessage(reason)
  }
}
async function load(): Promise<void> {
  toolScope.replace()
  const context = listScope.replace()
  const filter = statusFilter.value
  const requestedQuery = {
    ...query,
    ...(filter === 'all' ? {} : { status: filter })
  }
  loading.value = true
  error.value = ''
  if (countedKeyword !== requestedQuery.keyword) {
    for (const item of statusFilters) statusCounts[item.value] = null
    countedKeyword = requestedQuery.keyword
  }
  try {
    const page = await listAgents(requestedQuery, context.signal)
    if (!context.isCurrent()) return
    agents.value = page.rows
    total.value = page.total
    displayedQuery.status = filter
    displayedQuery.keyword = requestedQuery.keyword
    statusCounts[filter] = page.total
    mineLoaded = true
    if (!page.rows.length && query.pageNum > 1) {
      query.pageNum -= 1
      await load()
      return
    }
    if (filter === 'all' && page.rows.length === page.total) {
      statusCounts.enabled = page.rows.filter((agent) => agent.status === 'enabled').length
      statusCounts.disabled = page.total - statusCounts.enabled
    } else {
      const otherFilters = statusFilters.filter((item) => item.value !== filter)
      void Promise.allSettled(
        otherFilters.map(async (item) => {
          const result = await listAgents(
            {
              keyword: requestedQuery.keyword,
              pageNum: 1,
              pageSize: 1,
              ...(item.value === 'all' ? {} : { status: item.value })
            },
            context.signal
          )
          return { filter: item.value, total: result.total }
        })
      ).then((results) => {
        if (!context.isCurrent()) return
        for (const result of results)
          if (result.status === 'fulfilled') statusCounts[result.value.filter] = result.value.total
      })
    }
  } catch (reason) {
    if (context.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  } finally {
    if (context.isCurrent()) loading.value = false
  }
}
function filterByStatus(value: StatusFilter): void {
  if (statusFilter.value === value) return
  statusFilter.value = value
  searchMine()
}
function searchMine(): void {
  mineSearch.stop()
  query.pageNum = 1
  void load()
}
function searchPlaza(): void {
  plazaSearch.stop()
  plazaPanel.value?.applySearch(plazaKeyword.value)
}
function searchActive(): void {
  if (tab.value === 'mine') searchMine()
  else searchPlaza()
}
function openAgentChat(agent: Agent): void {
  void router.push('/agents/' + encodeURIComponent(agent.agentId) + '/chat')
}
function openEditor(agent?: Agent): void {
  if (!canUseCapability('agents', 'read')) {
    if (agent && canUseCapability('agents', 'use'))
      void router.push(`/agents/${encodeURIComponent(agent.agentId)}/chat`)
    return
  }
  if (!agent && !canUseCapability('agents', 'create')) return
  toolScope.replace()
  void router.push(agent ? `/agents/${encodeURIComponent(agent.agentId)}` : '/agents/new')
}
async function openAgentTool(agent: Agent, tool: 'preview' | 'api'): Promise<void> {
  const context = toolScope.replace()
  error.value = ''
  try {
    const item = await getAgent(agent.agentId, context.signal)
    if (context.isCurrent()) {
      toolAgent.value = item
      if (tool === 'api') apiOpen.value = true
      else previewOpen.value = true
    }
  } catch (reason) {
    if (context.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
  }
}
watch(
  () => route.query.action,
  (action) => {
    if (action !== 'create') return
    const query = { ...route.query }
    delete query.action
    void router.replace({ path: '/agents/new', query })
  },
  { immediate: true }
)
watch(
  [tab, () => identity.value?.id],
  ([view, id], previous) => {
    if (previous?.[1] !== id) {
      mineSearch.stop()
      plazaSearch.stop()
      listScope.replace()
      toolScope.replace()
      mineLoaded = false
      loading.value = false
      error.value = ''
      agents.value = []
      total.value = 0
      for (const item of statusFilters) statusCounts[item.value] = null
      previewOpen.value = false
      apiOpen.value = false
      toolAgent.value = null
      plazaKeyword.value = ''
      plazaLoading.value = false
      plazaScope.replace()
      statusScope.replace()
      statusChangingId.value = ''
      publicationError.value = ''
      publishingAgent.value = null
      applicationsOpen.value = false
    }
    if (!id) return
    if (view === 'mine' && !mineLoaded && !loading.value) void load()
  },
  { immediate: true }
)
watch(
  [() => route.query.applications, canReviewPlaza, canReadApplications],
  ([mode, review, read]) => {
    if ((mode === 'review' && review) || (mode === 'mine' && read)) {
      openApplications(mode === 'review')
      void router.replace({ query: { ...route.query, applications: undefined } })
    }
  },
  { immediate: true }
)

onBeforeUnmount(() => {
  listScope.dispose()
  toolScope.dispose()
  plazaScope.dispose()
  statusScope.dispose()
  toolAgent.value = null
})
</script>

<style scoped lang="scss">
.agent-management-page {
  display: flex;
  height: 100%;
  min-width: 0;
  min-height: 0;
  flex-direction: column;
  color: var(--color-text);
  background: var(--bg-page);
  font-family: var(--workspace-font-family);
}
.agent-toolbar {
  padding: 26px 28px 20px;
  min-height: 82px;
}
.agent-toolbar-buttons {
  display: flex;
  flex-shrink: 0;
  align-items: center;
  gap: var(--workspace-space-2);
}
.agent-publication-error {
  margin: 0 28px 12px;
}
.agent-toolbar :deep(.workspace-toolbar__title) {
  font-size: 24px;
  font-weight: 600;
}
.agent-content {
  height: 100%;
  overflow: auto;
  scrollbar-gutter: stable;
  padding: 0 28px 28px;
}
.agent-tabs {
  flex: 1;
  min-height: 0;
}
.agent-tabs :deep(.ant-tabs-nav) {
  margin-inline: 28px;
}
.agent-tabs :deep(.ant-tabs-extra-content) {
  padding-inline-start: 16px;
  padding-bottom: 12px;
}
.agent-tab-search.ant-input-affix-wrapper {
  width: 276px;
  height: 36px;
  border-radius: 7px;
  font-size: 13px;
}
.agent-tabs :deep(.ant-tabs-content-holder),
.agent-tabs :deep(.ant-tabs-content) {
  min-height: 0;
  height: 100%;
}
.agent-tabs :deep(.ant-tabs-tabpane) {
  min-width: 0;
  height: 100%;
}
.agent-controls {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 20px;
  flex-wrap: wrap;
}
.agent-filter-summary {
  display: flex;
  min-width: 0;
  align-items: center;
  flex-wrap: wrap;
  gap: 14px;
}
.agent-status-filters {
  display: grid;
  grid-template-columns: 76px 90px 90px;
  gap: 3px;
  padding: 3px;
  border-radius: 10px;
  background: var(--gray-100);
}
.agent-status-filter {
  display: inline-flex;
  white-space: nowrap;
  min-width: 0;
  min-height: 30px;
  align-items: center;
  gap: 6px;
  justify-content: center;
  padding: 4px 9px;
  border: 0;
  border-radius: 7px;
  background: transparent;
  color: var(--gray-700);
  font: inherit;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
}
.agent-status-filter > span {
  min-width: 2ch;
  text-align: center;
  color: var(--color-text-tertiary);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.agent-status-filter[aria-pressed='true'] {
  background: var(--bg-container);
  color: var(--color-text);
  box-shadow: 0 1px 4px rgb(36 39 51 / 8%);
}
.agent-status-filter[aria-pressed='true'] > span {
  color: var(--main-color);
}
.agent-status-filter:focus-visible,
.create-agent-card:focus-visible {
  outline: 2px solid var(--main-color);
  outline-offset: 3px;
}
.agent-total {
  min-width: 8ch;
  white-space: nowrap;
  color: var(--color-text-secondary);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}
.agent-content :deep(.agent-grid) {
  gap: 14px;
}
.agent-card {
  min-height: 160px;
  padding: 12px 14px 10px;
  border-color: var(--workspace-border);
  border-radius: var(--workspace-radius-panel);
}
.agent-card :deep(.resource-card__header) {
  gap: 10px;
}
.agent-card :deep(.resource-card__title) {
  flex: 1;
  font-size: 15px;
}
.agent-card :deep(.resource-card__status) {
  padding: 0 7px;
  border-radius: 6px;
  font-size: 11px;
  line-height: 21px;
}
.agent-card :deep(.resource-card__status::before) {
  display: none;
}
.agent-card :deep(.resource-card__status.is-positive) {
  background: #eff8f3;
  color: #287a53;
}
.agent-card :deep(.resource-card__body) {
  min-height: 0;
  margin: 7px 0;
}
.agent-card :deep(.resource-card__footer) {
  min-height: 32px;
  gap: 5px;
  padding-top: 2px;
  border-top: 0;
}
.agent-card :deep(.resource-card__footer-info) {
  color: var(--color-text-tertiary);
  font-size: 11px;
}
.agent-card :deep(.resource-card__actions) {
  gap: 2px;
}
.agent-card :deep(.resource-card-primary) {
  height: 27px;
  padding: 0 8px;
  border-radius: 7px;
  background: var(--main-50);
  font-size: 12px;
}
.agent-card :deep(.workspace-more-menu) {
  width: 22px;
  height: 27px;
  color: var(--color-text-tertiary);
}
.agent-card__description {
  display: -webkit-box;
  min-height: 40px;
  margin: 0 0 5px;
  overflow: hidden;
  overflow-wrap: anywhere;
  color: var(--color-text-secondary);
  font-size: 13px;
  line-height: 20px;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}
.agent-card__metadata {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 10px;
  color: var(--color-text-secondary);
  font-size: 12px;
}
.agent-card__metadata > span {
  display: inline-flex;
  align-items: center;
  gap: 5px;
}
.create-agent-card {
  display: flex;
  min-height: 160px;
  align-items: center;
  justify-content: center;
  gap: 9px;
  flex-direction: column;
  padding: 16px;
  border: 1px dashed var(--gray-300);
  border-radius: 14px;
  background: transparent;
  color: var(--gray-800);
  font: inherit;
  cursor: pointer;
}
.create-agent-card__icon {
  display: grid;
  width: 40px;
  height: 40px;
  margin-bottom: 3px;
  place-items: center;
  border-radius: 50%;
  background: var(--main-50);
  color: var(--main-700);
  font-size: 18px;
}
.create-agent-card__hint {
  color: var(--color-text-tertiary);
  font-size: 12px;
}
.create-agent-card:hover {
  border-color: var(--main-300);
  color: var(--main-700);
  background: var(--main-30);
}
.agent-pending {
  margin: 8px 0 0;
  color: var(--color-warning-700);
  font-size: 12px;
}
.agent-alert {
  margin-bottom: 14px;
}
:deep(.ant-pagination) {
  display: flex;
  justify-content: flex-end;
  margin-top: 18px;
}
@container resource-cards (min-width: 1200px) {
  .agent-content :deep(.agent-grid) {
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }
}
@container resource-cards (min-width: 921px) and (max-width: 1199px) {
  .agent-content :deep(.agent-grid) {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}
@container resource-cards (min-width: 601px) and (max-width: 920px) {
  .agent-content :deep(.agent-grid) {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@container resource-cards (max-width: 600px) {
  .agent-content :deep(.agent-grid) {
    grid-template-columns: minmax(0, 1fr);
    gap: 14px;
  }
}
@media (max-width: 767px) {
  .agent-toolbar {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 12px;
  }
  .agent-toolbar :deep(.workspace-toolbar__actions) {
    display: contents;
  }
  .agent-toolbar-buttons {
    justify-content: flex-end;
    flex-wrap: wrap;
  }
  .agent-tabs :deep(.ant-tabs-nav) {
    flex-wrap: wrap;
  }
  .agent-tabs :deep(.ant-tabs-nav::before) {
    display: none;
  }
  .agent-tabs :deep(.ant-tabs-nav-wrap) {
    border-bottom: 1px solid var(--gray-150);
  }
  .agent-tabs :deep(.ant-tabs-extra-content) {
    width: 100%;
    padding: 14px 0 0;
  }
  .agent-tab-search.ant-input-affix-wrapper {
    width: 100%;
  }
}
@media (max-width: 640px) {
  .agent-publication-error {
    margin-inline: 16px;
  }
  .agent-toolbar {
    padding: 20px 16px 16px;
    min-height: 72px;
  }
  .agent-tabs :deep(.ant-tabs-nav) {
    margin-inline: 16px;
  }
  .agent-content {
    padding: 0 16px 24px;
  }
  .agent-filter-summary {
    width: 100%;
    justify-content: space-between;
    gap: 8px;
  }
  .agent-status-filter {
    padding-right: 9px;
    padding-left: 9px;
  }
}
</style>
