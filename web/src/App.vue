<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { ArrowRight, History, Library, Network, PanelLeft, Plus, Settings2, Trash2 } from 'lucide-vue-next'
import { api, post, type Config, type ConnectionProfile, type Decision, type JobListItem, type Run, type TraceEvent } from './api'
import { isActive, label, mergeEvents } from './display'
import RunTimeline from './components/RunTimeline.vue'
import ReportView from './components/ReportView.vue'
import ConnectionSettings from './components/ConnectionSettings.vue'
import PaperLibrary from './components/PaperLibrary.vue'

type View = 'research' | 'history' | 'library' | 'settings'
const view = ref<View>('research')
const library = ref<InstanceType<typeof PaperLibrary>>()
const selectedPaper = ref('')
const sidebarVisible = ref(true)
const questionInput = ref<HTMLTextAreaElement | null>(null)
const profile = ref<ConnectionProfile | null>(null)
const config = ref<Config | null>(null)
const showReport = ref(false)
const question = ref('')
const output = ref<'report' | 'literature'>('report')
const firstDate = ref('')
const lastDate = ref('')
const paperSort = ref<'auto' | 'relevance' | 'recent' | 'citations'>('auto')
const language = ref<'zh' | 'en'>('zh')
const paperSources = ref(['search_arxiv'])
const maxTools = ref(12)
const maxRounds = ref(4)
const maxModels = ref(24)
const needsApproval = ref(false)
const resumeConsent = ref(false)
const busy = ref(false)
const running = ref<Run | null>(null)
const selected = ref('')
const recent = ref<JobListItem[]>([])
const historyQuery = ref('')
const historyPage = ref(0)
let historyTicket = 0
const deleteDialog = ref<HTMLDialogElement | null>(null)
const deletion = ref<JobListItem | null>(null)
const deleting = ref(false)
const deletionError = ref('')
const events = ref<TraceEvent[]>([])
const connected = ref(false)
const error = ref('')
const active = computed(() => isActive(running.value?.status))
const title = computed(() => ({ research: selected.value ? '研究详情' : '新建研究', history: '研究历史', library: '论文库', settings: '设置' })[view.value])
let source: EventSource | undefined
let refreshTimer: number | undefined

