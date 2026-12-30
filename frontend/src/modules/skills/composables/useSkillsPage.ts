import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useTimeoutFn } from '@vueuse/core'
import { Modal } from 'ant-design-vue'
import {
  CloudUploadOutlined,
  SyncOutlined,
  VerticalAlignBottomOutlined
} from '@ant-design/icons-vue'
import { canUseCapability, identity } from '../../identity/public.ts'
import { ApiError, errorMessage, isAborted, RequestScope } from '../../../shared/http.ts'
import { useConfirmation } from '../../../shared/composables/useConfirmation.ts'
import type { Component } from 'vue'
import {
  deleteSkill,
  getSkill,
  getSkillContent,
  getPlatformSkillDetail,
  getSkillReferences,
  listSkills,
  updateSkillStatus,
  withdrawPlatformSkill
} from '../api/index.ts'
import type { Skill, SkillListQuery } from '../api/index.ts'

interface ActionFailure {
  message: string
}

export function useSkillsPage() {
  const route = useRoute(),
    router = useRouter()
  const canManage = computed(
    () =>
      canUseCapability('skills', 'create') ||
      canUseCapability('skills', 'update') ||
      canUseCapability('skills', 'delete') ||
      canUseCapability('skills', 'toggle')
  )
  const canUpload = computed(() => canUseCapability('skills', 'create'))
  const publishing = ref(false)
  const applyingSkill = ref<Skill | null>(null)
  const canToggleSkill = (item: Skill): boolean =>
    item.sourceType === 'upload' && canUseCapability('skills', 'toggle')
  const activeTab = ref<'market' | 'mine'>(
    route.query.tab === 'mine' || route.query.action === 'upload' ? 'mine' : 'market'
  )
  const skills = ref<Skill[]>([]),
    total = ref(0),
    loading = ref(false),
    error = ref('')
  const detailOpen = ref(false),
    detail = ref<Skill | null>(null),
    content = ref('')
  const detailLoading = ref(false),
    detailError = ref('')
  const uploadOpen = ref(false),
    uploadTarget = ref<Skill | null>(null)
  const deletingId = ref('')
  const actionBlock = ref<{ title: string; message: string; details: unknown } | null>(null)
  const pending = reactive<Record<string, boolean>>({})
  const failures = reactive<Record<string, ActionFailure | undefined>>({})
  const query = reactive<SkillListQuery>({
    keyword: '',
    status: undefined,
    pageNum: 1,
    pageSize: 24,
    source: activeTab.value === 'market' ? 'platform' : 'upload'
  })
  const tabFilters = {
    market: { keyword: '', status: undefined as SkillListQuery['status'] },
    mine: { keyword: '', status: undefined as SkillListQuery['status'] }
  }
  const keywordSearch = useTimeoutFn(search, 300, { immediate: false })
  const listScope = new RequestScope(),
    detailScope = new RequestScope(),
    deletionScope = new RequestScope(),
    publicationScope = new RequestScope()
  const { confirm, cancel: cancelPublicationConfirmation } = useConfirmation()
  const statusScopes = new Map<string, RequestScope>()
  let closeConfirmation: (() => void) | undefined
  let requestedQuery = ''

  const saving = computed(() => Boolean(detail.value && pending[detail.value.skillId]))
  const deleting = computed(() => deletingId.value !== '')
  const actionError = computed(() => failures[detail.value?.skillId ?? '']?.message ?? '')
  const queryKey = () => JSON.stringify(query)

  async function load(): Promise<void> {
    keywordSearch.stop()
    const context = listScope.replace()
    const nextQuery = queryKey()
    // Keep a same-query refresh usable. Never offer actions on another filter or page.
    if (requestedQuery !== nextQuery) {
      skills.value = []
      total.value = 0
    }
    requestedQuery = nextQuery
    loading.value = true
    error.value = ''
    try {
      const result = await listSkills({ ...query, keyword: query.keyword.trim() }, context.signal)
      if (context.isCurrent()) {
        skills.value = result.rows
        total.value = result.total
        ensureVisiblePage()
      }
    } catch (reason) {
      if (context.isCurrent() && !isAborted(reason)) error.value = errorMessage(reason)
    } finally {
      if (context.isCurrent()) loading.value = false
    }
  }

  function changeTab(value: unknown, updateRoute = true): void {
    const next = value === 'mine' ? 'mine' : 'market'
    if (activeTab.value === next) return
    listScope.replace()
    cancelPublicationConfirmation()
    applyingSkill.value = null
    actionBlock.value = null
    setDetailOpen(false)
    uploadOpen.value = false
    uploadTarget.value = null
    tabFilters[activeTab.value] = { keyword: query.keyword, status: query.status }
    activeTab.value = next
    query.source = next === 'market' ? 'platform' : 'upload'
    Object.assign(query, tabFilters[next])
    query.pageNum = 1
    void load()
    if (updateRoute) void router.replace({ query: { ...route.query, tab: next } })
  }

  function search(): void {
    query.pageNum = 1
    void load()
  }

  function changeKeyword(value: string): void {
    if (value === query.keyword) return
    query.keyword = value
    if (!value.trim()) {
      search()
      return
    }
    listScope.replace()
    loading.value = false
    keywordSearch.start()
  }

  function changeStatus(value: unknown): void {
    query.status = value === 'enabled' || value === 'disabled' ? value : undefined
    search()
  }

  function ensureVisiblePage(): void {
    const lastPage = Math.max(1, Math.ceil(total.value / query.pageSize))
    if (query.pageNum > lastPage) {
      query.pageNum = lastPage
      void load()
    }
  }

  function removeFromPage(id: string): void {
    const remaining = skills.value.filter((skill) => skill.skillId !== id)
    if (remaining.length === skills.value.length) return
    skills.value = remaining
    total.value = Math.max(0, total.value - 1)
    // A newer search or a refresh scheduled by afterMutation already owns the next list.
    if (loading.value || keywordSearch.isPending.value) return
    // Removing a row shifts the next page's first item onto this page, even when
    // the total now fits exactly and the pagination control disappears.
    if (total.value >= query.pageNum * query.pageSize) void load()
    else ensureVisiblePage()
  }

  function syncSkill(item: Skill): void {
    const previous = skills.value.find((skill) => skill.skillId === item.skillId)
    if (previous && previous.lockVersion <= item.lockVersion) {
      if (query.status && query.status !== item.status) removeFromPage(item.skillId)
      else
        skills.value = skills.value.map((skill) => (skill.skillId === item.skillId ? item : skill))
    }
    if (detail.value?.skillId === item.skillId && detail.value.lockVersion <= item.lockVersion)
      detail.value = item
  }

  function afterMutation(startedQuery: string): void {
    const interrupted = loading.value
    listScope.replace()
    loading.value = false
    if (!keywordSearch.isPending.value && (interrupted || requestedQuery !== startedQuery))
      void load()
  }

  function showActionBlock(
    item: Skill,
    action: '停用' | '删除',
    message: string,
    details: unknown
  ): void {
    actionBlock.value = { title: `无法${action}「${item.skillName}」`, message, details }
  }

  async function toggleStatus(item: Skill): Promise<void> {
    const id = item.skillId
    if (!canToggleSkill(item) || pending[id] || deletingId.value === id) return
    const scope = statusScopes.get(id) ?? new RequestScope()
    statusScopes.set(id, scope)
    const context = scope.replace(),
      startedQuery = requestedQuery
    pending[id] = true
    failures[id] = undefined
    try {
      if (item.status === 'enabled') {
        const impact = await getSkillReferences(id, context.signal)
        if (!context.isCurrent()) return
        const assistants = impact.references.filter(
          (reference) => reference.kind === 'agent' || reference.kind === 'plaza_agent'
        )
        if (assistants.length) {
          const steps = [
            ...(assistants.some((reference) => reference.kind === 'agent')
              ? ['在对应助手配置中移除此技能']
              : []),
            ...(assistants.some((reference) => reference.kind === 'plaza_agent')
              ? ['更新关联助手的广场版本或将助手下架']
              : [])
          ]
          if (requestedQuery === startedQuery)
            showActionBlock(item, '停用', `请${steps.join('，')}，再停用。`, {
              references: assistants
            })
          return
        }
        if (impact.references.length) {
          if (
            !(await confirm(
              `停用「${item.skillName}」？此技能仍有使用中的引用，启用前依赖该技能的请求会失败。`
            ))
          )
            return
        }
        if (!context.isCurrent() || !canToggleSkill(item)) return
      }
      const updated = await updateSkillStatus(
        id,
        item.status === 'enabled' ? 'disabled' : 'enabled',
        item.lockVersion,
        context.signal
      )
      if (context.isCurrent()) {
        afterMutation(startedQuery)
        syncSkill(updated)
      }
    } catch (reason) {
      if (context.isCurrent() && !isAborted(reason)) {
        if (reason instanceof ApiError && reason.code === 'skill_assistant_referenced') {
          if (requestedQuery === startedQuery)
            showActionBlock(item, '停用', reason.message, reason.details)
        } else failures[id] = { message: errorMessage(reason) }
      }
    } finally {
      if (context.isCurrent()) pending[id] = false
    }
  }

  async function loadDetail(): Promise<void> {
    const item = detail.value
    if (!detailOpen.value || !item) return
    const context = detailScope.replace()
    detailLoading.value = true
    detailError.value = ''
    try {
      const result =
        item.sourceType === 'platform'
          ? await getPlatformSkillDetail(item.skillId, context.signal)
          : await Promise.all([
              getSkill(item.skillId, context.signal),
              getSkillContent(item.skillId, context.signal)
            ]).then(([skill, content]) => ({ skill, content }))
      if (context.isCurrent() && detail.value?.skillId === item.skillId) {
        syncSkill(result.skill)
        content.value = result.content
      }
    } catch (reason) {
      if (context.isCurrent() && !isAborted(reason)) detailError.value = errorMessage(reason)
    } finally {
      if (context.isCurrent()) detailLoading.value = false
    }
  }

  function setDetailOpen(open: boolean): void {
    detailOpen.value = open
    if (!open) {
      closeConfirmation?.()
      detailScope.replace()
      detail.value = null
      content.value = ''
      detailError.value = ''
      detailLoading.value = false
    }
  }

  function openDetail(item: Skill): void {
    closeConfirmation?.()
    detail.value = item
    detailOpen.value = true
    content.value = ''
    void loadDetail()
  }

  function openUpload(target: Skill | null = null): void {
    if (
      !canUseCapability('skills', target ? 'update' : 'create') ||
      target?.sourceType === 'platform'
    )
      return
    if (activeTab.value !== 'mine') changeTab('mine')
    uploadTarget.value = target
    setDetailOpen(false)
    uploadOpen.value = true
  }

  function updateSelected(): void {
    if (detail.value?.sourceType === 'upload') openUpload(detail.value)
  }

  function canManagePublication(item: Skill): boolean {
    return item.sourceType === 'platform'
      ? identity.value?.is_admin === true
      : canUseCapability('skills', 'platform_publish')
  }

  function publicationActions(item: Skill) {
    const actions: {
      command: 'publish' | 'withdraw'
      label: string
      icon: Component
      danger?: boolean
      disabledReason?: string
    }[] = []
    if (!canManagePublication(item)) return actions
    if (item.sourceType === 'upload' && item.platformRevisionId !== item.revisionId) {
      actions.push({
        command: 'publish',
        label: item.platformRevisionId ? '申请更新上架版本' : '申请上架',
        icon: item.platformRevisionId ? SyncOutlined : CloudUploadOutlined,
        disabledReason: item.status !== 'enabled' ? '请先启用技能' : ''
      })
    }
    if (item.sourceType === 'platform' || item.platformRevisionId) {
      actions.push({
        command: 'withdraw',
        label: '下架平台技能',
        icon: VerticalAlignBottomOutlined,
        danger: true
      })
    }
    return actions
  }

  async function changePublication(item: Skill, command: string): Promise<void> {
    const action = publicationActions(item).find((entry) => entry.command === command)
    if (!action || action.disabledReason || publishing.value) return
    if (command === 'publish') {
      setDetailOpen(false)
      applyingSkill.value = item
      return
    }
    const context = publicationScope.replace()
    const startedQuery = queryKey()
    const owner = identity.value?.id
    if (
      !(await confirm(`确认${action.label}「${item.skillName}」？`)) ||
      !context.isCurrent() ||
      !canManagePublication(item) ||
      identity.value?.id !== owner ||
      queryKey() !== startedQuery
    )
      return
    publishing.value = true
    failures[item.skillId] = undefined
    try {
      await withdrawPlatformSkill(item, context.signal)
      if (context.isCurrent()) {
        if (detail.value?.skillId === item.skillId) setDetailOpen(false)
        await load()
      }
    } catch (reason) {
      if (context.isCurrent() && !isAborted(reason))
        failures[item.skillId] = { message: errorMessage(reason) }
    } finally {
      if (context.isCurrent()) publishing.value = false
    }
  }

  function toggleSelected(): void {
    if (detail.value) void toggleStatus(detail.value)
  }

  function installed(): void {
    query.pageNum = 1
    void load()
  }

  async function removeSelected(): Promise<void> {
    const item = detail.value
    if (
      !item ||
      item.sourceType !== 'upload' ||
      !canUseCapability('skills', 'delete') ||
      deletingId.value ||
      pending[item.skillId]
    )
      return
    const context = deletionScope.replace(),
      startedQuery = requestedQuery
    deletingId.value = item.skillId
    failures[item.skillId] = undefined
    try {
      const impact = await getSkillReferences(item.skillId, context.signal)
      if (!context.isCurrent() || detail.value?.skillId !== item.skillId) return
      if (item.platformRevisionId || impact.references.length) {
        const hasPlaza = impact.references.some((reference) => reference.kind === 'plaza_agent')
        const hasEditor = impact.references.some((reference) => reference.kind === 'agent')
        const steps = [
          ...(item.platformRevisionId ? ['先下架该技能的平台版本'] : []),
          ...(hasEditor ? ['在对应助手配置中移除此技能'] : []),
          ...(hasPlaza ? ['更新关联助手的广场版本或将助手下架'] : []),
          ...(impact.references.some(
            (reference) => reference.kind !== 'agent' && reference.kind !== 'plaza_agent'
          )
            ? ['解除其他引用或等待相关调用结束']
            : [])
        ]
        showActionBlock(item, '删除', `请${steps.join('，')}，再删除。`, impact)
        return
      }
      const accepted = await new Promise<boolean>((resolve) => {
        const dialog = Modal.confirm({
          title: `确认删除技能“${item.skillName}”？`,
          content: '删除后将停止新使用，历史内容和运行记录仍会保留。',
          okText: '确定',
          cancelText: '取消',
          okType: 'danger',
          onOk: () => {
            closeConfirmation = undefined
            resolve(true)
          },
          onCancel: () => {
            closeConfirmation = undefined
            resolve(false)
          }
        })
        closeConfirmation = () => {
          closeConfirmation = undefined
          dialog.destroy()
          resolve(false)
        }
      })
      if (!accepted || !context.isCurrent() || !canUseCapability('skills', 'delete')) return
      await deleteSkill(item.skillId, context.signal)
      if (context.isCurrent()) {
        afterMutation(startedQuery)
        removeFromPage(item.skillId)
        if (detail.value?.skillId === item.skillId) setDetailOpen(false)
      }
    } catch (reason) {
      if (context.isCurrent() && !isAborted(reason)) {
        if (
          reason instanceof ApiError &&
          (reason.code === 'skill_referenced' || reason.code === 'platform_skill_published')
        ) {
          if (detail.value?.skillId === item.skillId)
            showActionBlock(item, '删除', reason.message, reason.details)
        } else failures[item.skillId] = { message: errorMessage(reason) }
      }
    } finally {
      if (context.isCurrent()) deletingId.value = ''
    }
  }

  watch(
    [() => route.query.action, canManage],
    ([action, allowed]) => {
      if (action !== 'upload' || !allowed) return
      openUpload()
      const updated = { ...route.query }
      updated.tab = 'mine'
      delete updated.action
      void router.replace({ query: updated })
    },
    { immediate: true }
  )

  watch(
    () => route.query.tab,
    (tab) => changeTab(tab, false)
  )

  onMounted(load)
  onBeforeUnmount(() => {
    keywordSearch.stop()
    closeConfirmation?.()
    listScope.dispose()
    detailScope.dispose()
    deletionScope.dispose()
    publicationScope.dispose()
    for (const scope of statusScopes.values()) scope.dispose()
    statusScopes.clear()
  })

  return {
    applyingSkill,
    publishing,
    publicationActions,
    changePublication,
    activeTab,
    changeTab,
    skills,
    total,
    loading,
    error,
    query,
    canManage,
    canUpload,
    canToggleSkill,
    pending,
    failures,
    detailOpen,
    detail,
    content,
    detailLoading,
    detailError,
    saving,
    deleting,
    actionError,
    actionBlock,
    uploadOpen,
    uploadTarget,
    load,
    search,
    changeKeyword,
    changeStatus,
    openDetail,
    setDetailOpen,
    toggleStatus,
    toggleSelected,
    openUpload,
    updateSelected,
    installed,
    loadDetail,
    removeSelected
  }
}
