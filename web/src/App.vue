<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { ArrowDownRight, ArrowRight, BarChart3, BookOpen, CircleHelp, FlaskConical, Network, PanelLeft, Plus, RotateCw, Search } from 'lucide-vue-next'
import { api, post, type Config, type Decision, type JobListItem, type Mode, type Run, type TraceEvent } from './api'
import { example, isActive, label, mergeEvents, modeLabel, modes } from './display'
import RunTimeline from './components/RunTimeline.vue'
import ReportView from './components/ReportView.vue'
import EvaluationView from './components/EvaluationView.vue'

type View = 'research' | 'report' | 'evaluation'
const links = [
  { id: 'research' as const, title: '研究工作台', icon: Search },
  { id: 'report' as const, title: '报告查看', icon: BookOpen },
  { id: 'evaluation' as const, title: '评测结果', icon: BarChart3 },
]
const view = ref<View>('research')
const sidebarVisible = ref(true)
const desktop = ref(false)
const questionInput = ref<HTMLTextAreaElement | null>(null)
const mode = ref<Mode>('offline')
const question = ref(example)
const maxTools = ref(6)
const maxRounds = ref(2)
const maxModels = ref(12)
const needsApproval = ref(false)
const externalConsent = ref(false)
const resumeConsent = ref(false)
const busy = ref(false)
const running = ref<Run | null>(null)
const selected = ref('')
const recent = ref<JobListItem[]>([])
const events = ref<TraceEvent[]>([])
const connected = ref(false)
const error = ref('')
const activeMode = computed(() => modes.find(item => item.id === mode.value))
const active = computed(() => isActive(running.value?.status))
const title = computed(() => links.find(link => link.id === view.value)?.title)
let source: EventSource | undefined
let refreshTimer: number | undefined

