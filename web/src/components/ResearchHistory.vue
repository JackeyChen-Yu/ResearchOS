<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { FileText, History, Library, RefreshCw, Search, Trash2 } from 'lucide-vue-next'
import { api, type JobListItem, type JobState } from '../api'
import { isActive, label, opensReport } from '../display'
import { useDrafts } from '../drafts'
import { focusFind } from '../findKeys'
import PendingDeletions from './PendingDeletions.vue'

const drafts = useDrafts()
const cleanup = ref<InstanceType<typeof PendingDeletions>>()

const emit = defineEmits<{ open: [id: string, report: boolean]; remove: [run: JobListItem] }>()
const query = defineModel<string>('query', { required: true })
const page = defineModel<number>('page', { required: true })
const state = defineModel<string>('state', { required: true })
const source = defineModel<string>('source', { required: true })
const perPage = 30
const sources = { library: '论文库', online: '联网研究', offline: '本地记录' }
const states: JobState[] = ['awaiting_approval', 'incomplete', 'running', 'queued', 'completed', 'partial', 'insufficient_evidence', 'failed']
const search = ref<HTMLInputElement>()
const runs = ref<JobListItem[]>([])
const busy = ref(false)
const failed = ref(false)
const hasMore = ref(false)
const filtered = computed(() => !!(query.value || state.value || source.value))
let delay: number | undefined
let active: AbortController | undefined

function stop() {
  if (delay !== undefined) window.clearTimeout(delay)
  delay = undefined
  active?.abort()
}

async function reload() {
  stop()
  const controller = new AbortController()
  active = controller
  busy.value = true
  failed.value = false
  try {
    // One additional row distinguishes a full final page from a genuine next page.
    const params = new URLSearchParams({ q: query.value.trim(), limit: String(perPage + 1), offset: String(page.value * perPage) })
    if (state.value) params.set('status', state.value)
    if (source.value) params.set('source', source.value)
    const result = await api<JobListItem[]>('/api/runs?' + params, { signal: controller.signal, cache: 'no-store' })
    if (controller.signal.aborted) return
    if (page.value && !result.length) {
      page.value--
      return
    }
    hasMore.value = result.length > perPage
    runs.value = result.slice(0, perPage)
  } catch {
    if (!controller.signal.aborted) {
      failed.value = true
      runs.value = []
      hasMore.value = false
    }
  } finally {
    if (!controller.signal.aborted) busy.value = false
  }
}

function resetFilters() {
  query.value = state.value = source.value = ''
  page.value = 0
  search.value?.focus()
}

function focusSearch(target: EventTarget | null = null) {
  return focusFind(target, search.value)
}
watch([query, state, source], (values, previous) => {
  stop()
  busy.value = true
  runs.value = []
  if (page.value) page.value = 0
  else if (values[0] !== previous[0] && query.value) delay = window.setTimeout(reload, 160)
  else void reload()
})
watch(page, () => { void reload() })
onMounted(reload)
onUnmounted(stop)
function refresh() {
  void cleanup.value?.check()
  return reload()
}
defineExpose({ reload: refresh, focusSearch })
</script>

