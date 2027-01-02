<script setup lang="ts">
import { canReadCandidates, topicDraft } from './topicDraft'
import { useComposerScope } from './composerScope'
import { composerIssue } from './composerBudget'
import type { LibraryTarget } from './localLookup'
import { computed, nextTick, onMounted, onUnmounted, provide, ref } from 'vue'
import { createDrafts, draftsKey } from './drafts'
import { bindConnection, connectionLoaded, disconnectEngine } from './api'
import { closeState, rememberRun, storedRun, type RecoveryText } from './desktopSession'
import { chatRecovery, hasPaperChat } from './paperChat'
import { explanationRecovery, hasExplanation } from './pdfExplanation'
import RecoveryPage from './components/RecoveryPage.vue'
import SubmissionNotice from './components/SubmissionNotice.vue'
import { clearReceipt, needsReceipt, submissionLocked, submitRun } from './submission'
import StudyPicker, { type StudyPaper } from './components/StudyPicker.vue'
import { clientRetrieval } from './clientRetrieval'
import ResearchMark from './components/ResearchMark.vue'
import { ArrowRight, BookOpen, BookOpenCheck, ChevronDown, ChevronRight, Cpu, FileText, History, Library, PanelLeft, Plus, Search, Settings2, SlidersHorizontal } from 'lucide-vue-next'
import { api, ApiError, post, type Config, type ConnectionProfile, type Decision, type JobListItem, type Run, type TraceEvent } from './api'
import { isActive, mergeEvents } from './display'
import { isFindKey } from './findKeys'
import RunTimeline from './components/RunTimeline.vue'
import RunUsage from './components/RunUsage.vue'
import ReportView from './components/ReportView.vue'
import TopicReading from './components/TopicReading.vue'
import ConnectionSettings from './components/ConnectionSettings.vue'
import PaperLibrary from './components/PaperLibrary.vue'
import ResearchHistory from './components/ResearchHistory.vue'

type View = 'research' | 'history' | 'library' | 'settings'
const drafts = createDrafts()
provide(draftsKey, drafts)
const recovery = ref<RecoveryText[] | null>(null)
const settingsInterrupted = ref(false)
const view = ref<View>('research')
const library = ref<InstanceType<typeof PaperLibrary>>()
const selectedPaper = ref<LibraryTarget>()
const guideImport = ref(false)
const sidebarVisible = ref(true)
const questionInput = ref<HTMLTextAreaElement | null>(null)
const profile = ref<ConnectionProfile | null>(null)
const connectionStale = ref(false)
const reloading = ref(false)
const initializing = ref(false)
const config = ref<Config | null>(null)
const showReport = ref(false)
const question = ref('')
const { output, topicStudy, scope, filter, invalidScope, conditions, resetFilters } = useComposerScope(profile)
const advanced = ref<HTMLDetailsElement>()
const picker = ref<InstanceType<typeof StudyPicker>>()
const studyPapers = ref<StudyPaper[]>([])
const suggestions = ref<string[]>([])
const studyDraft = computed(() => [...studyPapers.value.map(p => p.name), ...suggestions.value].join('\n'))
const language = ref<'zh' | 'en'>('zh')
const maxTools = ref(12)
const maxRounds = ref(4)
const maxModels = ref(24)
const needsApproval = ref(false)
const busy = ref(false)
const running = ref<Run | null>(null)
const selected = ref('')
const formIssue = computed(() => composerIssue(config.value, {
  tools: maxTools.value, rounds: maxRounds.value, models: maxModels.value,
  from: filter.value.from,
  until: filter.value.until,
}))
const history = ref<InstanceType<typeof ResearchHistory>>()
const settings = ref<InstanceType<typeof ConnectionSettings>>()
const discardDialog = ref<HTMLDialogElement>()
const historyQuery = ref('')
const historyPage = ref(0)
const historySource = ref('')
const historyStatus = ref('')
const deleteDialog = ref<HTMLDialogElement | null>(null)
const deletion = ref<JobListItem | null>(null)
const deleting = ref(false)
const deletionError = ref('')
const events = ref<TraceEvent[]>([])
const connected = ref(false)
const error = ref('')
const active = computed(() => isActive(running.value?.status))
const topicRun = computed(() => {
  const run = running.value
  if (!run?.topic_study || run.run_id !== selected.value || !run.report_ready ||
      run.mode !== 'live' || !['completed', 'partial', 'insufficient_evidence'].includes(run.status)) return null
  return run
})
const composerDraft = computed(() => !!(question.value.trim() || studyDraft.value || filter.value.from || filter.value.until))
const reusable = computed(() => selected.value === running.value?.run_id ? topicDraft(running.value) : null)
const canResume = computed(() => running.value?.mode === 'offline' || connectionLoaded.value)
const modelReady = computed(() => !!(profile.value?.has_key && profile.value.model))
const sourcesReady = computed(() => !!(profile.value?.arxiv_enabled || profile.value?.openalex_enabled))
const composing = computed(() => view.value === 'research' && !selected.value)
const prompts = {
  report: '输入研究问题…',
  literature: '输入论文主题、关键词或检索条件…',
  study: '想从指定论文中了解什么？',
}
const title = computed(() => ({ research: selected.value ? '研究详情' : '新建研究', history: '研究历史', library: '论文库', settings: '设置' })[view.value])
const navigation = computed(() => view.value === 'research' && selected.value ? 'history' : view.value)
let source: EventSource | undefined
let refreshTimer: number | undefined
let runRefresh = 0