async function reloadRuns() {
  try { recent.value = await api<JobListItem[]>('/api/runs') }
  catch (reason) { error.value = (reason as Error).message }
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
  running.value = null
  events.value = []
  resumeConsent.value = false
  if (!id) return
  sessionStorage.setItem('researchos.run', id)
  await syncRun(id)
  if (selected.value === id) watchRun(id)
}
function newRun() {
  detach()
  running.value = null
  selected.value = ''
  events.value = []
  error.value = ''
  externalConsent.value = false
  resumeConsent.value = false
  sessionStorage.removeItem('researchos.run')
  view.value = 'research'
  void nextTick(() => questionInput.value?.focus())
}
function toggleSidebar() { sidebarVisible.value = !sidebarVisible.value }
function chooseMode(value: Mode) {
  mode.value = value
  externalConsent.value = false
}
async function start() {
  if (busy.value || !question.value.trim() || (mode.value !== 'offline' && !externalConsent.value)) return
  busy.value = true
  error.value = ''
  try {
    const run = await post<{ run_id: string }>('/api/runs', {
      question: question.value, mode: mode.value, max_tools: maxTools.value, max_rounds: maxRounds.value,
      max_model_calls: maxModels.value, require_approval: needsApproval.value, allow_external: externalConsent.value,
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
  try {
    const config = await api<Config>('/api/config')
    desktop.value = config.desktop === true
    maxTools.value = Math.min(6, config.max_tools)
    maxModels.value = Math.min(12, config.max_model_calls)
    maxRounds.value = Math.min(2, config.max_rounds)
  } catch (reason) { error.value = (reason as Error).message }
  await reloadRuns()
  const stored = sessionStorage.getItem('researchos.run')
  if (stored && !selected.value && recent.value.some(item => item.run_id === stored)) void chooseRun(stored)
})
onUnmounted(() => {
  detach()
  window.removeEventListener('researchos:new', newRun)
  window.removeEventListener('researchos:sidebar', toggleSidebar)
})
</script>

<template>
  <div class="shell" :class="{ 'sidebar-collapsed': !sidebarVisible }">
    <aside v-show="sidebarVisible" id="workbench-sidebar" class="sidebar">
      <div class="sidebar-top">
        <button class="brand" type="button" aria-label="ResearchOS 首页" @click="view = 'research'"><span class="brand-symbol"><Network :size="19" /></span><span>ResearchOS</span></button>
        <button class="new-button" @click="newRun"><Plus :size="17" /> 新建研究</button>
      </div>
      <nav class="nav" aria-label="主导航">
        <button v-for="item in links" :key="item.id" :aria-current="item.id === view ? 'page' : undefined"
          :class="{ selected: item.id === view }" @click="view = item.id">
          <component :is="item.icon" :size="18" /><span>{{ item.title }}</span>
        </button>
      </nav>
      <div class="history">
        <div class="history-head"><h2>近期运行</h2><button class="icon-button" aria-label="刷新运行" @click="reloadRuns"><RotateCw :size="14" /></button></div>
        <button v-for="run in recent.slice(0, 8)" :key="run.run_id" class="history-item" :class="{ chosen: selected === run.run_id }"
          @click="chooseRun(run.run_id); view = 'research'">
          <span>{{ run.question || '研究运行' }}</span><small>{{ modeLabel(run.mode) }} · {{ label(run.status) }}</small>
        </button>
        <p v-if="!recent.length">暂无运行记录</p>
      </div>
      <div class="sidebar-footer"><span></span>{{ desktop ? 'macOS 本地应用' : '本机工作台' }}</div>
    </aside>
    <main class="main">
      <header class="page-header">
        <div class="header-title">
          <button class="icon-button sidebar-toggle" aria-controls="workbench-sidebar" :aria-expanded="sidebarVisible"
            :aria-label="sidebarVisible ? '隐藏边栏' : '显示边栏'" @click="toggleSidebar"><PanelLeft :size="19" /></button>
          <h1>{{ title }}</h1>
        </div>
        <button v-if="view === 'research' && running?.report_ready" class="button secondary" @click="view = 'report'">打开报告 <ArrowRight :size="16" /></button>
      </header>
      <p v-if="error" class="notice danger global-notice" role="alert">{{ error }}</p>
      <div v-if="view === 'research'" class="workspace">
        <div class="work-column">
          <form class="card composer" @submit.prevent="start">
            <div class="card-header">
              <div class="card-icon"><FlaskConical :size="19" /></div>
              <div class="heading-content"><h2>发起研究</h2></div>
            </div>
            <div class="form-content">
              <div class="field-heading"><label for="question">研究问题</label><button type="button" class="text-button" @click="question = example">载入样例 <ArrowDownRight :size="14" /></button></div>
              <textarea id="question" ref="questionInput" v-model="question" required maxlength="4000" placeholder="输入你要研究的问题" rows="4"></textarea>
              <fieldset>
                <legend>运行模式</legend>
                <div class="mode-list">
                  <button v-for="item in modes" :key="item.id" type="button" class="mode-button"
                    :aria-pressed="mode === item.id" @click="chooseMode(item.id)">{{ item.title }}</button>
                </div>
                <p class="mode-hint"><CircleHelp :size="14" />{{ activeMode?.hint }}</p>
              </fieldset>
              <div class="limits">
                <label for="max-tools">检索上限<input id="max-tools" v-model.number="maxTools" type="number" min="1" max="18" required></label>
                <label for="max-rounds">总轮次<input id="max-rounds" v-model.number="maxRounds" type="number" min="1" max="3" required></label>
                <label v-if="mode === 'live'" for="max-models">模型请求上限<input id="max-models" v-model.number="maxModels" type="number" min="4" max="24" required></label>
              </div>
              <div class="check-row"><input id="approval" v-model="needsApproval" type="checkbox"><label for="approval">补检前等待我的批准</label></div>
              <div v-if="mode !== 'offline'" class="check-row outbound"><input id="consent" v-model="externalConsent" type="checkbox"><label for="consent">允许向外部服务发送问题、查询或论文摘要，接受所选预算。</label></div>
              <button class="button primary start" type="submit" :disabled="busy || !question.trim() || (mode !== 'offline' && !externalConsent)">
                <span>开始研究</span><ArrowRight :size="17" />
              </button>
            </div>
          </form>
          <section v-if="running" class="card controls" aria-label="运行控制">
            <div class="controls-head"><h2>当前运行</h2><span class="tag">{{ modeLabel(running.mode) }}</span></div>
            <p class="run-question">{{ running.question }}</p>
            <p v-if="running.error" class="notice danger">{{ running.error.message }}</p>
            <template v-if="running.status === 'awaiting_approval'">
              <p class="approval-note">{{ running.approval?.description || '补充检索需要审批。' }}</p>
              <div v-if="running.mode !== 'offline'" class="check-row"><input id="resume-consent" v-model="resumeConsent" type="checkbox"><label for="resume-consent">允许继续当前联网运行</label></div>
              <div class="control-actions" v-if="!running.cancel_requested">
                <button class="button primary" :disabled="busy || (running.mode !== 'offline' && !resumeConsent)" @click="runAction('resume', 'approve')">批准补检</button>
                <button class="button secondary" :disabled="busy || (running.mode !== 'offline' && !resumeConsent)" @click="runAction('resume', 'deny')">拒绝补检</button>
              </div>
            </template>
            <div v-if="running.status === 'incomplete' || (running.status === 'awaiting_approval' && running.cancel_requested)" class="control-actions">
              <label v-if="running.status === 'incomplete' && running.mode !== 'offline'" class="check-row"><input v-model="resumeConsent" type="checkbox">允许继续当前联网运行</label>
              <button class="button secondary" :disabled="busy || (running.mode !== 'offline' && !resumeConsent)" @click="runAction('resume')">恢复运行</button>
            </div>
            <button v-if="(active || running.status === 'awaiting_approval') && !running.cancel_requested" class="text-button cancel" :disabled="busy" @click="runAction('cancel')">取消运行</button>
            <p v-if="running.cancel_requested" class="muted">已请求停止后续调用。</p>
          </section>
        </div>
        <RunTimeline :run="running" :events="events" :connected="connected" />
      </div>
      <ReportView v-else-if="view === 'report'" :run-id="selected" :ready="running?.report_ready ?? false" />
      <EvaluationView v-else />
    </main>
  </div>
</template>
