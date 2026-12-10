import { computed, onBeforeUnmount, reactive, ref } from 'vue'
import type { Ref } from 'vue'
import type { FormInstance } from 'ant-design-vue'
import { DeleteOutlined, ReloadOutlined } from '@ant-design/icons-vue'
import { canUseCapability } from '../../identity/public.ts'
import { monthlyPointsLimit } from '../../billing/public.ts'
import { getModels } from '../../models/public.ts'
import type { ChatModel } from '../../models/public.ts'
import { copyText } from '../../../shared/clipboard.ts'
import { feedback as message } from '../../../shared/feedback.ts'
import { ApiError, errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import type { MenuAction } from '../../../shared/components/WorkspaceMoreMenu.vue'
import {
  resourceActionLabels,
  resourceKindLabels,
  resourceCreationLabels
} from '../presentation.ts'
import {
  createDeveloperKey,
  defaultInferenceKeyLimits,
  deleteDeveloperKey,
  getResourceAccess,
  getScopeCatalog,
  keySelectionError,
  listAgentCandidates,
  listDeveloperKeys,
  resourceActionScope,
  resourceKinds,
  revokeDeveloperKey,
  rotateDeveloperKey
} from '../api/index.ts'
import { listMcpPublications } from '../api/mcp.ts'
import type { McpPublication } from '../api/mcp.ts'
import type {
  Application,
  BoundResource,
  DeveloperKey,
  IssuedKey,
  KeyResourceGrant,
  ResourceKind,
  ScopeCatalog
} from '../api/index.ts'

interface KeyControllerOptions {
  selectedApplication: Ref<Application | null>
  mutationScope: RequestScope
  saving: Ref<boolean>
  formError: Ref<string>
  confirm: (text: string) => Promise<boolean>
}

const defaultKeyForm = () => ({
  keyName: '',
  scopes: [] as string[],
  resourceRpmLimit: null as number | null,
  monthlyPointsLimit: '',
  modelIds: [] as string[],
  agentIds: [] as string[],
  mcpToolIds: [] as string[],
  resourceActions: [] as string[],
  createKinds: [] as ResourceKind[],
  expiresAt: null as string | null,
  rpmLimit: defaultInferenceKeyLimits.rpmLimit as number | null,
  tpmLimit: null as number | null,
  concurrencyLimit: defaultInferenceKeyLimits.concurrencyLimit as number | null
})
export function useApplicationKeys({
  selectedApplication,
  mutationScope,
  saving,
  formError,
  confirm
}: KeyControllerOptions) {
  const scopes = {
    catalog: new RequestScope(),
    keys: new RequestScope(),
    models: new RequestScope(),
    targets: new RequestScope()
  }
  const scopeCatalog = ref<ScopeCatalog | null>(null),
    catalogLoading = ref(false),
    catalogError = ref('')
  const keys = ref<DeveloperKey[]>([]),
    models = ref<ChatModel[]>([])
  const agents = ref<{ id: string; name: string }[]>([])
  const mcpTools = ref<McpPublication[]>([])
  const mcpError = ref('')
  const resources = ref<BoundResource[]>([])
  const agentError = ref(''),
    resourceError = ref('')
  const targetsLoading = ref(false)
  const keyLoading = ref(false),
    modelLoading = ref(false)
  const keyError = ref(''),
    modelError = ref('')
  const keyFormOpen = ref(false),
    issuedKeyOpen = ref(false)
  const keyFormRef = ref<FormInstance>()
  const keyForm = reactive(defaultKeyForm())
  let keyResourceRpmEdited = false
  const loadedAt = { keys: 0, models: 0 }
  const isFresh = (time: number) => Date.now() - time < 30_000
  const issuedKey = ref<IssuedKey | null>(null),
    pendingIssuedKey = ref<IssuedKey | null>(null)
  const canListKeys = true
  const canCreateKey = computed(() => canUseCapability('developer', 'key_create'))
  const keyActions = computed<MenuAction[]>(() => [
    ...(canRotateKeys.value
      ? [{ command: 'rotate', label: '轮换密钥', icon: ReloadOutlined }]
      : []),
    ...(canUseCapability('developer', 'key_revoke')
      ? [{ command: 'revoke', label: '撤销密钥', icon: DeleteOutlined, danger: true }]
      : []),
    ...(canUseCapability('developer', 'key_delete')
      ? [{ command: 'delete', label: '删除密钥', icon: DeleteOutlined, danger: true }]
      : [])
  ])
  const canRotateKeys = computed(
    () =>
      canUseCapability('developer', 'key_rotate') &&
      selectedApplication.value?.status === 'active' &&
      selectedApplication.value.platformEnabled !== false
  )
  const modelOptions = computed(() =>
    models.value
      .filter((model) => model.enabled)
      .map((model) => ({ label: `${model.name}（${model.model_type}）`, value: model.id }))
  )
  const agentOptions = computed(() =>
    agents.value.map(({ id, name }) => ({ value: id, label: name }))
  )
  const mcpOptions = computed(() =>
    mcpTools.value
      .filter((tool) => tool.available)
      .map((tool) => ({
        value: tool.id,
        label: tool.name + ' · ' + tool.serverName
      }))
  )
  const resourceScopesSelected = computed(() =>
    resourceKinds.some((kind) =>
      ['read', 'write', 'query'].some((action) =>
        keyForm.scopes.includes(resourceActionScope(kind, action as 'read' | 'write' | 'query'))
      )
    )
  )
  const createOptions = computed(() =>
    resourceKinds
      .filter(
        (kind) =>
          (scopeCatalog.value?.createResourceKinds ?? resourceKinds).includes(kind) &&
          keyForm.scopes.includes(resourceActionScope(kind, 'write'))
      )
      .map((kind) => ({ value: kind, label: resourceCreationLabels[kind] }))
  )
  const resourceOptions = computed(() =>
    resources.value
      .filter((resource) => resource.available)
      .flatMap((resource) =>
        resource.actions
          .filter(
            (action) =>
              resource.allowedActions.includes(action) &&
              keyForm.scopes.includes(resourceActionScope(resource.kind, action))
          )
          .map((action) => ({
            value: `${resource.kind}:${resource.resourceId}:${action}`,
            label: `${resource.displayName}（${resourceKindLabels[resource.kind]}） · ${resourceActionLabels[action]}`,
            resource,
            action
          }))
      )
  )
  const grants = computed(() => {
    const result = new Map<string, KeyResourceGrant>()
    for (const { value, resource, action } of resourceOptions.value) {
      if (!keyForm.resourceActions.includes(value)) continue
      const key = `${resource.kind}:${resource.resourceId}`
      const grant = result.get(key) ?? {
        kind: resource.kind,
        resource_id: resource.resourceId,
        actions: []
      }
      grant.actions.push(action)
      result.set(key, grant)
    }
    return [...result.values()]
  })
  const selectionError = () =>
    scopeCatalog.value
      ? keySelectionError(
          keyForm.scopes,
          keyForm.modelIds,
          scopeCatalog.value,
          keyForm.agentIds,
          grants.value,
          keyForm.createKinds,
          keyForm.mcpToolIds
        )
      : '请先加载能力目录'
  const keyRules = {
    keyName: [{ required: true, whitespace: true, message: '密钥名称不能为空' }],
    scopes: [
      {
        validator: () =>
          !scopeCatalog.value || !keyForm.scopes.length
            ? Promise.reject(new Error('请选择操作能力'))
            : Promise.resolve()
      }
    ],
    resourceRpmLimit: [
      {
        validator: () => {
          const invalid =
            !scopeCatalog.value ||
            keyForm.resourceRpmLimit === null ||
            !Number.isInteger(keyForm.resourceRpmLimit) ||
            keyForm.resourceRpmLimit < scopeCatalog.value.resourceRpmMin ||
            keyForm.resourceRpmLimit > scopeCatalog.value.resourceRpmMax
          return invalid ? Promise.reject(new Error('资源请求数超出允许范围')) : Promise.resolve()
        }
      }
    ]
  }
  function clearIssuedKey(): void {
    issuedKeyOpen.value = false
    issuedKey.value = null
    pendingIssuedKey.value = null
  }
  function resetForms(): void {
    keyFormOpen.value = false
    Object.assign(keyForm, defaultKeyForm())
    clearIssuedKey()
  }
  function resetCatalog(): void {
    scopes.catalog.replace()
    scopeCatalog.value = null
  }
  function clearResources(): void {
    loadedAt.keys = loadedAt.models = 0
    scopes.keys.replace()
    scopes.models.replace()
    scopes.targets.replace()
    keys.value = []
    models.value = []
    agents.value = []
    mcpTools.value = []
    resources.value = []
    mcpError.value = ''
    agentError.value = ''
    resourceError.value = ''
    targetsLoading.value = false
    keyLoading.value = false
    modelLoading.value = false
    keyError.value = ''
    modelError.value = ''
  }
  onBeforeUnmount(() => {
    Object.values(scopes).forEach((scope) => scope.dispose())
    resetForms()
  })
  async function loadKeysIfStale(): Promise<void> {
    if (!keyLoading.value && !isFresh(loadedAt.keys)) await loadKeys()
  }
  async function loadScopeCatalog(): Promise<void> {
    const context = scopes.catalog.replace()
    catalogLoading.value = true
    catalogError.value = ''
    try {
      const result = await getScopeCatalog(context.signal)
      if (context.isCurrent()) {
        scopeCatalog.value = result
        setKeyScopes(
          keyForm.scopes.filter((scope) =>
            result.definitions.some((item) => item.scope === scope && item.grantable)
          )
        )
        if (keyFormOpen.value) initializeKeyDefaults(result)
      }
    } catch (reason) {
      if (context.isCurrent() && !isAborted(reason)) catalogError.value = errorMessage(reason)
    } finally {
      if (context.isCurrent()) catalogLoading.value = false
    }
  }
  async function loadKeys(): Promise<void> {
    const id = selectedApplication.value?.applicationId
    if (!id) return
    const context = scopes.keys.replace()
    keyLoading.value = true
    keyError.value = ''
    try {
      const result = await listDeveloperKeys(id, context.signal)
      if (context.isCurrent() && selectedApplication.value?.applicationId === id) {
        keys.value = result
        loadedAt.keys = Date.now()
        if (
          result.some((key) => key.grants.length) &&
          !modelLoading.value &&
          !isFresh(loadedAt.models)
        )
          void loadModels()
        if (result.some((key) => key.agentIds.length || key.resourceGrants.length))
          void loadKeyTargets()
      }
    } catch (reason) {
      if (context.isCurrent() && !isAborted(reason)) keyError.value = errorMessage(reason)
    } finally {
      if (context.isCurrent()) keyLoading.value = false
    }
  }
  async function loadModels(): Promise<void> {
    const context = scopes.models.replace()
    modelLoading.value = true
    modelError.value = ''
    try {
      const result = await getModels(context.signal)
      if (context.isCurrent()) {
        models.value = result
        loadedAt.models = Date.now()
      }
    } catch (reason) {
      if (context.isCurrent() && !isAborted(reason)) modelError.value = errorMessage(reason)
    } finally {
      if (context.isCurrent()) modelLoading.value = false
    }
  }
  async function loadKeyTargets(): Promise<void> {
    const id = selectedApplication.value?.applicationId
    if (!id) return
    const context = scopes.targets.replace()
    targetsLoading.value = true
    agentError.value = ''
    resourceError.value = ''
    mcpError.value = ''
    await Promise.all([
      canUseCapability('mcp', 'use') && scopeCatalog.value?.scopes.includes('mcp:invoke')
        ? listMcpPublications(id, context.signal)
            .then((items) => {
              if (context.isCurrent()) mcpTools.value = items
            })
            .catch((reason) => {
              if (context.isCurrent() && !isAborted(reason)) {
                mcpTools.value = []
                mcpError.value = errorMessage(reason)
              }
            })
        : Promise.resolve(),
      canUseCapability('agents', 'use') &&
      (keyForm.scopes.includes('agents:invoke') || keys.value.some((key) => key.agentIds.length))
        ? listAgentCandidates(id, context.signal)
            .then((items) => {
              if (context.isCurrent()) agents.value = items
            })
            .catch((reason) => {
              if (context.isCurrent() && !isAborted(reason)) {
                agents.value = []
                agentError.value = errorMessage(reason)
              }
            })
        : Promise.resolve(),
      getResourceAccess(id, context.signal)
        .then((access) => {
          if (context.isCurrent()) resources.value = access.items
        })
        .catch((reason) => {
          if (context.isCurrent() && !isAborted(reason)) {
            resources.value = []
            resourceError.value = errorMessage(reason)
          }
        })
    ])
    if (context.isCurrent()) {
      targetsLoading.value = false
      keyForm.agentIds = keyForm.agentIds.filter((id) =>
        agents.value.some((agent) => agent.id === id)
      )
      keyForm.mcpToolIds = keyForm.mcpToolIds.filter((id) =>
        mcpOptions.value.some((tool) => tool.value === id)
      )
      keyForm.resourceActions = keyForm.resourceActions.filter((value) =>
        resourceOptions.value.some((option) => option.value === value)
      )
    }
  }
  function initializeKeyDefaults(catalog: ScopeCatalog): void {
    if (!keyResourceRpmEdited) keyForm.resourceRpmLimit = catalog.resourceRpmMax
  }
  function openKeyForm(): void {
    if (!canUseCapability('developer', 'key_create')) return
    if (
      selectedApplication.value?.status !== 'active' ||
      selectedApplication.value.platformEnabled === false
    )
      return
    formError.value = ''
    Object.assign(keyForm, defaultKeyForm())
    keyResourceRpmEdited = false
    if (scopeCatalog.value) initializeKeyDefaults(scopeCatalog.value)
    keyFormOpen.value = true
    // Model discovery does not own the immutable capability or resource rate inputs.
    void loadModels()
    void loadKeyTargets()
    if (!scopeCatalog.value) void loadScopeCatalog()
  }
  function closeKeyForm(): void {
    mutationScope.replace()
    saving.value = false
    keyFormOpen.value = false
    pendingIssuedKey.value = null
    Object.assign(keyForm, defaultKeyForm())
    formError.value = ''
  }
  function handleKeyFormClosed(): void {
    // A previous modal's closing animation cannot reset a reopened form.
    if (keyFormOpen.value) return
    Object.assign(keyForm, defaultKeyForm())
    const value = pendingIssuedKey.value
    pendingIssuedKey.value = null
    if (value && value.key.applicationId === selectedApplication.value?.applicationId) {
      issuedKey.value = value
      issuedKeyOpen.value = true
    }
  }
  async function saveKey(): Promise<void> {
    if (!canUseCapability('developer', 'key_create')) return
    const id = selectedApplication.value?.applicationId
    const validation = mutationScope.current()
    if (
      !id ||
      saving.value ||
      !(await keyFormRef.value
        ?.validate()
        .then(() => true)
        .catch(() => false))
    )
      return
    if (!validation.isCurrent() || selectedApplication.value?.applicationId !== id || saving.value)
      return
    let pointLimit: string | null
    formError.value = selectionError()
    if (formError.value) return
    try {
      pointLimit = monthlyPointsLimit(keyForm.monthlyPointsLimit)
    } catch (reason) {
      formError.value = errorMessage(reason)
      return
    }
    const context = mutationScope.replace()
    saving.value = true
    formError.value = ''
    try {
      const result = await createDeveloperKey(
        id,
        {
          name: keyForm.keyName.trim(),
          monthly_points_limit: pointLimit,
          model_ids: [...keyForm.modelIds],
          agent_ids: [...keyForm.agentIds],
          ...(keyForm.mcpToolIds.length ? { mcp_tool_ids: [...keyForm.mcpToolIds] } : {}),
          resource_grants: grants.value,
          create_resource_kinds: [...keyForm.createKinds],
          scopes: [...keyForm.scopes],
          resource_rpm_limit: keyForm.resourceRpmLimit!,
          rpm_limit: keyForm.rpmLimit,
          tpm_limit: keyForm.tpmLimit,
          concurrency_limit: keyForm.concurrencyLimit,
          expires_at: keyForm.expiresAt ? new Date(keyForm.expiresAt).toISOString() : null
        },
        context.signal
      )
      if (!context.isCurrent() || selectedApplication.value?.applicationId !== id) return
      pendingIssuedKey.value = result
      keyFormOpen.value = false
      await loadKeys()
    } catch (reason) {
      if (context.isCurrent() && !isAborted(reason)) {
        formError.value = errorMessage(reason)
        if (reason instanceof ApiError && reason.code === 'key_issue_already_processed')
          void loadKeys()
      }
    } finally {
      if (context.isCurrent()) saving.value = false
    }
  }
  async function handleKeyAction(command: string, item: DeveloperKey): Promise<void> {
    if (!canUseCapability('developer', 'key_' + command)) return
    const id = selectedApplication.value?.applicationId
    if (
      !id ||
      item.applicationId !== id ||
      saving.value ||
      (command !== 'rotate' && command !== 'revoke' && command !== 'delete') ||
      (command === 'rotate' &&
        (!canRotateKeys.value || item.status !== 'active' || item.canRotate === false)) ||
      (command === 'revoke' && item.status !== 'active' && item.status !== 'retiring')
    )
      return
    const context = mutationScope.replace()
    const labels = {
      rotate: '轮换后旧密钥将保留 24 小时宽限期，是否继续？',
      revoke: '撤销后该密钥立即失效，是否继续？',
      delete: '删除后该密钥将立即失效并从列表移除，历史调用与账单记录仍会保留。是否继续？'
    }
    saving.value = true
    try {
      if (
        !(await confirm(labels[command])) ||
        !context.isCurrent() ||
        selectedApplication.value?.applicationId !== id
      )
        return
      keyError.value = ''
      if (command === 'rotate') {
        if (!canRotateKeys.value) return
        const result = await rotateDeveloperKey(id, item.keyId, context.signal)
        if (context.isCurrent()) {
          issuedKey.value = result
          issuedKeyOpen.value = true
        }
      } else if (command === 'revoke') await revokeDeveloperKey(id, item.keyId, context.signal)
      else await deleteDeveloperKey(id, item.keyId, context.signal)
      if (context.isCurrent()) await loadKeys()
    } catch (reason) {
      if (context.isCurrent() && !isAborted(reason)) keyError.value = errorMessage(reason)
    } finally {
      if (context.isCurrent()) saving.value = false
    }
  }
  async function copyIssuedKey(): Promise<void> {
    const value = issuedKey.value?.apiKey
    if (!value) return
    try {
      await copyText(value)
      void message.success('访问密钥已复制')
    } catch {
      void message.error('复制失败，请手动复制')
    }
  }
  function setKeyScopes(value: unknown): void {
    const hadMcp = keyForm.scopes.includes('mcp:invoke')
    const hadAgent = keyForm.scopes.includes('agents:invoke')
    keyForm.scopes = Array.isArray(value)
      ? value.filter((item): item is string => typeof item === 'string')
      : []
    if (!keyForm.scopes.includes('models:invoke')) keyForm.modelIds = []
    if (!keyForm.scopes.includes('agents:invoke')) keyForm.agentIds = []
    if (!keyForm.scopes.includes('mcp:invoke')) keyForm.mcpToolIds = []
    if (
      (!hadMcp && keyForm.scopes.includes('mcp:invoke')) ||
      (!hadAgent && keyForm.scopes.includes('agents:invoke'))
    )
      void loadKeyTargets()
    keyForm.resourceActions = keyForm.resourceActions.filter((value) =>
      resourceOptions.value.some((option) => option.value === value)
    )
    keyForm.createKinds = keyForm.createKinds.filter((kind) =>
      createOptions.value.some((option) => option.value === kind)
    )
  }
  function setKeySelection(
    field: 'modelIds' | 'agentIds' | 'mcpToolIds' | 'resourceActions' | 'createKinds',
    value: unknown
  ): void {
    const values = Array.isArray(value)
      ? value.filter((item): item is string => typeof item === 'string')
      : []
    if (field === 'createKinds')
      keyForm.createKinds = createOptions.value
        .map((item) => item.value)
        .filter((kind) => values.includes(kind))
    else keyForm[field] = values
  }
  function setLimit(
    field: 'rpmLimit' | 'tpmLimit' | 'concurrencyLimit' | 'resourceRpmLimit',
    value: unknown
  ): void {
    if (field === 'resourceRpmLimit') keyResourceRpmEdited = true
    keyForm[field] = typeof value === 'number' && Number.isFinite(value) ? value : null
  }
  function setExpiry(value: unknown): void {
    keyForm.expiresAt = typeof value === 'string' && value ? value : null
  }
  return {
    scopeCatalog,
    catalogLoading,
    catalogError,
    loadScopeCatalog,
    setKeyScopes,
    setKeySelection,
    setLimit,
    setExpiry,
    keys,
    models,
    keyLoading,
    modelLoading,
    keyError,
    modelError,
    keyFormOpen,
    issuedKeyOpen,
    keyFormRef,
    keyForm,
    issuedKey,
    canListKeys,
    canCreateKey,
    keyActions,
    modelOptions,
    agentOptions,
    mcpOptions,
    mcpError,
    resourceOptions,
    createOptions,
    resourceScopesSelected,
    agents,
    resources,
    agentError,
    resourceError,
    targetsLoading,
    loadKeyTargets,
    keyRules,
    loadKeys,
    loadModels,
    openKeyForm,
    closeKeyForm,
    handleKeyFormClosed,
    saveKey,
    handleKeyAction,
    clearIssuedKey,
    copyIssuedKey,
    resetForms,
    resetCatalog,
    clearResources,
    loadKeysIfStale
  }
}