<template>
  <section class="card history-page" aria-label="研究记录" :aria-busy="busy">
    <div class="history-filters">
      <label class="history-search">
        <Search aria-hidden="true" :size="16" />
        <input ref="search" v-model="query" aria-label="搜索研究问题" type="search" maxlength="4000" aria-keyshortcuts="Meta+f Control+f"
          placeholder="搜索问题或模型" @keydown.enter.prevent="reload">
      </label>
      <select v-model="source" aria-label="按研究来源筛选">
        <option value="">全部来源</option>
        <option v-for="(name, key) in sources" :key="key" :value="key">{{ name }}</option>
      </select>
      <select v-model="state" aria-label="按研究状态筛选">
        <option value="">全部状态</option>
        <option v-for="name in states" :key="name" :value="name">{{ label(name) }}</option>
      </select>
      <button class="icon-button" :disabled="busy" aria-label="刷新研究历史" title="刷新研究历史" @click="refresh">
        <RefreshCw :size="16" />
      </button>
    </div>
    <PendingDeletions ref="cleanup" />
    <div class="controls-head">
      <span role="status" class="muted">
        <template v-if="busy">正在查找…</template>
        <template v-else-if="runs.length">第 {{ page * perPage + 1 }}–{{ page * perPage + runs.length }} 条</template>
      </span>
      <button v-if="filtered" class="text-button" @click="resetFilters">清除筛选</button>
    </div>
    <p v-if="failed" class="notice danger" role="alert">
      无法读取研究历史。<button class="text-button" @click="reload">重试</button>
    </p>
    <p v-else-if="!busy && !runs.length" class="empty-state">
      <component :is="filtered ? Search : History" :size="26" aria-hidden="true" />
      {{ filtered ? '暂无匹配的研究记录。' : '还没有研究记录。' }}
    </p>
    <div v-for="(run, index) in runs" :key="run.run_id" class="history-row">
      <button class="history-item" :disabled="busy" :aria-label="opensReport(run) ? '直接打开报告' : undefined"
        :aria-describedby="opensReport(run) ? 'history-question-' + index + ' history-info-' + index : undefined"
        @click="emit('open', run.run_id, opensReport(run))">
        <span :id="'history-question-' + index">{{ run.question || '研究任务' }}</span>
        <small :id="'history-info-' + index">
          <b :class="run.status">{{ label(run.status) }}</b>
          <span v-if="drafts.state.sending.has(run.run_id)" class="tag">追问发送中</span>
          <span v-else-if="drafts.state.followups.has(run.run_id)" class="tag">追问草稿</span>
          <span v-if="run.source === 'library'"><Library :size="12" /> {{ run.library_count }} 篇 PDF</span>
          <span v-else-if="run.source">{{ sources[run.source] }}</span>
          <span v-if="run.model">{{ run.model }}</span>
          <time v-if="run.finished_at" :datetime="run.finished_at">{{ new Date(run.finished_at).toLocaleString('zh-CN') }}</time>
        </small>
        <span v-if="opensReport(run)" class="open-report" aria-hidden="true"><FileText :size="14" /> 打开报告</span>
      </button>
      <div class="control-actions">
        <button v-if="opensReport(run)" class="text-button" :aria-describedby="'history-question-' + index"
          :disabled="busy" @click="emit('open', run.run_id, false)">查看进度</button>
        <button v-else-if="run.report_ready" class="text-button" :aria-describedby="'history-question-' + index"
          aria-label="直接打开报告" :disabled="busy" @click="emit('open', run.run_id, true)">打开报告</button>
        <button class="icon-button history-delete" aria-label="删除记录" title="删除记录"
          :aria-describedby="'history-question-' + index"
          :disabled="busy || isActive(run.status) || drafts.state.sending.has(run.run_id)" @click="emit('remove', run)"><Trash2 :size="17" /></button>
      </div>
    </div>
    <div v-if="hasMore || page > 0" class="control-actions page-turn">
      <button class="button secondary compact" :disabled="!page || busy" @click="page--">上一页</button>
      <span class="muted">第 {{ page + 1 }} 页</span>
      <button class="button secondary compact" :disabled="!hasMore || busy" @click="page++">下一页</button>
    </div>
  </section>
</template>

<style scoped>
.history-filters { display: grid; grid-template-columns: minmax(0, 1fr) auto auto 32px; gap: 8px; align-items: center; }
.history-search { position: relative; align-items: center; }
.history-search svg { position: absolute; left: 10px; color: var(--muted); pointer-events: none; }
.history-search input { padding-left: 32px; min-width: 0; }
select { background: var(--field); border: 1px solid var(--edge); border-radius: 7px; min-height: 38px; padding-inline: 8px; font-size: 13px; min-width: 0; }
.history-item > span:first-child { font-size: 14px; line-height: 1.5; }
.history-item small { font-size: 12px; display: flex; gap: 0 10px; align-items: center; flex-wrap: wrap; overflow-wrap: anywhere; line-height: 1.85; }
.history-item small span:not(.tag) { font-size: inherit; font-weight: inherit; }
.history-item svg { vertical-align: -2px; }
.history-item b { color: var(--muted); display: inline-flex; gap: 6px; align-items: center; }
.history-item b::before { content: ''; width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
.history-row:last-child { border: 0; }
.empty-state { padding-block: 75px; }
@media (min-width: 901px) {
  .history-item { grid-template-columns: minmax(0, 1fr) auto; align-items: center; column-gap: 15px; }
  .history-item small { grid-column: 1; }
  .history-item .open-report { grid-column: 2; grid-row: 1 / 3; }
}
.history-item .completed { color: var(--success); }
.history-item .incomplete, .history-item .awaiting_approval, .history-item .partial { color: var(--warning); }
.history-item .failed { color: var(--danger); }
.history-item .running { color: var(--accent); }
.page-turn { justify-content: center; margin-top: 8px; }
.history-item .open-report { display: flex; gap: 4px; align-items: center; color: var(--accent); font-size: 12px; }
.history-row .control-actions { gap: 18px; }
.history-row .text-button { min-height: 36px; }
@media (max-width: 900px) {
  .history-filters { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr) 32px; }
  .history-search { grid-column: 1 / -1; }
}
@media (max-width: 500px) {
  .history-page { padding: 12px; }
  .history-page .history-item { padding: 10px 3px; }
  .history-row { grid-template-columns: minmax(0, 1fr); gap: 0; padding-bottom: 6px; }
  .history-row .control-actions { justify-content: space-between; padding-left: 3px; }
  .history-row .history-delete { margin-left: auto; width: 42px; height: 42px; }
}
</style>