function reloadRuns() { return history.value?.reload() }
async function canLeaveSettings() {
  if (settings.value?.busy || reloading.value) return false
  if (!settings.value?.changed) return true
  const dialog = discardDialog.value
  if (!dialog || dialog.open) return false
  return new Promise<boolean>(resolve => {
    dialog.returnValue = ''
    dialog.addEventListener('close', () => resolve(dialog.returnValue === 'discard'), { once: true })
    dialog.showModal()
  })
}
function askToDelete(run: JobListItem) {
  deletion.value = run
  deletionError.value = ''
  deleteDialog.value?.showModal()
}
async function deleteRun() {
  const target = deletion.value
  if (deleting.value || !target) return
  deleting.value = true
  deletionError.value = ''
  try {
    await api<void>('/api/runs/' + target.run_id, { method: 'DELETE' })
    drafts.state.followups.delete(target.run_id)
    drafts.clearReceipt(target.run_id)
    if (selected.value === target.run_id) {
      detach()
      selected.value = ''
      running.value = null
      events.value = []
      showReport.value = false
    }
    if (storedRun() === target.run_id) rememberRun('')
    deleteDialog.value?.close()
    await reloadRuns()
  } catch (reason) {
    deletionError.value = (reason as Error).message
    await reloadRuns()
  } finally { deleting.value = false }
}
let retrievalRefresh = 0
async function refreshLibraryConfig() {
  if (recovery.value || view.value !== 'library' || !config.value) return
  const ticket = ++retrievalRefresh
  try {
    const [limits, connection] = await Promise.all([
      api<Config>('/api/config', { cache: 'no-store' }),
      api<ConnectionProfile>('/api/preferences', { cache: 'no-store' }),
    ])
    if (ticket !== retrievalRefresh || view.value !== 'library') return
    // Recheck the model and server limits without touching edits in the main composer.
    config.value = limits
    if (profile.value?.revision && profile.value.revision !== connection.revision) {
      staleConnection()
    } else updateProfile(connection)
  } catch {
    // Keep the last known settings. The server still validates each request.
  }
}
async function openLibrary(id = '', expectedPdf?: string | null, guide = false) {
  if (view.value === 'library' || !await canLeaveSettings()) return
  selectedPaper.value = id ? { id, expectedPdf } : undefined
  guideImport.value = guide
  view.value = 'library'
  void refreshLibraryConfig()
}
async function backToReport() {
  if (await library.value?.savePending()) view.value = 'research'
}
async function openHistory() {
  if (view.value === 'history') {
    history.value?.focusSearch()
    return
  }
  if (!await canLeaveSettings()) return
  if (library.value && !await library.value.savePending()) return
  view.value = 'history'
}
async function openSettings() {
  if (document.querySelector('dialog[open]') || busy.value) return
  if (library.value && !await library.value.savePending()) return
  view.value = 'settings'
}
function updateProfile(value: ConnectionProfile) {
  bindConnection(value)
  connectionStale.value = false
  profile.value = value
}
function staleConnection() {
  connectionStale.value = true
}
async function reloadConnection() {
  if (reloading.value || !await canLeaveSettings()) return
  ++retrievalRefresh
  reloading.value = true
  error.value = ''
  try {
    const connection = await api<ConnectionProfile>('/api/preferences', { cache: 'no-store' })
    updateProfile(connection)
  } catch (reason) { error.value = (reason as Error).message }
  finally { reloading.value = false }
}
async function syncRun(id: string) {
  if (!id || selected.value !== id || recovery.value) return false
  const ticket = ++runRefresh
  try {
    const result = await api<Run>(`/api/runs/${id}`, { cache: 'no-store' })
    if (ticket !== runRefresh) return false
    running.value = result
    return true
  } catch (reason) {
    if (ticket === runRefresh) error.value = (reason as Error).message
    return false
  }
}
function detach() {
  // A settled event or a new subscription can supersede a poll for the same run.
  ++runRefresh
  source?.close()
  source = undefined
  connected.value = false
  if (refreshTimer !== undefined) window.clearTimeout(refreshTimer)
  refreshTimer = undefined
}
function watchRun(id: string) {
  detach()
  if (recovery.value) return
  const cursor = events.value.at(-1)?.event_id ?? 0
  const stream = new EventSource(`/api/runs/${id}/events?after=${cursor}`)
  source = stream
  stream.onopen = () => { if (source === stream) connected.value = true }
  stream.onerror = () => { if (source === stream) connected.value = false }
  stream.onmessage = event => {
    if (source !== stream || id !== selected.value) return
    events.value = mergeEvents(events.value, JSON.parse(event.data as string) as TraceEvent)
    if (refreshTimer === undefined) {
      refreshTimer = window.setTimeout(() => {
        refreshTimer = undefined
        void syncRun(id)
      }, 140)
    }
  }
  stream.addEventListener('settled', () => {
    if (source !== stream) return
    detach()
    void syncRun(id)
    void reloadRuns()
  })
}
async function chooseRun(id: string, reportRun?: Run, direct = false) {
  detach()
  error.value = ''
  selected.value = id
  showReport.value = !!reportRun
  view.value = 'research'
  running.value = reportRun ?? null
  events.value = []
  if (!id) return
  rememberRun(id)
  if (!reportRun && !await syncRun(id)) return
  if (selected.value === id) {
    if (direct && running.value?.report_ready) showReport.value = true
    watchRun(id)
  }
}
async function openParent(id: string) {
  if (busy.value) return
  const child = selected.value
  busy.value = true
  error.value = ''
  try {
    // Keep the supplement visible if its original report has been deleted.
    const parent = await api<Run>('/api/runs/' + encodeURIComponent(id))
    if (child !== selected.value || view.value !== 'research') return
    if (!parent.report_ready) throw new Error('原报告暂时无法打开。')
    await chooseRun(id, parent)
  } catch (reason) {
    if (child === selected.value && view.value === 'research') {
      error.value = reason instanceof ApiError && reason.status === 404
        ? '未找到原报告，可能已被删除。' : (reason as Error).message
    }
  } finally { busy.value = false }
}
async function newRun() {
  if (document.querySelector('dialog[open]') || busy.value) return
  if (!await canLeaveSettings()) return
  if (library.value && !await library.value.savePending()) return
  openComposer()
}
function prepareStudy(runId: string, identifiers: string[]) {
  const run = topicRun.value
  if (view.value !== 'research' || !showReport.value || run?.run_id !== runId ||
      busy.value || submissionLocked.value || composerDraft.value) return
  output.value = 'study'
  topicStudy.value = false
  question.value = run.question
  suggestions.value = identifiers
  openComposer()
  void nextTick(() => picker.value?.open())
}
function reuseTopic() {
  const draft = reusable.value
  if (!draft || busy.value || submissionLocked.value || composerDraft.value || !modelReady.value || !sourcesReady.value) return
  output.value = 'report'
  topicStudy.value = true
  question.value = draft.question
  filter.value.from = draft.from
  filter.value.until = draft.until
  filter.value.years = draft.years ?? null
  scope.value = draft.scope
  filter.value.order = draft.order
  language.value = draft.report_language
  maxTools.value = draft.max_tools
  maxModels.value = draft.max_model_calls
  maxRounds.value = draft.max_rounds
  needsApproval.value = draft.require_approval
  openComposer()
  void nextTick(() => { if (advanced.value) advanced.value.open = true })
}
function openComposer() {
  detach()
  running.value = null
  selected.value = ''
  events.value = []
  error.value = ''
  showReport.value = false
  rememberRun('')
  view.value = 'research'
  void nextTick(() => questionInput.value?.focus())
}
function toggleSidebar() { sidebarVisible.value = !sidebarVisible.value }
async function openSubmitted(id: string) {
  if (busy.value || !await canLeaveSettings()) return
  if (library.value && !await library.value.savePending()) return
  clearReceipt()
  await chooseRun(id)
}
function libraryScope() {
  const papers = studyPapers.value
  return {
    library_ids: papers.map(p => p.id),
    pdf_versions: Object.fromEntries(papers.map(p => [p.id, p.digest])),
    library_titles: Object.fromEntries(papers.map(p => [p.id, p.title])),
    retrieval: clientRetrieval(config.value?.retrieval_modes, papers.length),
  }
}
async function focusIssue() {
  const field = formIssue.value?.field
  if (!advanced.value || !field || field === 'service') return
  advanced.value.open = true
  await nextTick()
  advanced.value?.querySelector<HTMLInputElement>(`input[name="${field}"]`)?.focus()
}
function guardBudgetEdit(event: KeyboardEvent) {
  // Enter in a number/date field otherwise implicitly clicks the first submit
  // button, even when the network and cost summary is below the viewport.
  if (event.target instanceof HTMLInputElement && !event.isComposing) event.preventDefault()
}
async function start() {
  const study = output.value === 'study'
  const topic = output.value === 'report' && topicStudy.value
  if (invalidScope.value) {
    error.value = '请重新选择可用的论文来源和排序方式。'
    return
  }
  if (busy.value || submissionLocked.value || !question.value.trim() || !modelReady.value || (!study && !sourcesReady.value)) return
  if (formIssue.value) {
    await focusIssue()
    return
  }
  if (study && (studyPapers.value.length < 1 || studyPapers.value.length > 3)) {
    void picker.value?.open()
    return
  }
  busy.value = true
  error.value = ''
  try {
    const run = await submitRun('/api/runs', {
      question: question.value, mode: 'live', output: study ? 'report' : output.value, report_language: language.value,
      topic_study: topic || undefined,
      ...(study ? libraryScope() : conditions.value),
      max_tools: maxTools.value, max_rounds: maxRounds.value, max_model_calls: maxModels.value,
      require_approval: needsApproval.value, allow_external: true,
    })
    if (!run) return
    question.value = ''
    resetFilters()
    if (study) studyPapers.value = []
    if (view.value === 'research' && !selected.value) await chooseRun(run.run_id)
    void reloadRuns()
  } catch (reason) { error.value = (reason as Error).message }
  finally { busy.value = false }
}
async function runAction(action: 'cancel' | 'resume', decision?: Decision) {
  const id = selected.value
  if (!id || busy.value || (action === 'resume' && !canResume.value)) return
  busy.value = true
  error.value = ''
  try {
    await post(`/api/runs/${id}/${action}`, action === 'resume' ? { decision, allow_external: running.value?.mode !== 'offline' } : {})
    if (selected.value === id && action === 'resume') watchRun(id)
    await syncRun(id)
  } catch (reason) {
    if (selected.value === id) error.value = (reason as Error).message
  }
  finally { busy.value = false }
}
function explanationDraft() {
  return document.querySelector<HTMLTextAreaElement>('dialog[open].explain textarea:not([readonly])')?.value.trim()
}
function hasEdits() {
  if (recovery.value) return recovery.value.length > 0
  return !!(submissionLocked.value || library.value?.editing || settings.value?.editing || question.value.trim() ||
      studyDraft.value || drafts.editing.value || hasExplanation() || hasPaperChat() || explanationDraft() || busy.value || deleting.value)
}
function checkForEdits(event: Event) {
  if (hasEdits()) {
    event.preventDefault()
    if (event.type === 'beforeunload') (event as BeforeUnloadEvent).returnValue = true
  }
}
function disconnected() {
  if (recovery.value) return
  // Explicit allowlist only. Never enumerate settings, passwords or API headers.
  const entries = library.value?.recoveryText() ?? []
  if (question.value.trim()) entries.push({ label: '研究问题', text: question.value })
  if (studyDraft.value) entries.push({ label: '指定论文', text: studyDraft.value })
  const full = drafts.state.fullText
  if (full) entries.push({ label: '全文研究问题', text: full.text })
  for (const [id, item] of drafts.state.followups) {
    entries.push({ label: '报告追问 · ' + id.slice(0, 8), text: item.text })
  }
  const explanation = explanationDraft()
  if (explanation) entries.push({ label: 'PDF 解读问题', text: explanation })
  entries.push(...explanationRecovery(), ...chatRecovery())
  settingsInterrupted.value = !!settings.value?.editing
  recovery.value = entries
  detach()
  disconnectEngine()
}
function saveCurrent() {
  if (reloading.value || recovery.value || document.querySelector('dialog[open]')) return
  if (view.value === 'library') void library.value?.savePending()
  if (view.value === 'settings') settings.value?.saveIfReady()
}
function handleKeys(event: KeyboardEvent) {
  if (event.defaultPrevented || event.isComposing || event.repeat || event.altKey || event.shiftKey ||
      !event.metaKey && !event.ctrlKey || document.querySelector('dialog[open]')) return
  if (event.key.toLowerCase() === 's' && (view.value === 'library' || view.value === 'settings')) {
    event.preventDefault()
    saveCurrent()
  } else if (isFindKey(event)) {
    if (view.value === 'history' && history.value?.focusSearch(event.target)) event.preventDefault()
    if (view.value === 'library' && library.value?.focusSearch(event.target)) event.preventDefault()
  }
}
async function loadStartup() {
  if (initializing.value || connectionLoaded.value || recovery.value) return
  initializing.value = true
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), 12_000)
  try {
    const options = { signal: controller.signal, cache: 'no-store' } as const
    const [limits, connection] = await Promise.all([
      api<Config>('/api/config', options), api<ConnectionProfile>('/api/preferences', options),
    ])
    if (controller.signal.aborted || recovery.value || !limits?.mode) return
    updateProfile(connection)
    config.value = limits
    maxTools.value = limits.default_tools ?? maxTools.value
    maxModels.value = limits.max_model_calls ?? maxModels.value
    maxRounds.value = limits.default_rounds ?? maxRounds.value
    if (view.value === 'research' && !question.value && !selected.value && connection.editable && !modelReady.value) {
      await openSettings()
    }
  } catch {
    // Keep the retry control independent of any errors from reading local history.
    controller.abort()
  } finally {
    window.clearTimeout(timer)
    initializing.value = false
  }
}
onMounted(async () => {
  window.researchOSCloseState = () => closeState(hasEdits, () => !!recovery.value)
  window.addEventListener('researchos:disconnected', disconnected)
  window.addEventListener('researchos:connection-stale', staleConnection)
  window.addEventListener('researchos:save', saveCurrent)
  window.addEventListener('researchos:query-close', checkForEdits)
  window.addEventListener('beforeunload', checkForEdits)
  window.addEventListener('keydown', handleKeys)
  window.addEventListener('focus', refreshLibraryConfig)
  window.addEventListener('researchos:new', newRun)
  window.addEventListener('researchos:sidebar', toggleSidebar)
  window.addEventListener('researchos:settings', openSettings)
  await loadStartup()
  const stored = storedRun()
  if (stored && view.value === 'research' && !selected.value) void chooseRun(stored)
})
onUnmounted(() => {
  delete window.researchOSCloseState
  window.removeEventListener('researchos:disconnected', disconnected)
  window.removeEventListener('researchos:connection-stale', staleConnection)
  window.removeEventListener('researchos:save', saveCurrent)
  window.removeEventListener('researchos:query-close', checkForEdits)
  window.removeEventListener('beforeunload', checkForEdits)
  window.removeEventListener('keydown', handleKeys)
  window.removeEventListener('focus', refreshLibraryConfig)
  detach()
  window.removeEventListener('researchos:new', newRun)
  window.removeEventListener('researchos:sidebar', toggleSidebar)
  window.removeEventListener('researchos:settings', openSettings)
})
</script>