async function reloadRuns() {
  const ticket = ++historyTicket
  try {
    const params = new URLSearchParams({ q: historyQuery.value, limit: '30', offset: String(historyPage.value * 30) })
    const result = await api<JobListItem[]>('/api/runs?' + params.toString())
    if (ticket === historyTicket) recent.value = result
  } catch (reason) {
    if (ticket === historyTicket) error.value = (reason as Error).message
  }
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
    if (selected.value === target.run_id) {
      detach()
      selected.value = ''
      running.value = null
      events.value = []
      showReport.value = false
    }
    if (sessionStorage.getItem('researchos.run') === target.run_id) {
      sessionStorage.removeItem('researchos.run')
    }
    deleteDialog.value?.close()
    if (recent.value.length === 1 && historyPage.value > 0) historyPage.value--
    await reloadRuns()
  } catch (reason) {
    deletionError.value = (reason as Error).message
    await reloadRuns()
  } finally { deleting.value = false }
}
function openLibrary(id = '') {
  if (view.value === 'library') return
  selectedPaper.value = id
  view.value = 'library'
}
async function backToReport() {
  if (await library.value?.savePending()) view.value = 'research'
}
async function openHistory() {
  if (library.value && !await library.value.savePending()) return
  view.value = 'history'
  historyPage.value = 0
  void reloadRuns()
}
async function openSettings() {
  if (library.value && !await library.value.savePending()) return
  view.value = 'settings'
}
function updateProfile(value: ConnectionProfile) {
  profile.value = value
  paperSources.value = value.openalex_enabled ? ['search_arxiv', 'search_openalex'] : ['search_arxiv']
}
async function syncRun(id: string) {
  if (!id) return
  try {
    const result = await api<Run>(`/api/runs/${id}`)
    if (selected.value === id) running.value = result
  } catch (reason) {
    if (selected.value === id) error.value = (reason as Error).message
  }
}
function detach() {
  source?.close()
  source = undefined
  connected.value = false
  if (refreshTimer !== undefined) window.clearTimeout(refreshTimer)
  refreshTimer = undefined
}
function watchRun(id: string) {
  detach()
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
async function chooseRun(id: string) {
  detach()
  error.value = ''
  selected.value = id
  showReport.value = false
  view.value = 'research'
  running.value = null
  events.value = []
  resumeConsent.value = false
  if (!id) return
  sessionStorage.setItem('researchos.run', id)
  await syncRun(id)
  if (selected.value === id) watchRun(id)
}
async function newRun() {
  if (library.value && !await library.value.savePending()) return
  detach()
  running.value = null
  selected.value = ''
  events.value = []
  error.value = ''
  question.value = ''
  showReport.value = false
  firstDate.value = lastDate.value = ''
  resumeConsent.value = false
  sessionStorage.removeItem('researchos.run')
  view.value = 'research'
  void nextTick(() => questionInput.value?.focus())
}
function toggleSidebar() { sidebarVisible.value = !sidebarVisible.value }
async function start() {
  if (busy.value || !question.value.trim() || !profile.value?.has_key || !paperSources.value.length) return
  if ((firstDate.value === '') !== (lastDate.value === '')) {
    error.value = '请同时填写起始日期和结束日期'
    return
  }
  busy.value = true
  error.value = ''
  try {
    const run = await post<{ run_id: string }>('/api/runs', {
      question: question.value, mode: 'live', output: output.value, report_language: language.value,
      paper_sources: paperSources.value,
      paper_sort: paperSort.value === 'auto' || (paperSort.value === 'citations' && !paperSources.value.includes('search_openalex')) ? undefined : paperSort.value,
      publication_dates: firstDate.value && lastDate.value ? [firstDate.value, lastDate.value] : null,
      max_tools: maxTools.value, max_rounds: maxRounds.value, max_model_calls: maxModels.value,
      require_approval: needsApproval.value, allow_external: true,
    })
    await chooseRun(run.run_id)
    void reloadRuns()
  } catch (reason) { error.value = (reason as Error).message }
  finally { busy.value = false }
}
async function runAction(action: 'cancel' | 'resume', decision?: Decision) {
  const id = selected.value
  if (!id || busy.value) return
  busy.value = true
  error.value = ''
  try {
    await post(`/api/runs/${id}/${action}`, action === 'resume' ? { decision, allow_external: resumeConsent.value } : {})
    await syncRun(id)
    if (selected.value === id && action === 'resume') watchRun(id)
  } catch (reason) { error.value = (reason as Error).message }
  finally { busy.value = false }
}
onMounted(async () => {
  window.addEventListener('researchos:new', newRun)
  window.addEventListener('researchos:sidebar', toggleSidebar)
  window.addEventListener('researchos:settings', openSettings)
  try {
    const [limits, connection] = await Promise.all([api<Config>('/api/config'), api<ConnectionProfile>('/api/preferences')])
    config.value = limits
    maxTools.value = limits.default_tools
    maxModels.value = limits.max_model_calls
    maxRounds.value = limits.default_rounds
    updateProfile(connection)
    if (connection.editable && !connection.has_key) openSettings()
  } catch (reason) { error.value = (reason as Error).message }
  const stored = sessionStorage.getItem('researchos.run')
  if (stored && view.value === 'research' && !selected.value) void chooseRun(stored)
})
onUnmounted(() => {
  detach()
  window.removeEventListener('researchos:new', newRun)
  window.removeEventListener('researchos:sidebar', toggleSidebar)
  window.removeEventListener('researchos:settings', openSettings)
})
</script>

<template>
  <div class="shell" :class="{ 'sidebar-collapsed': !sidebarVisible }">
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

      <p v-if="error" class="notice danger global-notice" role="alert">{{ error }}</p>
      <ConnectionSettings v-if="view === 'settings' && profile" :profile="profile" @update="updateProfile" />
      <PaperLibrary v-else-if="view === 'library'" ref="library" :initial-id="selectedPaper" />

      <section v-else-if="view === 'history'" class="card history-page" aria-label="研究记录">
        <label class="history-search">搜索研究问题
          <input v-model="historyQuery" type="search" maxlength="4000" placeholder="输入关键词"
            @input="historyPage = 0; reloadRuns()">
        </label>
        <p v-if="!recent.length" class="empty-state">暂无匹配的研究记录。</p>
        <div v-for="run in recent" :key="run.run_id" class="history-row">
          <button class="history-item" @click="chooseRun(run.run_id)">
            <span>{{ run.question || '研究任务' }}</span>
            <small>{{ label(run.status) }}<template v-if="run.model"> · {{ run.model }}</template><template v-if="run.finished_at"> · {{ new Date(run.finished_at).toLocaleString('zh-CN') }}</template></small>
          </button>
          <button class="icon-button history-delete" aria-label="删除记录" title="删除记录"
            :disabled="isActive(run.status)" @click="askToDelete(run)"><Trash2 :size="17" /></button>
        </div>
        <div v-if="recent.length === 30 || historyPage > 0" class="control-actions">
          <button class="button secondary compact" :disabled="historyPage === 0" @click="historyPage--; reloadRuns()">上一页</button>
          <button class="button secondary compact" :disabled="recent.length < 30" @click="historyPage++; reloadRuns()">下一页</button>
        </div>
      </section>

      <section v-else-if="view === 'research' && !selected" class="composer-page">
        <div v-if="profile && !profile.has_key" class="notice import-row">
          <span>配置模型 API 后即可发起研究。</span>
          <button class="button secondary compact" @click="openSettings">连接模型</button>
        </div>
        <form class="card composer" @submit.prevent="start">
          <div class="form-content">
            <label for="question">研究问题</label>
            <textarea id="question" ref="questionInput" v-model="question" required maxlength="4000"
              placeholder="输入要查找的论文主题或你想核查的问题" rows="5"></textarea>
            <fieldset>
              <legend>交付物</legend>
              <div class="mode-list research-outputs">
                <button type="button" class="mode-button" :aria-pressed="output === 'report'" @click="output = 'report'">研究报告</button>
                <button type="button" class="mode-button" :aria-pressed="output === 'literature'" @click="output = 'literature'">论文检索</button>
              </div>
            </fieldset>
            <div v-if="profile?.has_key" class="tag-row"><span class="tag">{{ profile.model }}</span>
              <span class="muted">两种任务均用模型规划检索并分析论文。</span></div>
            <fieldset>
              <legend>资料范围</legend>
              <div class="control-actions">
                <label class="check-row"><input v-model="paperSources" type="checkbox" value="search_arxiv">arXiv</label>
                <label v-if="profile?.openalex_enabled" class="check-row"><input v-model="paperSources" type="checkbox" value="search_openalex">OpenAlex</label>
                <button v-else type="button" class="text-button" @click="openSettings">配置 OpenAlex</button>
              </div>
            </fieldset>
            <details class="advanced-options">
              <summary>高级选项</summary>
              <div class="settings-fields">
                <label>起始日期<input v-model="firstDate" type="date" min="1800-01-01" max="2100-12-31"></label>
                <label>结束日期<input v-model="lastDate" type="date" min="1800-01-01" max="2100-12-31"></label>
                <label>论文排序
                  <select v-model="paperSort">
                    <option value="auto">自动判断</option><option value="relevance">相关性</option><option value="recent">发表时间</option>
                    <option v-if="paperSources.includes('search_openalex')" value="citations">OpenAlex 引用次数</option>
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
            </details>
            <div class="start-row">
              <p class="muted">开始研究后，模型服务会接收问题和论文片段。资料服务会接收检索词。模型调用可能计费。</p>
              <button class="button primary" type="submit" :disabled="busy || !profile?.has_key || !question.trim() || !paperSources.length">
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
            <button class="button secondary compact" :aria-pressed="!showReport" @click="showReport = false">研究进度</button>
            <button v-if="running.report_ready" class="button secondary compact" :aria-pressed="showReport" @click="showReport = true">打开报告</button>
          </div>
        </div>
        <ReportView v-if="showReport" :run-id="selected" :ready="running?.report_ready ?? false" @open-library="openLibrary" />
        <template v-else>
          <RunTimeline :run="running" :events="events" :connected="connected" />
          <section v-if="running && (running.error || active || running.status === 'awaiting_approval' || running.status === 'incomplete')"
            class="card controls" aria-label="运行控制">
            <p v-if="running.error" class="notice danger">{{ running.error.message }}</p>
            <template v-if="running.status === 'awaiting_approval' && !running.cancel_requested">
              <p class="approval-note">{{ running.approval?.description || '补充检索需要审批。' }}</p>
              <label v-if="running.mode !== 'offline'" class="check-row"><input v-model="resumeConsent" type="checkbox">允许继续当前联网运行</label>
              <div class="control-actions">
                <button class="button primary" :disabled="busy || (running.mode !== 'offline' && !resumeConsent)" @click="runAction('resume', 'approve')">批准补检</button>
                <button class="button secondary" :disabled="busy || (running.mode !== 'offline' && !resumeConsent)" @click="runAction('resume', 'deny')">拒绝补检</button>
              </div>
            </template>
            <div v-if="running.status === 'incomplete' || (running.status === 'awaiting_approval' && running.cancel_requested)" class="control-actions">
              <label v-if="running.mode !== 'offline'" class="check-row"><input v-model="resumeConsent" type="checkbox">允许继续当前联网运行</label>
              <button class="button secondary" :disabled="busy || (running.mode !== 'offline' && !resumeConsent)" @click="runAction('resume')">恢复运行</button>
            </div>
            <button v-if="(active || running.status === 'awaiting_approval') && !running.cancel_requested" class="text-button cancel" :disabled="busy" @click="runAction('cancel')">停止后续调用</button>
            <p v-if="running.cancel_requested" class="muted">已请求停止后续调用。</p>
          </section>
        </template>
      </section>
    </main>
    <dialog ref="deleteDialog" class="confirm-dialog" aria-labelledby="delete-heading" @cancel="deleting && $event.preventDefault()">
      <h2 id="delete-heading">删除这条研究记录？</h2>
      <p v-if="deletion" class="delete-question">{{ deletion.question }}</p>
      <p>这会永久删除这项研究的本地报告、引用、对话和运行记录。</p>
      <p v-if="deletionError" class="notice danger" role="alert">{{ deletionError }}</p>
      <div class="control-actions">
        <button class="button secondary" autofocus :disabled="deleting" @click="deleteDialog?.close()">取消</button>
        <button class="button danger" :disabled="deleting" @click="deleteRun">确认删除</button>
      </div>
    </dialog>
  </div>
</template>
