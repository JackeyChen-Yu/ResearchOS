<script setup lang="ts">
import { canReadCandidates, topicDraft } from './topicDraft'
import { useComposerScope } from './composerScope'
import { composerIssue } from './composerBudget'
import type { LibraryTarget } from './localLookup'
import { computed, nextTick, onMounted, onUnmounted, provide, ref, watch } from 'vue'
import { createDrafts, draftsKey } from './drafts'
import { bindConnection, connectionLoaded, disconnectEngine } from './api'
import { closeState, rememberRun, storedRun, type RecoveryText } from './desktopSession'
import { explanationRecovery, hasExplanation } from './pdfExplanation'
import RecoveryPage from './components/RecoveryPage.vue'
import SubmissionNotice from './components/SubmissionNotice.vue'
import { clearReceipt, needsReceipt, submissionLocked, submitRun } from './submission'
import { ArrowRight, BookOpen, History, Library, Network, PanelLeft, Plus, Settings2 } from 'lucide-vue-next'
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
const { output, topicStudy, scope, filter, sources, sourceNames, invalidScope, conditions, resetFilters } = useComposerScope(profile)
const advanced = ref<HTMLDetailsElement>()
const studyInput = ref<HTMLTextAreaElement>()
const studyIdentifiers = ref('')
const studyPapers = computed(() => studyIdentifiers.value.split(/\r?\n/).map(id => id.trim()).filter(Boolean))
const allowOpenPdf = ref(false)
const language = ref<'zh' | 'en'>('zh')
const maxTools = ref(12)
const maxRounds = ref(4)
const maxModels = ref(24)
const needsApproval = ref(false)
const busy = ref(false)
const running = ref<Run | null>(null)
const selected = ref('')
// Retain text in this window. Download consent applies only to the current
// papers, connection and uninterrupted visit to the study form.
watch([output, view, selected, studyIdentifiers, profile, scope], () => { allowOpenPdf.value = false }, { flush: 'sync' })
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
const composerDraft = computed(() => !!(question.value.trim() || studyIdentifiers.value.trim() || filter.value.from || filter.value.until))
const reusable = computed(() => selected.value === running.value?.run_id ? topicDraft(running.value) : null)
const canResume = computed(() => running.value?.mode === 'offline' || connectionLoaded.value)
const modelReady = computed(() => !!(profile.value?.has_key && profile.value.model))
const sourcesReady = computed(() => !!(profile.value?.arxiv_enabled || profile.value?.openalex_enabled))
const modelHost = computed(() => {
  try { return profile.value ? new URL(profile.value.base_url).host : '' }
  catch { return '' }
})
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
  // Start a draft only. Consent to fetch missing PDFs belongs to a single study.
  output.value = 'study'
  topicStudy.value = false
  question.value = run.question
  studyIdentifiers.value = identifiers.join('\n')
  allowOpenPdf.value = false
  openComposer()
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
  allowOpenPdf.value = false
  openComposer()
  void nextTick(() => { if (advanced.value) advanced.value.open = true })
}
function openComposer() {
  allowOpenPdf.value = false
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
function fillStudyExample() {
  studyIdentifiers.value = '2210.03629\n2303.11366'
  question.value = '对比 ReAct 和 Reflexion 怎样使用环境反馈，以及反馈能否在不同尝试之间保留。请引用两篇论文的方法段落说明差异。'
}
async function viewIdentifiers() {
  output.value = 'study'
  await nextTick()
  studyInput.value?.focus()
}
async function clearIdentifiers() {
  studyIdentifiers.value = ''
  await nextTick()
  const target = studyInput.value ?? questionInput.value
  target?.focus()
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
    error.value = '请填写 1 至 3 个论文标识，每行一个。'
    studyInput.value?.focus()
    return
  }
  busy.value = true
  error.value = ''
  try {
    const run = await submitRun('/api/runs', {
      question: question.value, mode: 'live', output: study ? 'report' : output.value, report_language: language.value,
      topic_study: topic || undefined,
      ...conditions.value,
      paper_study: study ? {
        identifiers: studyPapers.value, allow_download: allowOpenPdf.value,
        procedure_focus: true,
        sources: sources.value,
      } : undefined,
      max_tools: maxTools.value, max_rounds: maxRounds.value, max_model_calls: maxModels.value,
      require_approval: needsApproval.value, allow_external: true,
    })
    if (!run) return
    question.value = ''
    resetFilters()
    if (study) {
      studyIdentifiers.value = ''
      allowOpenPdf.value = false
    }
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
      studyIdentifiers.value.trim() || drafts.editing.value || hasExplanation() || explanationDraft() || busy.value || deleting.value)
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
  if (studyIdentifiers.value.trim()) entries.push({ label: '指定论文', text: studyIdentifiers.value })
  const full = drafts.state.fullText
  if (full) entries.push({ label: '全文研究问题', text: full.text })
  for (const [id, item] of drafts.state.followups) {
    entries.push({ label: '报告追问 · ' + id.slice(0, 8), text: item.text })
  }
  const explanation = explanationDraft()
  if (explanation) entries.push({ label: 'PDF 解读问题', text: explanation })
  entries.push(...explanationRecovery())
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
        <span class="brand-symbol"><Network :size="19" /></span><span>ResearchOS</span>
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
          <h1>{{ title }}</h1>
        </div>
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
      <section v-if="profile && !modelReady && (view === 'settings' || view === 'research' && !selected)"
        class="card local-guide" aria-labelledby="local-heading">
        <span class="card-icon"><BookOpen :size="19" /></span>
        <div>
          <h2 id="local-heading">在本机阅读 PDF</h2>
          <p id="local-privacy" class="muted">无需配置模型。导入、查找原文和记笔记都在本机完成。</p>
          <p v-if="view === 'research'" class="muted">{{ profile.has_key ? '选择并保存模型后即可发起研究。' : '生成研究报告或联网检索需要连接模型。' }}</p>
        </div>
        <div class="control-actions">
          <button type="button" class="button compact primary" aria-describedby="local-privacy"
            :disabled="settings?.busy || reloading" @click="openLibrary('', undefined, true)">前往导入 <ArrowRight :size="14" /></button>
          <button v-if="view === 'research'" type="button" class="button secondary compact" @click="openSettings">连接模型</button>
        </div>
      </section>
      <ConnectionSettings v-if="view === 'settings' && profile" ref="settings" :inert="reloading"
        :profile="profile" @update="updateProfile" />
      <PaperLibrary v-else-if="view === 'library'" ref="library" :target="selectedPaper" :guide-import="guideImport"
        :model="modelReady ? profile?.model : undefined" :endpoint="profile?.base_url" :config="config"
        @settings="openSettings" @started="chooseRun" />

      <ResearchHistory v-else-if="view === 'history'" ref="history"
        v-model:query="historyQuery" v-model:page="historyPage" v-model:state="historyStatus" v-model:source="historySource"
        @open="(id, direct) => chooseRun(id, undefined, direct)" @remove="askToDelete" />

      <section v-else-if="view === 'research' && !selected" class="composer-page">
        <form class="card composer" :inert="busy" :aria-busy="busy" @submit.prevent="start">
          <div class="form-content">
            <label for="question">研究问题</label>
            <textarea id="question" ref="questionInput" v-model="question" required maxlength="4000"
              placeholder="输入要查找的论文主题或你想核查的问题" rows="5"></textarea>
            <fieldset>
              <legend>交付物</legend>
              <div class="mode-list research-outputs">
                <button type="button" class="mode-button" :aria-pressed="output === 'report'" @click="output = 'report'">研究报告</button>
                <button type="button" class="mode-button" :aria-pressed="output === 'literature'" @click="output = 'literature'">论文检索</button>
                <button type="button" class="mode-button" :aria-pressed="output === 'study'" @click="output = 'study'">指定论文全文研究</button>
              </div>
            </fieldset>
            <div v-if="output !== 'study' && studyPapers.length" class="notice control-actions">
              <span>有 {{ studyPapers.length }} 个论文标识留在本窗口，不随本次研究提交。</span>
              <button class="text-button" type="button" @click="viewIdentifiers">查看标识</button>
              <button class="text-button" type="button" @click="clearIdentifiers">清除标识</button>
            </div>
            <div v-if="output === 'report' && modelReady && sourcesReady" class="topic-option">
              <label class="check-row">
                <input v-model="topicStudy" type="checkbox" :aria-describedby="topicStudy ? 'topic-scope' : undefined">
                开放主题研究（实验）
              </label>
              <p v-if="topicStudy" class="muted">先探索研究方向，再按需找原作和反例。</p>
            </div>
            <template v-if="output === 'study'">
              <div class="control-actions">
                <label for="study-papers">指定论文</label>
                <button v-if="studyPapers.length" class="text-button" type="button" @click="clearIdentifiers">清除标识</button>
              </div>
              <textarea id="study-papers" ref="studyInput" v-model="studyIdentifiers" rows="3" maxlength="1540" required
                placeholder="填写 1 至 3 篇论文的 arXiv ID 或 DOI，每行一个"></textarea>
              <button v-if="!question.trim() && !studyIdentifiers.trim()" type="button" class="text-button"
                @click="fillStudyExample">填入 ReAct 与 Reflexion 示例</button>
              <label class="check-row"><input v-model="allowOpenPdf" type="checkbox">允许获取缺失的开放 PDF</label>
            </template>
            <details ref="advanced" class="advanced-options" @keydown.enter="guardBudgetEdit">
              <summary>高级选项</summary>
              <div class="settings-fields">
                <label v-if="output !== 'study'">起始日期<input v-model="filter.from" name="from" type="date" min="1800-01-01" max="2100-12-31" @input="filter.years = null"></label>
                <label v-if="output !== 'study'">结束日期<input v-model="filter.until" name="until" type="date" min="1800-01-01" max="2100-12-31" @input="filter.years = null"></label>
                <label>论文来源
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
              <p class="muted">切换交付物会保留来源限制、预算和补检审批。发表时间与排序分别设置。</p>
              <p v-if="filter.years" class="muted">沿用原报告的发表年份范围。修改日期后将按具体日期过滤。</p>
            </details>
            <div v-if="formIssue" id="composer-issue" class="notice danger control-actions" role="alert"
              :tabindex="formIssue.field === 'service' ? 0 : undefined">
              <span>{{ formIssue.message }}</span>
              <button v-if="formIssue.field !== 'service'" type="button" class="text-button" @click="focusIssue">修改高级选项</button>
            </div>
            <section v-if="modelReady && profile" class="muted" aria-label="本次研究范围">
              <p v-if="invalidScope" id="topic-scope" class="notice danger" role="alert">
                {{ sourcesReady ? '原来源未启用或与排序不兼容。请在高级选项中重新选择论文来源和排序方式。' : '请先在设置中启用论文来源。' }}
              </p>
              <div v-else id="topic-scope" class="composer-scope">
                <p v-if="output === 'study'">
                  <template v-if="sourceNames">
                    {{ sourceNames }} 可接收论文标识。<template v-if="sources.length === 1">{{ sources[0] === 'search_arxiv' ? '普通 DOI 仅匹配本机原文。' : 'arXiv 标识仅匹配本机原文。' }}</template>
                  </template><template v-else>仅匹配本机论文。</template>
                  匹配的论文保存在本机论文库。
                  <template v-if="allowOpenPdf">允许向开放全文来源发送标识并下载缺失的 PDF。</template>
                  <template v-else>不下载 PDF。</template>
                </p>
                <p v-else>
                  {{ sourceNames }} 可接收检索词与筛选条件。仅查论文索引与摘要，不下载 PDF。
                  <template v-if="filter.order === 'citations'">按引用次数排序时仅查 OpenAlex。</template>
                  <template v-else-if="filter.order === 'recent'">按发表时间排序。</template>
                  <template v-else-if="filter.order === 'relevance'">按相关性排序。</template>
                  <strong v-if="filter.years">发表年份 {{ filter.years[0] }} 至 {{ filter.years[1] }}。</strong>
                  <strong v-else-if="filter.from && filter.until">发表日期 {{ filter.from }} 至 {{ filter.until }}。</strong>
                </p>
                <p><span class="tag">{{ profile.model }}</span>
                  {{ modelHost || '模型服务' }} 接收问题、{{ output === 'study' ? '论文标题、相关正文与表格片段' : '论文信息与摘要片段' }}及研究核验内容。
                </p>
                <p v-if="!formIssue">
                  <template v-if="output === 'study'">全文获取与本机检索共 {{ maxTools }} 次额度，其中联网最多 {{ Math.max(0, maxTools - 1) }} 次，共 {{ maxRounds }} 轮。</template>
                  <template v-else>最多检索 {{ maxTools }} 次，共 {{ maxRounds }} 轮。</template>
                  <template v-if="config?.max_estimated_tokens">Token 估算上限 {{ config.max_estimated_tokens.toLocaleString('zh-CN') }}。</template>
                  {{ needsApproval ? '补检前等待批准。' : '允许自动补检。' }}
                  <template v-if="language === 'en'">英文报告。</template>
                </p>
              </div>
            </section>
            <div class="start-row">
              <span v-if="modelReady && !formIssue" id="composer-cost" class="muted">最多 {{ maxModels }} 次模型请求，可能产生费用。</span>
              <button class="button primary" type="submit" :aria-describedby="formIssue ? 'composer-issue' : modelReady ? 'topic-scope composer-cost' : undefined"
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
        <p v-if="reusable" id="reuse-info" class="muted">{{ studyPapers.length ? '请到「新建研究」查看或清除未提交的论文标识。' :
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
.local-guide { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; gap: 12px; max-width: 880px; padding: 16px 20px; margin-bottom: 16px; }
.local-guide .card-icon { width: 39px; }
.local-guide p { margin-top: 3px; }
@media (max-width: 650px) {
  .local-guide { grid-template-columns: auto minmax(0, 1fr); align-items: start; padding: 14px; gap: 10px; }
  .local-guide .control-actions { grid-column: 2; }
}
.composer-scope { display: grid; gap: 4px; overflow-wrap: anywhere; line-height: 1.7; }
.composer-scope strong { color: var(--text); }
.composer-scope .tag { margin-right: 4px; white-space: normal; }
</style>