<template>
  <RecoveryPage v-if="recovery" :entries="recovery" :settings-changed="settingsInterrupted" />
  <div v-else class="shell" :class="{ 'sidebar-collapsed': !sidebarVisible }">
    <aside v-show="sidebarVisible" id="workbench-sidebar" class="sidebar">
      <button class="brand" type="button" aria-label="ResearchOS 首页" @click="newRun">
        <span class="brand-symbol"><BookOpen :size="21" /></span><span>ResearchOS</span>
      </button>
      <nav class="nav" aria-label="主导航">
        <button :class="{ selected: navigation === 'research' }" :aria-current="navigation === 'research' ? 'page' : undefined"
          @click="newRun"><Plus :size="18" />新建研究</button>
        <button :class="{ selected: navigation === 'history' }" :aria-current="navigation === 'history' ? 'page' : undefined"
          @click="openHistory"><History :size="18" />研究历史</button>
        <button :class="{ selected: navigation === 'library' }" :aria-current="navigation === 'library' ? 'page' : undefined"
          @click="openLibrary()"><Library :size="18" />论文库</button>
      </nav>
      <nav class="nav settings-nav" aria-label="应用设置">
        <button :class="{ selected: navigation === 'settings' }" :aria-current="navigation === 'settings' ? 'page' : undefined"
          @click="openSettings"><Settings2 :size="18" />设置</button>
      </nav>
    </aside>
    <main class="main">
      <header class="page-header">
        <div class="header-title">
          <button class="icon-button sidebar-toggle" aria-controls="workbench-sidebar" :aria-expanded="sidebarVisible"
            :aria-label="sidebarVisible ? '隐藏边栏' : '显示边栏'" @click="toggleSidebar"><PanelLeft :size="19" /></button>
          <h1 v-if="!composing">{{ title }}</h1>
        </div>
        <button v-if="composing && modelReady" class="model-link" type="button" title="模型设置" @click="openSettings">
          <Cpu :size="16" /><span>{{ profile?.model }}</span><ChevronRight :size="14" />
        </button>
        <button v-if="view === 'research' && selected" class="button secondary" @click="openHistory">研究历史</button>
        <button v-if="view === 'library' && selected && showReport" class="button secondary" @click="backToReport">返回报告</button>
      </header>

      <SubmissionNotice v-if="needsReceipt" @open="openSubmitted" @history="openHistory" />
      <div v-if="!connectionLoaded" class="notice import-row global-notice" role="status">
        <span v-if="initializing">正在载入连接设置与研究上限…</span>
        <template v-else>
          <span>未能载入连接设置与研究上限，联网操作已暂停。仍可查看本地记录、阅读 PDF 和保存笔记。</span>
          <button class="button secondary compact" @click="loadStartup">重新载入配置</button>
        </template>
      </div>
      <p v-if="error" class="notice danger global-notice" role="alert">{{ error }}</p>
      <div v-if="connectionStale" class="notice import-row global-notice" role="status">
        <span>连接设置已变化。请重新载入并核对模型和资料来源，应用不会自动重试。</span>
        <button class="button secondary compact" :disabled="reloading || settings?.busy" @click="reloadConnection">重新载入设置</button>
      </div>
      <section v-if="profile && !modelReady && view === 'settings'" class="local-guide" aria-labelledby="local-heading">
        <BookOpen :size="21" />
        <div>
          <h2 id="local-heading">本机阅读 PDF</h2>
          <p id="local-privacy" class="muted">无需配置模型，阅读、查找和笔记均在本机完成。</p>
        </div>
        <button type="button" class="button compact secondary" aria-describedby="local-privacy"
          :disabled="settings?.busy || reloading" @click="openLibrary('', undefined, true)">前往导入 <ArrowRight :size="14" /></button>
      </section>
      <ConnectionSettings v-if="view === 'settings' && profile" ref="settings" :inert="reloading"
        :profile="profile" @update="updateProfile" />
      <PaperLibrary v-else-if="view === 'library'" ref="library" :target="selectedPaper" :guide-import="guideImport"
        :model="modelReady ? profile?.model : undefined" :endpoint="profile?.base_url" :config="config"
        @settings="openSettings" @started="chooseRun" />

      <ResearchHistory v-else-if="view === 'history'" ref="history"
        v-model:query="historyQuery" v-model:page="historyPage" v-model:state="historyStatus" v-model:source="historySource"
        @open="(id, direct) => chooseRun(id, undefined, direct)" @remove="askToDelete" />

      <section v-else-if="composing" class="composer-page">
        <div class="composer-heading">
          <h1>{{ title }}</h1>
          <ResearchMark />
        </div>
        <form class="card composer" :inert="busy" :aria-busy="busy" @submit.prevent="start">
          <div class="research-outputs" role="group" aria-label="研究类型">
            <button type="button" class="mode-button" :aria-pressed="output === 'report'" @click="output = 'report'">
              <FileText :size="17" />研究报告
            </button>
            <button type="button" class="mode-button" :aria-pressed="output === 'literature'" @click="output = 'literature'">
              <Search :size="17" />论文检索
            </button>
            <button type="button" class="mode-button" :aria-pressed="output === 'study'" @click="output = 'study'">
              <BookOpenCheck :size="17" />指定论文全文研究<span v-if="studyPapers.length" class="selection-count" aria-hidden="true">{{ studyPapers.length }}</span>
            </button>
          </div>
          <div class="form-content">
            <textarea id="question" ref="questionInput" v-model="question" required maxlength="4000"
              aria-label="研究问题" :placeholder="prompts[output]" rows="4"></textarea>
            <StudyPicker v-if="output === 'study'" ref="picker" v-model="studyPapers" :suggestions="suggestions"
              @confirmed="suggestions = []; error = ''" @library="openLibrary()" />
            <div class="composer-options">
              <label v-if="output === 'report' && modelReady && sourcesReady" class="check-row topic-option"
                title="先探索方向，再查找原作和反例">
                <input v-model="topicStudy" type="checkbox">
                开放主题研究（实验）
              </label>
              <details ref="advanced" class="advanced-options" @keydown.enter="guardBudgetEdit">
                <summary><SlidersHorizontal :size="15" />高级选项<ChevronDown :size="14" /></summary>
                <div class="settings-fields">
                  <label v-if="output !== 'study'">起始日期<input v-model="filter.from" name="from" type="date" min="1800-01-01" max="2100-12-31" @input="filter.years = null"></label>
                  <label v-if="output !== 'study'">结束日期<input v-model="filter.until" name="until" type="date" min="1800-01-01" max="2100-12-31" @input="filter.years = null"></label>
                  <label v-if="output !== 'study'">论文来源
                    <select v-model="scope">
                      <option value="enabled">当前已启用来源</option>
                      <option value="search_arxiv" :disabled="!profile?.arxiv_enabled">仅 arXiv</option>
                      <option value="search_openalex" :disabled="!profile?.openalex_enabled">仅 OpenAlex</option>
                      <option value="both" :disabled="!profile?.arxiv_enabled || !profile?.openalex_enabled">arXiv 与 OpenAlex</option>
                    </select>
                  </label>
                  <label v-if="output !== 'study'">论文排序
                    <select v-model="filter.order">
                      <option value="auto">自动判断</option><option value="relevance">相关性</option><option value="recent">发表时间</option>
                      <option v-if="profile?.openalex_enabled || filter.order === 'citations'" :disabled="!profile?.openalex_enabled" value="citations">OpenAlex 引用次数</option>
                    </select>
                  </label>
                  <label>报告语言<select v-model="language"><option value="zh">中文</option><option value="en">English</option></select></label>
                </div>
                <div class="limits">
                  <label>检索上限<input v-model.number="maxTools" name="tools" type="number" min="1" :max="config?.max_tools ?? 18" required></label>
                  <label>总轮次<input v-model.number="maxRounds" name="rounds" type="number" min="1" :max="config?.round_limit ?? 6" required></label>
                  <label>模型请求上限<input v-model.number="maxModels" name="models" type="number"
                    :disabled="formIssue?.field === 'service'" :min="Math.min(4, config?.max_model_calls ?? 24)"
                    :max="config?.max_model_calls ?? 24" required></label>
                </div>
                <label class="check-row"><input v-model="needsApproval" type="checkbox">补检前等待我的批准</label>
                <p v-if="filter.years" class="muted">修改日期后将替换原报告的年份范围。</p>
              </details>
            </div>
            <div v-if="formIssue" id="composer-issue" class="notice danger control-actions" role="alert"
              :tabindex="formIssue.field === 'service' ? 0 : undefined">
              <span>{{ formIssue.message }}</span>
              <button v-if="formIssue.field !== 'service'" type="button" class="text-button" @click="focusIssue">修改高级选项</button>
            </div>
            <p v-if="invalidScope && modelReady" id="source-issue" class="notice danger" role="alert">
              {{ sourcesReady ? '请在高级选项中重新选择论文来源或排序方式。' : '请先在设置中启用论文来源。' }}
            </p>
            <div class="start-row">
              <button v-if="profile && !modelReady" type="button" class="text-button local-link" title="导入本机 PDF，无需配置模型" @click="openLibrary('', undefined, true)">
                <BookOpen :size="16" />前往导入<span aria-hidden="true">PDF</span>
              </button>
              <button v-if="profile && !modelReady" type="button" class="button primary" @click="openSettings">
                连接模型 <ArrowRight :size="17" />
              </button>
              <button v-else class="button primary" type="submit" :aria-describedby="formIssue ? 'composer-issue' : invalidScope ? 'source-issue' : undefined"
                :disabled="busy || submissionLocked || !!formIssue || !modelReady || !question.trim() || invalidScope || (output === 'study' && !studyPapers.length)">
                开始研究 <ArrowRight :size="17" />
              </button>
            </div>
          </div>
        </form>
      </section>

      <section v-else-if="view === 'research' && selected" class="research-detail">
        <div v-if="running" class="detail-heading">
          <h2 v-if="!showReport">{{ running.question }}</h2>
          <div class="control-actions">
            <button v-if="reusable" type="button" class="button secondary compact"
              :disabled="busy || submissionLocked || composerDraft || !modelReady || !sourcesReady"
              aria-describedby="reuse-info" @click="reuseTopic">沿用条件新建</button>
            <button v-if="running.parent_run_id" class="button secondary compact" :disabled="busy"
              @click="openParent(running.parent_run_id)">返回原报告</button>
            <button class="button secondary compact" :aria-pressed="!showReport" @click="showReport = false">研究进度</button>
            <button v-if="running.report_ready" class="button secondary compact" :aria-pressed="showReport" @click="showReport = true">打开报告</button>
          </div>
        </div>
        <p v-if="reusable" id="reuse-info" class="muted">{{ studyDraft ? '请到「新建研究」查看已选论文。' :
          composerDraft ? '已有未提交的研究草稿，请先处理。' :
          !modelReady || !sourcesReady ? '请先在设置中配置模型和论文来源。' : '沿用条件只填写草稿。确认开始后按当前模型单独计费。' }}</p>
        <RunUsage v-if="showReport && running" :run="running" report />
        <ReportView v-if="showReport" :run-id="selected" :ready="running?.report_ready ?? false"
          :run-question="running?.question"
          :study-revision="running?.study_revision" :topic-run="topicRun" :events="events"
          :model="modelReady ? profile?.model : undefined" @open-library="openLibrary" @started="chooseRun">
          <template #reading="{ report }">
            <TopicReading v-if="topicRun && report.mode === 'live' && report.status === topicRun.status && report.question === topicRun.question"
              :history-only="!canReadCandidates(topicRun, report.leads?.length)"
              :key="topicRun.run_id" :run-id="topicRun.run_id" :question="topicRun.question"
              :has-draft="composerDraft" :locked="busy || submissionLocked" @prepare="prepareStudy" />
          </template>
        </ReportView>
        <RunTimeline v-else :run="running" :events="events" :connected="connected">
          <section v-if="running && (running.error || active || running.status === 'awaiting_approval' || running.status === 'incomplete')"
            class="controls" aria-label="运行控制">
            <p v-if="running.error" class="notice danger">{{ running.error.message }}</p>
            <template v-if="running.status === 'awaiting_approval' && !running.cancel_requested">
              <p class="approval-note">{{ running.approval?.description || '补充检索需要审批。' }}</p>
              <p id="approval-scope" class="approval-scope">
                <template v-if="running.topic_study && running.gap?.suggested_query">
                  下一项查询为「{{ running.gap.suggested_query.terms.join(' ') }}」。批准后，本次研究在剩余额度内继续补检。
                </template>
                拒绝补检只会跳过补充检索，<template v-if="running.mode === 'live'">后续写作和核验仍可能调用模型并产生费用。</template><template v-else>研究会继续生成报告。</template>
                如需中止，请选择「停止后续调用」。
              </p>
              <div class="control-actions">
                <button class="button primary" aria-describedby="approval-scope" :disabled="busy || !canResume" @click="runAction('resume', 'approve')">批准补检</button>
                <button class="button secondary" aria-describedby="approval-scope" :disabled="busy || !canResume" @click="runAction('resume', 'deny')">拒绝补检</button>
              </div>
            </template>
            <div v-if="running.status === 'incomplete' || (running.status === 'awaiting_approval' && running.cancel_requested)" class="control-actions">
              <p v-if="running.mode === 'live' && !running.cancel_requested" class="approval-scope">恢复后可能继续调用模型并产生费用。</p>
              <button class="button secondary" :disabled="busy || !canResume" @click="runAction('resume')">恢复运行</button>
            </div>
            <button v-if="(active || running.status === 'awaiting_approval') && !running.cancel_requested" class="text-button cancel" :disabled="busy" @click="runAction('cancel')">停止后续调用</button>
            <p v-if="running.cancel_requested" class="muted">已请求停止后续调用。</p>
          </section>
        </RunTimeline>
      </section>
    </main>
    <dialog ref="discardDialog" class="confirm-dialog" aria-labelledby="discard-heading">
      <h2 id="discard-heading">放弃未保存的设置？</h2>
      <p>离开后，刚才填写的连接和资料范围将不会保存。</p>
      <form method="dialog" class="control-actions">
        <button class="button secondary" autofocus value="cancel">继续编辑</button>
        <button class="button danger" value="discard">放弃修改</button>
      </form>
    </dialog>
    <dialog ref="deleteDialog" class="confirm-dialog" aria-labelledby="delete-heading" @cancel="deleting && $event.preventDefault()">
      <h2 id="delete-heading">删除这条研究记录？</h2>
      <p v-if="deletion" class="delete-question">{{ deletion.question }}</p>
      <p v-if="deletion && drafts.state.followups.has(deletion.run_id)">未发送的追问草稿也会删除。</p>
      <p>这会永久删除这项研究的本地报告、引用、对话和运行记录。</p>
      <p v-if="deletionError" class="notice danger" role="alert">{{ deletionError }}</p>
      <div class="control-actions">
        <button class="button secondary" autofocus :disabled="deleting" @click="deleteDialog?.close()">取消</button>
        <button class="button danger" :disabled="deleting" @click="deleteRun">确认删除</button>
      </div>
    </dialog>
  </div>
