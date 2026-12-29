<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, provide, ref } from 'vue'
import { createDrafts, draftsKey } from './drafts'
import { bindConnection, connectionLoaded, disconnectEngine } from './api'
import { closeState, rememberRun, storedRun, type RecoveryText } from './desktopSession'
import { explanationRecovery, hasExplanation } from './pdfExplanation'
import RecoveryPage from './components/RecoveryPage.vue'
import SubmissionNotice from './components/SubmissionNotice.vue'
import { clearReceipt, needsReceipt, submissionLocked, submitRun } from './submission'
import { ArrowRight, History, Library, Network, PanelLeft, Plus, Settings2 } from 'lucide-vue-next'
import { api, ApiError, post, type Config, type ConnectionProfile, type Decision, type JobListItem, type Run, type TraceEvent } from './api'
import { isActive, mergeEvents } from './display'
import { isFindKey } from './findKeys'
import RunTimeline from './components/RunTimeline.vue'
import RunUsage from './components/RunUsage.vue'
import ReportView from './components/ReportView.vue'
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
const selectedPaper = ref('')
const sidebarVisible = ref(true)
const questionInput = ref<HTMLTextAreaElement | null>(null)
const profile = ref<ConnectionProfile | null>(null)
const connectionStale = ref(false)
const reloading = ref(false)
const initializing = ref(false)
const config = ref<Config | null>(null)
const showReport = ref(false)
const question = ref('')
const output = ref<'report' | 'literature' | 'study'>('report')
const studyIdentifiers = ref('')
const studyPapers = computed(() => studyIdentifiers.value.split(/\r?\n/).map(id => id.trim()).filter(Boolean))
const allowOpenPdf = ref(false)
const adaptiveStudy = ref(false)
const firstDate = ref('')
const lastDate = ref('')
const paperSort = ref<'auto' | 'relevance' | 'recent' | 'citations'>('auto')
const language = ref<'zh' | 'en'>('zh')
const maxTools = ref(12)
const maxRounds = ref(4)
const maxModels = ref(24)
const needsApproval = ref(false)
const busy = ref(false)
const running = ref<Run | null>(null)
const selected = ref('')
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
const canResume = computed(() => running.value?.mode === 'offline' || connectionLoaded.value)
const modelReady = computed(() => !!(profile.value?.has_key && profile.value.model))
const sourcesReady = computed(() => !!(profile.value?.arxiv_enabled || profile.value?.openalex_enabled))
const modelHost = computed(() => {
  try { return profile.value ? new URL(profile.value.base_url).host : '' }
  catch { return '' }
})
const title = computed(() => ({ research: selected.value ? '研究详情' : '新建研究', history: '研究历史', library: '论文库', settings: '设置' })[view.value])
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
async function openLibrary(id = '') {
  if (view.value === 'library' || !await canLeaveSettings()) return
  selectedPaper.value = id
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
async function start() {
  const study = output.value === 'study'
  if (busy.value || submissionLocked.value || !question.value.trim() || !modelReady.value || (!study && !sourcesReady.value)) return
  if (study && (studyPapers.value.length < 1 || studyPapers.value.length > 3)) {
    error.value = '请填写 1 至 3 个论文标识，每行一个。'
    return
  }
  if (!study && (firstDate.value === '') !== (lastDate.value === '')) {
    error.value = '请同时填写起始日期和结束日期'
    return
  }
  busy.value = true
  error.value = ''
  try {
    const run = await submitRun('/api/runs', {
      question: question.value, mode: 'live', output: study ? 'report' : output.value, report_language: language.value,
      paper_study: study ? {
        identifiers: studyPapers.value, allow_download: allowOpenPdf.value, adaptive: adaptiveStudy.value || undefined,
        sources: [profile.value?.arxiv_enabled ? 'search_arxiv' : null,
          profile.value?.openalex_enabled ? 'search_openalex' : null].filter(Boolean),
      } : undefined,
      paper_sort: study || paperSort.value === 'auto' || (paperSort.value === 'citations' && !profile.value?.openalex_enabled) ? undefined : paperSort.value,
      publication_dates: !study && firstDate.value && lastDate.value ? [firstDate.value, lastDate.value] : null,
      max_tools: maxTools.value, max_rounds: maxRounds.value, max_model_calls: maxModels.value,
      require_approval: needsApproval.value, allow_external: true,
    })
    if (!run) return
    question.value = ''
    if (study) {
      studyIdentifiers.value = ''
      allowOpenPdf.value = false
      adaptiveStudy.value = false
    }
    firstDate.value = lastDate.value = ''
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
        <button :class="{ selected: view === 'research' }" @click="newRun"><Plus :size="18" />新建研究</button>
        <button :class="{ selected: view === 'history' }" @click="openHistory"><History :size="18" />研究历史</button>
        <button :class="{ selected: view === 'library' }" @click="openLibrary()"><Library :size="18" />论文库</button>
      </nav>
      <nav class="nav settings-nav" aria-label="应用设置">
        <button :class="{ selected: view === 'settings' }" @click="openSettings"><Settings2 :size="18" />设置</button>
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
      <ConnectionSettings v-if="view === 'settings' && profile" ref="settings" :inert="reloading"
        :profile="profile" @update="updateProfile" />
      <PaperLibrary v-else-if="view === 'library'" ref="library" :initial-id="selectedPaper"
        :model="modelReady ? profile?.model : undefined" :endpoint="profile?.base_url" :config="config"
        @settings="openSettings" @started="chooseRun" />

      <ResearchHistory v-else-if="view === 'history'" ref="history"
        v-model:query="historyQuery" v-model:page="historyPage" v-model:state="historyStatus" v-model:source="historySource"
        @open="(id, direct) => chooseRun(id, undefined, direct)" @remove="askToDelete" />

      <section v-else-if="view === 'research' && !selected" class="composer-page">
        <div v-if="profile && !modelReady" class="notice import-row">
          <span>{{ profile.has_key ? '选择并保存模型后即可发起研究。' : '配置模型 API 后即可发起研究。' }}</span>
          <button class="button secondary compact" @click="openSettings">连接模型</button>
        </div>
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
            <template v-if="output === 'study'">
              <label for="study-papers">指定论文</label>
              <textarea id="study-papers" v-model="studyIdentifiers" rows="3" maxlength="1540" required
                placeholder="填写 1 至 3 篇论文的 arXiv ID 或 DOI，每行一个"></textarea>
              <button v-if="!question.trim() && !studyIdentifiers.trim()" type="button" class="text-button"
                @click="fillStudyExample">填入 ReAct 与 Reflexion 示例</button>
              <label class="check-row"><input v-model="allowOpenPdf" type="checkbox">允许获取缺失的开放 PDF</label>
              <p class="muted">已启用的文献源接收论文标识，{{ modelHost || '模型服务' }} 接收研究问题、论文标题与相关正文片段。匹配的论文保存在本机论文库。</p>
              <p class="muted">获取全文与本机检索共用 {{ maxTools }} 次额度，其中最多 {{ Math.max(0, maxTools - 1) }} 次可用于联网。</p>
            </template>
            <div v-if="modelReady && profile" class="tag-row"><span class="tag">{{ profile.model }}</span></div>
            <details class="advanced-options">
              <summary>高级选项</summary>
              <div class="settings-fields">
                <label v-if="output !== 'study'">起始日期<input v-model="firstDate" type="date" min="1800-01-01" max="2100-12-31"></label>
                <label v-if="output !== 'study'">结束日期<input v-model="lastDate" type="date" min="1800-01-01" max="2100-12-31"></label>
                <label v-if="output !== 'study'">论文排序
                  <select v-model="paperSort">
                    <option value="auto">自动判断</option><option value="relevance">相关性</option><option value="recent">发表时间</option>
                    <option v-if="profile?.openalex_enabled" value="citations">OpenAlex 引用次数</option>
                  </select>
                </label>
                <label>报告语言<select v-model="language"><option value="zh">中文</option><option value="en">English</option></select></label>
              </div>
              <div class="limits">
                <label>检索上限<input v-model.number="maxTools" type="number" min="1" :max="config?.max_tools ?? 18" required></label>
                <label>总轮次<input v-model.number="maxRounds" type="number" min="1" :max="config?.round_limit ?? 6" required></label>
                <label>模型请求上限<input v-model.number="maxModels" type="number" min="4" :max="config?.max_model_calls ?? 24" required></label>
              </div>
              <label class="check-row"><input v-model="needsApproval" type="checkbox">补检前等待我的批准</label>
              <label v-if="output === 'study'" class="check-row"><input v-model="adaptiveStudy" type="checkbox">使用动态研究策略（实验）</label>
            </details>
            <div class="start-row">
              <span v-if="modelReady" class="muted">最多 {{ maxModels }} 次模型请求，可能产生费用。</span>
              <button class="button primary" type="submit" :disabled="busy || submissionLocked || !modelReady || !question.trim() || (output === 'study' ? !studyPapers.length : !sourcesReady)">
                开始研究 <ArrowRight :size="17" />
              </button>
            </div>
          </div>
        </form>
      </section>

      <section v-else-if="view === 'research' && selected" class="research-detail">
        <div v-if="running" class="detail-heading">
          <h2>{{ running.question }}</h2>
          <div class="control-actions">
            <button v-if="running.parent_run_id" class="button secondary compact" :disabled="busy"
              @click="openParent(running.parent_run_id)">返回原报告</button>
            <button class="button secondary compact" :aria-pressed="!showReport" @click="showReport = false">研究进度</button>
            <button v-if="running.report_ready" class="button secondary compact" :aria-pressed="showReport" @click="showReport = true">打开报告</button>
          </div>
        </div>
        <RunUsage v-if="showReport && running" :run="running" report />
        <ReportView v-if="showReport" :run-id="selected" :ready="running?.report_ready ?? false"
          :study-revision="running?.study_revision"
          :model="modelReady ? profile?.model : undefined" @open-library="openLibrary" @started="chooseRun" />
        <RunTimeline v-else :run="running" :events="events" :connected="connected">
          <section v-if="running && (running.error || active || running.status === 'awaiting_approval' || running.status === 'incomplete')"
            class="controls" aria-label="运行控制">
            <p v-if="running.error" class="notice danger">{{ running.error.message }}</p>
            <template v-if="running.status === 'awaiting_approval' && !running.cancel_requested">
              <p class="approval-note">{{ running.approval?.description || '补充检索需要审批。' }}</p>
              <p id="approval-scope" class="approval-scope">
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
