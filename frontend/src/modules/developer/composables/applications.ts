import { canUseCapability, identity } from '../../identity/public.ts'
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Modal } from 'ant-design-vue'
import type { FormInstance } from 'ant-design-vue'
import { ApiError, errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import {
  applyResourceVersion,
  changeApplicationStatus,
  createApplication,
  deleteApplication,
  getApplication,
  listApplications,
  listApplicationUsage,
  updateApplication
} from '../api/index.ts'
import type { Application, ApplicationUsage } from '../api/index.ts'
import { useApplicationKeys } from './keys.ts'

type Tab = 'overview' | 'keys' | 'resources' | 'mcp' | 'usage' | 'requests'
const tabValue = (value: unknown): Tab =>
  value === 'keys' ||
  value === 'resources' ||
  value === 'mcp' ||
  value === 'usage' ||
  value === 'requests'
    ? value
    : 'overview'
function confirm(text: string): Promise<boolean> {
  return new Promise((resolve) =>
    Modal.confirm({
      title: text,
      okText: '确定',
      cancelText: '取消',
      onOk: () => {
        resolve(true)
      },
      onCancel: () => {
        resolve(false)
      }
    })
  )
}

export function useApplications() {
  const route = useRoute(),
    router = useRouter()
  const scopes = {
    list: new RequestScope(),
    detail: new RequestScope(),
    usage: new RequestScope(),
    mutation: new RequestScope()
  }
  const applications = ref<Application[]>([]),
    selectedApplication = ref<Application | null>(null)
  const usageRows = ref<ApplicationUsage[]>([])
  const total = ref(0),
    usageTotal = ref(0)
  const loading = ref(false),
    detailLoading = ref(false),
    usageLoading = ref(false),
    saving = ref(false)
  const error = ref(''),
    usageError = ref(''),
    formError = ref('')
  const errorDetails = ref<unknown>()
  const query = reactive({ applicationName: '', pageNum: 1, pageSize: 10 }),
    usageQuery = reactive({ pageNum: 1, pageSize: 10 })
  const applicationFormOpen = ref(false),
    applicationCreationUncertain = ref(false)
  const applicationFormRef = ref<FormInstance>()
  const applicationForm = reactive({ applicationName: '' })
  let usageLoadedAt = 0
  const detailEpoch = ref(0)
  const isFresh = (time: number) => Date.now() - time < 30_000
  const editingApplication = ref<Application | null>(null)
  const {
    resetForms,
    resetCatalog,
    clearResources: clearKeyResources,
    loadKeysIfStale,
    ...keys
  } = useApplicationKeys({
    selectedApplication,
    mutationScope: scopes.mutation,
    saving,
    formError,
    confirm
  })
  const appId = computed(() =>
    typeof route.query.applicationId === 'string' ? route.query.applicationId : ''
  )
  const showApplicationList = computed(() => appId.value === ''),
    showDocs = computed(() => route.query.view === 'docs')
  const mcpAvailable = computed(
    () => canUseCapability('mcp', 'publish') || canUseCapability('mcp', 'use')
  )
  const activeTab = computed(() => {
    if (route.query.tab === 'models') return 'keys'
    const tab = tabValue(route.query.tab)
    return tab === 'mcp' && !mcpAvailable.value ? 'overview' : tab
  })
  const canQueryUsage = true
  const applicationRules = {
    applicationName: [
      { required: true, whitespace: true, max: 80, message: '请输入80字以内的应用名称' }
    ]
  }
  function closeForms(): void {
    applicationCreationUncertain.value = false
    scopes.mutation.replace()
    saving.value = false
    applicationFormOpen.value = false
    formError.value = ''
    resetForms()
  }
  function clearResources(): void {
    detailEpoch.value += 1
    clearKeyResources()
    usageLoadedAt = 0
    scopes.usage.replace()
    usageRows.value = []
    usageTotal.value = 0
    usageLoading.value = false
    usageError.value = ''
    usageQuery.pageNum = 1
  }
  function updateResourceApplication(
    version: number,
    limits?: { sourceFileLimit: number; sourceByteLimit: number },
    refreshed?: Application
  ): void {
    const current = selectedApplication.value
    if (!current) return
    selectedApplication.value = applyResourceVersion(current, version, limits, refreshed)
    applications.value = applications.value.map((item) =>
      item.applicationId === current.applicationId
        ? applyResourceVersion(item, version, limits, refreshed)
        : item
    )
  }
  async function loadApplications(): Promise<Application[] | null> {
    const context = scopes.list.replace()
    loading.value = true
    error.value = ''
    errorDetails.value = undefined
    try {
      const result = await listApplications(
        { page: query.pageNum, page_size: query.pageSize, search: query.applicationName },
        context.signal
      )
      if (context.isCurrent()) {
        applications.value = result.rows
        total.value = result.total
        return result.rows
      }
      return null
    } catch (reason) {
      if (context.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
      return null
    } finally {
      if (context.isCurrent()) loading.value = false
    }
  }
  async function searchApplications(): Promise<void> {
    query.pageNum = 1
    await loadApplications()
  }
  async function loadUsage(): Promise<void> {
    const id = selectedApplication.value?.applicationId
    if (!id) return
    const context = scopes.usage.replace()
    usageLoading.value = true
    usageError.value = ''
    try {
      const result = await listApplicationUsage(
        id,
        { page: usageQuery.pageNum, page_size: usageQuery.pageSize },
        context.signal
      )
      if (context.isCurrent() && selectedApplication.value?.applicationId === id) {
        usageRows.value = result.rows
        usageTotal.value = result.total
        usageLoadedAt = Date.now()
      }
    } catch (reason) {
      if (context.isCurrent() && !isAborted(reason)) usageError.value = errorMessage(reason)
    } finally {
      if (context.isCurrent()) usageLoading.value = false
    }
  }
  async function loadActiveTabData(): Promise<void> {
    if (showDocs.value || !selectedApplication.value) return
    if (activeTab.value === 'keys') await loadKeysIfStale()
    else if (activeTab.value === 'usage' && !usageLoading.value && !isFresh(usageLoadedAt))
      await loadUsage()
  }
  async function loadDetail(id: string): Promise<void> {
    const context = scopes.detail.replace()
    detailLoading.value = true
    error.value = ''
    errorDetails.value = undefined
    clearResources()
    selectedApplication.value = null
    try {
      const result = await getApplication(id, context.signal)
      if (!context.isCurrent() || appId.value !== id) return
      selectedApplication.value = result
      detailLoading.value = false
      await loadActiveTabData()
    } catch (reason) {
      if (!context.isCurrent() || isAborted(reason)) return
      if (reason instanceof ApiError && reason.status === 404) {
        const rows = await loadApplications()
        if (!context.isCurrent() || rows === null) return
        const first = rows[0]
        if (first) await selectApplication(first)
        else await backToApplicationList()
      } else error.value = errorMessage(reason)
    } finally {
      if (context.isCurrent()) detailLoading.value = false
    }
  }
  watch(
    [appId, activeTab, showDocs],
    ([id, tab, docs], [previousId, previousTab, previousDocs]) => {
      errorDetails.value = undefined
      if (id !== previousId || tab !== previousTab) closeForms()
      if (docs) {
        closeForms()
        scopes.detail.replace()
        detailLoading.value = false
        clearResources()
        return
      }
      if (id) {
        if (previousId !== id || previousDocs) void loadDetail(id)
        else void loadActiveTabData()
      } else {
        scopes.detail.replace()
        detailLoading.value = false
        clearResources()
        selectedApplication.value = null
      }
    },
    { immediate: true }
  )
  watch(
    () =>
      JSON.stringify([identity.value?.id, identity.value?.is_admin, identity.value?.permissions]),
    () => {
      resetCatalog()
      closeForms()
      saving.value = false
      if (canUseCapability('developer', 'read')) {
        if (appId.value && !showDocs.value) void loadDetail(appId.value)
        else clearResources()
        void keys.loadScopeCatalog()
      } else {
        scopes.detail.replace()
        selectedApplication.value = null
        detailLoading.value = false
        clearResources()
      }
    }
  )
  onMounted(() => {
    void loadApplications()
    void keys.loadScopeCatalog()
  })
  onBeforeUnmount(() => {
    Object.values(scopes).forEach((scope) => scope.dispose())
  })
  async function selectApplication(application: Application): Promise<void> {
    await router.replace({
      path: route.path,
      query: { ...route.query, applicationId: application.applicationId, tab: 'overview' }
    })
  }
  async function backToApplicationList(): Promise<void> {
    await router.replace({
      path: route.path,
      query: { ...route.query, applicationId: undefined, tab: undefined }
    })
    await loadApplications()
  }
  async function changeTab(tab: unknown): Promise<void> {
    await router.replace({ path: route.path, query: { ...route.query, tab: tabValue(tab) } })
  }
  async function refreshCurrentView(): Promise<void> {
    await loadApplications()
    if (appId.value) await loadDetail(appId.value)
  }
  async function changeUsagePage(page: number, size: number): Promise<void> {
    usageQuery.pageNum = page
    usageQuery.pageSize = size
    await loadUsage()
  }
  function openApplicationForm(application: Application | null = null): void {
    if (!canUseCapability('developer', application ? 'update' : 'create')) return
    applicationCreationUncertain.value = false
    scopes.mutation.replace()
    editingApplication.value = application
    applicationForm.applicationName = application?.applicationName ?? ''
    formError.value = ''
    applicationFormOpen.value = true
  }
  function closeApplicationForm(): void {
    applicationCreationUncertain.value = false
    scopes.mutation.replace()
    saving.value = false
    applicationFormOpen.value = false
    formError.value = ''
  }
  async function saveApplication(): Promise<void> {
    if (!canUseCapability('developer', editingApplication.value ? 'update' : 'create')) return
    if (
      saving.value ||
      applicationCreationUncertain.value ||
      !(await applicationFormRef.value
        ?.validate()
        .then(() => true)
        .catch(() => false))
    )
      return
    const context = scopes.mutation.replace()
    const editing = editingApplication.value
    saving.value = true
    formError.value = ''
    try {
      const result = editing
        ? await updateApplication(
            editing.applicationId,
            { name: applicationForm.applicationName.trim(), expected_version: editing.version },
            context.signal
          )
        : await createApplication(
            {
              name: applicationForm.applicationName.trim()
            },
            context.signal
          )
      if (!context.isCurrent()) return
      applicationFormOpen.value = false
      if (editing && appId.value === result.applicationId) {
        scopes.detail.replace()
        detailLoading.value = false
        selectedApplication.value = result
      }
      await loadApplications()
      if (!context.isCurrent()) return
      if (!editing) await selectApplication(result)
    } catch (reason) {
      if (context.isCurrent() && !isAborted(reason)) {
        if (!editing && (!(reason instanceof ApiError) || reason.status >= 500)) {
          applicationCreationUncertain.value = true
          formError.value = '创建结果暂未确认，请先刷新应用列表核对，避免重复创建。'
        } else formError.value = errorMessage(reason)
      }
    } finally {
      if (context.isCurrent()) saving.value = false
    }
  }
  async function applicationAction(action: 'enable' | 'disable' | 'delete'): Promise<void> {
    if (!canUseCapability('developer', action === 'delete' ? 'delete' : 'toggle')) return
    const application = selectedApplication.value
    if (!application || saving.value) return
    const context = scopes.mutation.replace()
    const labels = {
      enable: '重新启用后，该应用下仍然有效的访问密钥可继续调用。是否继续？',
      disable: '停用后，该应用下所有访问密钥将无法调用。是否继续？',
      delete:
        '删除后应用将不再显示，所有有效访问密钥将立即停用，历史审计与调用记录仍会保留。是否继续？'
    }
    if (!(await confirm(labels[action])) || !context.isCurrent()) return
    saving.value = true
    error.value = ''
    errorDetails.value = undefined
    try {
      if (action === 'delete') {
        await deleteApplication(application.applicationId, context.signal)
        if (context.isCurrent()) await backToApplicationList()
      } else {
        const result = await changeApplicationStatus(
          application.applicationId,
          action,
          context.signal
        )
        if (context.isCurrent()) {
          selectedApplication.value = result
          await loadApplications()
        }
      }
    } catch (reason) {
      if (context.isCurrent() && !isAborted(reason)) {
        error.value = errorMessage(reason)
        errorDetails.value = reason instanceof ApiError ? reason.details : undefined
      }
    } finally {
      if (context.isCurrent()) saving.value = false
    }
  }
  async function openDocs(): Promise<void> {
    await router.replace({ path: route.path, query: { ...route.query, view: 'docs' } })
  }
  async function closeDocs(): Promise<void> {
    await router.replace({ path: route.path, query: { ...route.query, view: undefined }, hash: '' })
  }

  return {
    ...keys,
    updateResourceApplication,
    detailLoading,
    applications,
    selectedApplication,
    usageRows,
    total,
    usageTotal,
    loading,
    usageLoading,
    saving,
    error,
    errorDetails,
    usageError,
    formError,
    query,
    usageQuery,
    applicationFormOpen,
    applicationCreationUncertain,
    applicationFormRef,
    applicationForm,
    editingApplication,
    showApplicationList,
    showDocs,
    activeTab,
    mcpAvailable,
    detailEpoch,
    canQueryUsage,
    applicationRules,
    loadApplications,
    searchApplications,
    loadUsage,
    selectApplication,
    backToApplicationList,
    changeTab,
    refreshCurrentView,
    changeUsagePage,
    openApplicationForm,
    closeApplicationForm,
    saveApplication,
    disableSelectedApplication: () => applicationAction('disable'),
    enableSelectedApplication: () => applicationAction('enable'),
    deleteSelectedApplication: () => applicationAction('delete'),
    openDocs,
    closeDocs
  }
}