</template>

<style scoped>
.local-guide { display: flex; align-items: center; gap: 14px; padding: 15px 20px; margin-bottom: 18px; background: var(--tint); color: var(--accent); border-radius: 12px; }
.local-guide h2 { font-size: 15px; }
.local-guide p { margin-top: 3px; }
.local-guide button { margin-left: auto; }
.local-guide svg, .model-link svg { flex: none; }
.model-link { display: flex; align-items: center; gap: 8px; min-width: 0; padding: 8px 10px; border: 1px solid var(--edge); border-radius: 9px; background: var(--surface); font-size: 13px; }
.model-link svg { color: var(--accent); }
.model-link span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.model-link:hover { background: var(--field); }
.composer-page { max-width: 788px; margin: clamp(16px, 10vh, 118px) auto 0; }
.composer-heading { display: flex; justify-content: space-between; align-items: end; padding-inline: 4px 22px; }
.composer-heading h1 { font-size: clamp(26px, 2.5vw, 34px); font-weight: 650; line-height: 1.25; margin-bottom: 20px; }
.composer { border-radius: 18px; box-shadow: 0 4px 10px #17192305, 0 12px 42px #1719230a; }
.research-outputs { display: flex; align-items: stretch; gap: 28px; border-bottom: 1px solid var(--line); padding-inline: 26px; }
.mode-button { display: inline-flex; justify-content: center; align-items: center; gap: 8px; min-height: 56px; padding: 2px 2px 0; background: transparent; border: none; border-bottom: 2px solid transparent; color: var(--muted); font-size: 14px; }
.mode-button[aria-pressed=true] { border-color: currentColor; color: var(--accent); font-weight: 600; }
.mode-button:hover { color: var(--accent); }
.composer .form-content { padding: 18px 26px 21px; gap: 16px; grid-template-columns: minmax(0, 1fr); }
#question { border: 0; border-radius: 5px; padding: 3px 0; min-height: 130px; background: transparent; font-size: 16px; line-height: 1.7; }
#question:focus { outline: none; }
.composer:has(#question:focus) { border-color: var(--accent); box-shadow: 0 0 0 3px var(--tint); }
.selection-count { background: var(--tint); color: var(--accent); padding: 1px 6px; border-radius: 6px; font-size: 12px; }
.composer-options { display: grid; align-items: start; }
.topic-option, .advanced-options { grid-area: 1 / 1; color: var(--muted); font-size: 13px; }
.topic-option { position: relative; z-index: 1; justify-self: start; min-height: 34px; font-weight: 500; }
.advanced-options { min-width: 0; color: var(--text); }
.advanced-options summary { display: flex; align-items: center; gap: 6px; list-style: none; width: max-content; min-height: 34px; margin-left: auto; color: var(--muted); font-weight: 500; }
.advanced-options summary::-webkit-details-marker { display: none; }
.advanced-options[open] summary, .advanced-options summary:hover, .topic-option:has(:checked) { color: var(--accent); }
.advanced-options[open] summary svg:last-child { transform: rotate(180deg); }
.advanced-options .settings-fields { padding-top: 16px; border-top: 1px solid var(--line); }
.start-row { border-top: 1px solid var(--line); padding-top: 18px; }
.start-row .primary { margin-left: auto; padding-inline: 18px; min-height: 42px; font-size: 14px; }
.local-link { font-size: 13px; }
@media (max-height: 780px), (max-width: 900px) {
  .composer-page { margin-top: 12px; }
  .composer-heading svg { width: 130px; }
}
@media (max-width: 700px) {
  .composer-heading { padding-inline: 4px 8px; }
  .composer-heading h1 { margin-bottom: 12px; }
  .composer .form-content { padding: 14px 16px 16px; gap: 12px; }
  .research-outputs { gap: 0; padding-inline: 12px; justify-content: space-between; }
  .mode-button { min-height: 48px; gap: 4px; font-size: 13px; }
  .local-guide { padding: 12px; gap: 9px; }
  .local-guide > svg { display: none; }
  .local-guide button { padding-inline: 9px; }
  .start-row { flex-wrap: nowrap; gap: 6px; padding-top: 14px; }
  .start-row .primary { min-height: 44px; padding-inline: 12px; }
  .topic-option, .advanced-options summary, .local-link { min-height: 44px; }
}
@media (max-width: 440px) {
  .mode-button svg { display: none; }
  #question { min-height: 98px; font-size: 15px; }
  .topic-option, .advanced-options { font-size: 12px; }
}
@media (max-width: 355px) {
  .mode-button { font-size: 12px; }
  .advanced-options summary svg:first-child { display: none; }
  .topic-option { gap: 4px; }
}
</style>
