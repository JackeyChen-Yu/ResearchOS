<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ArrowRight, BookOpen, ChevronDown, History } from 'lucide-vue-next'
import { api, type ReadingHistory, type ReadingSuggestion, type ReadingSuggestions } from '../api'
import { displayTitle } from '../libraryIdentity'
import { historyRows, matchingPapers, readingRows, selectionProblem, type ReadingFilter, type ReadingRow } from '../readingSelection'

const props = defineProps<{ runId: string; question: string; hasDraft: boolean; locked: boolean; historyOnly?: boolean }>()
const emit = defineEmits<{ prepare: [runId: string, identifiers: string[]] }>()
const materials: Record<ReadingSuggestion['material'], string> = {
  metadata: '仅题录', abstract: '有摘要', full_text: '有全文证据', snippet: '仅片段',
}
const versions: Record<ReadingSuggestion['version_status'], string> = {
  pinned: '已标明版本', doi: 'DOI', multiple: '多个版本待核对', unknown: '版本待核对', unavailable: '缺少可用标识',
}
const expanded = ref(false)
const loading = ref(false)
const failed = ref(false)
const current = ref<ReadingRow[]>()
const previous = ref<ReadingRow[]>([])
const rows = computed(() => [...(current.value ?? []), ...previous.value])
const history = ref<ReadingHistory>()
const checking = ref(false)
const historyError = ref(false)
const previousTime = computed(() => history.value?.previous_finished_at &&
  new Date(history.value.previous_finished_at).toLocaleString('zh-CN'))
const query = ref('')
const filter = ref<ReadingFilter>('all')
const browse = ref(false)
const inventory = computed(() => rows.value?.some(row => row.additional))
const matches = computed(() => matchingPapers(rows.value ?? [], query.value, filter.value))
const filtered = computed(() => !!query.value.trim() || filter.value !== 'all')
const visible = computed(() => {
  const hits = new Set(matches.value)
  return rows.value?.filter(row => row.selected || (hits.has(row) && (browse.value || filtered.value || !row.additional)))
})
function resetFilter() {
  filter.value = 'all'
  query.value = ''
}
const chosen = computed(() => rows.value?.filter(row => row.selected) ?? [])
const issue = computed(() => selectionProblem(chosen.value))
const ready = computed(() => expanded.value && !props.hasDraft && !props.locked &&
  !!chosen.value.length && !issue.value && !loading.value && !failed.value && !checking.value)
let active: AbortController | undefined
let lookup: AbortController | undefined

function removeHistory() {
  lookup?.abort()
  checking.value = historyError.value = false
  history.value = undefined
  previous.value = []
  if (filter.value === 'previous') resetFilter()
}

function clear() {
  active?.abort()
  expanded.value = loading.value = failed.value = false
  current.value = undefined
  removeHistory()
  browse.value = false
  resetFilter()
}
watch(() => [props.runId, props.question, props.historyOnly], clear, { flush: 'sync' })
onBeforeUnmount(clear)

async function load() {
  if (loading.value) return
  const controller = new AbortController()
  active = controller
  failed.value = false
  loading.value = true
  try {
    const result = await api<ReadingSuggestions>('/api/runs/' + encodeURIComponent(props.runId) + '/reading-suggestions', {
      cache: 'no-store', signal: controller.signal,
    })
    if (!controller.signal.aborted) current.value = readingRows(result, props.runId, props.question)
  } catch {
    if (!controller.signal.aborted) failed.value = true
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}

function toggle() {
  expanded.value = !expanded.value
  if (expanded.value && props.historyOnly && !history.value) {
    current.value = []
    void lookupHistory(false)
  }
  else if (expanded.value && !current.value) void load()
  else if (!expanded.value && loading.value) clear()
  else if (!expanded.value && checking.value) {
    lookup?.abort()
    checking.value = false
  }
}

async function lookupHistory(verify: boolean) {
  if (checking.value || !current.value || !expanded.value) return false
  const controller = new AbortController()
  lookup = controller
  checking.value = true
  historyError.value = false
  try {
    const data = await api<ReadingHistory>('/api/runs/' + encodeURIComponent(props.runId) + '/reading-history', {
      cache: 'no-store', signal: controller.signal,
    })
    if (controller.signal.aborted) return false
    const found = await historyRows(data, current.value, props.runId, props.question)
    if (controller.signal.aborted) return false
    if (verify) {
      if (!history.value?.fingerprint || history.value.fingerprint !== data.fingerprint ||
          !chosen.value.every(row => !row.previous || found.some(p => p.work_id === row.work_id && p.identifier === row.draft))) {
        throw new Error('归档已变化')
      }
    } else {
      history.value = data
      previous.value = found
      if (found.length) {
        query.value = ''
        filter.value = 'previous'
      }
    }
    return true
  } catch {
    if (!controller.signal.aborted) historyError.value = true
    return false
  } finally {
    if (!controller.signal.aborted) checking.value = false
  }
}

async function prepare() {
  if (!ready.value) return
  const id = props.runId
  const identifiers = chosen.value.map(row => row.draft.trim())
  if (chosen.value.some(row => row.previous) && !await lookupHistory(true)) return
  if (!ready.value || id !== props.runId || identifiers.length !== chosen.value.length ||
      !identifiers.every((value, i) => chosen.value[i].draft.trim() === value)) return
  emit('prepare', id, identifiers)
}
</script>

<template>
  <section class="report-section reading" aria-label="全文选读">
    <div class="reading-header">
      <h3><BookOpen :size="17" aria-hidden="true" />全文选读</h3>
      <button class="text-button" type="button" :aria-expanded="expanded" aria-controls="reading-list" @click="toggle">
        {{ historyOnly ? (expanded ? '收起历史引用' : '找回上次引用') : (expanded ? '收起选读建议' : '查看选读建议') }}
        <ChevronDown :size="15" aria-hidden="true" />
      </button>
    </div>
    <div v-show="expanded" id="reading-list" :aria-busy="loading || checking">
      <p v-if="loading" class="muted" role="status">正在读取本次研究的候选论文…</p>
      <p v-else-if="failed" class="notice danger" role="alert">
        未能核对本报告的选读建议。<button class="text-button" type="button" @click="load">重试</button>
      </p>
      <template v-else-if="current">
        <p v-if="!current.length && !historyOnly" class="muted" role="status">这份报告暂时没有可供精读的候选论文。</p>
        <p v-else-if="current.length" class="muted">选 1 至 3 篇，核对论文标识与版本。仅题录的候选缺少摘要，不能据此判断论文结论。</p>
        <div class="history">
          <div class="reading-header">
            <span class="muted"><History :size="14" aria-hidden="true" /> 同题历史 · 仅核对本机范围一致的报告</span>
            <button v-if="!history && (!historyOnly || historyError)" type="button" class="text-button" :disabled="checking" @click="lookupHistory(false)">
              {{ historyOnly ? '重试' : '找回上次引用' }}
            </button>
            <button v-if="history" type="button" class="text-button" :disabled="checking" @click="historyOnly ? clear() : removeHistory()">移除历史候选</button>
          </div>
          <p v-if="checking" role="status" class="muted">正在核对归档与引用版本…</p>
          <p v-else-if="historyError" role="alert" class="warning">未能核对同题归档或引用版本。请刷新报告，或移除历史候选后重试。</p>
          <template v-else-if="history">
            <p v-if="!history.previous_policy" class="muted" role="status">在可核对的本机记录中，未找到更早的同题报告。</p>
            <template v-else>
              <p class="muted" role="status">{{ previousTime }} 的报告中有 {{ previous.length }} 篇引用本次未检出且版本可核对，和本次候选合计最多选 3 篇。</p>
              <p v-if="history.previous_policy !== history.current_policy" class="muted">两次检索策略版本不同（{{ history.previous_policy }} → {{ history.current_policy }}）。</p>
              <p v-if="history.unbound" class="warning">另有 {{ history.unbound }} 篇未能锁定证据版本，请查看旧报告。</p>
              <p v-for="message in history.warnings" :key="message" class="warning">{{ message }}</p>
              <p v-if="previous.length && !history.warnings.length" class="muted">本次未检出不能证明论文撤稿或原结论失效。</p>
            </template>
            <p v-if="history.limited" class="muted">已达到本机查找上限，仅核对了部分历史记录。</p>
          </template>
        </div>
      </template>
      <template v-if="current && rows.length">
        <template v-if="inventory">
          <div class="browse">
            <input v-model="query" type="search" maxlength="256" aria-label="搜索全部候选论文" placeholder="搜标题、DOI 或 arXiv 编号">
            <select v-model="filter" aria-label="筛选候选论文">
              <option value="all">全部候选</option>
              <option v-if="previous.length" value="previous">上次引用，本次未检出</option>
              <option value="uncited">有材料未引用</option>
              <option value="metadata">只有题录</option>
              <option value="version">需核对标识</option>
              <option value="conflict">涉及分歧</option>
              <option value="original">来自原作检索</option>
              <option value="counterexample">来自反例检索</option>
            </select>
          </div>
          <div class="reading-header">
            <span class="muted" role="status">{{ filtered ? '匹配 ' + matches.length + ' 篇，已选始终显示' : '共发现 ' + current.length + ' 篇，默认展示建议和已选论文' }}</span>
            <button v-if="filtered" type="button" class="text-button" @click="resetFilter">清除筛选</button>
            <button v-else type="button" class="text-button" :aria-expanded="browse" @click="browse = !browse">{{ browse ? '只看建议和已选' : '浏览全部候选' }}</button>
          </div>
          <p v-if="filter === 'counterexample' || filter === 'original'" class="muted">检索目的仅表示发现路径。是否属于原作或提供反例，仍需查阅原文。</p>
          <p v-if="!matches.length" class="muted">本次候选中没有符合条件的论文。试试更短的标题或清除筛选。</p>
        </template>
        <ul v-if="visible?.length" class="candidates" aria-label="候选论文">
          <li v-for="row in visible" :key="row.work_id" :class="{ chosen: row.selected }">
            <label class="check-row">
              <input v-model="row.selected" type="checkbox" :disabled="checking || (!row.selected && chosen.length >= 3)">
              {{ displayTitle(row.title) }}
            </label>
            <div class="details">
              <div class="tag-row">
                <span class="tag">{{ materials[row.material] }}</span>
                <span v-if="inventory && !row.additional" class="tag">建议选读</span>
                <span v-if="row.previous" class="tag attention">上次引用，本次未检出</span>
                <span v-else-if="row.cited" class="tag">报告已引用</span>
                <span v-else-if="row.cited === false && row.material !== 'metadata'" class="tag">未引用</span>
                <span class="tag" :class="{ attention: !row.can_prefill }">{{ versions[row.version_status] }}</span>
                <span v-if="row.conflict" class="tag attention">涉及分歧</span>
                <span v-if="row.pinned" class="tag">已固定选读</span>
              </div>
              <p>{{ row.reason }}</p>
              <p v-if="row.warning" class="warning">{{ row.warning }}</p>
              <div v-if="row.selected && !row.previous && row.identifiers.length > 1" class="tag-row">
                <button v-for="identifier in row.identifiers" :key="identifier" class="text-button choice"
                  type="button" :aria-label="'填入 ' + identifier" @click="row.draft = identifier">{{ identifier }}</button>
              </div>
              <p v-else-if="row.identifiers.length" class="muted">候选标识 · {{ row.identifiers.join('、') }}</p>
              <label v-if="row.selected" class="editor">精读标识
                <input v-model="row.draft" type="text" maxlength="512" autocomplete="off" spellcheck="false" :readonly="row.previous || checking"
                  :aria-label="'精读标识 · ' + displayTitle(row.title)" placeholder="核对并填写 arXiv ID 或 DOI">
              </label>
            </div>
          </li>
        </ul>
        <p v-if="hasDraft" class="notice" role="status">新建研究中有未提交的草稿。请先处理原草稿，再填入选读论文。</p>
        <p v-else-if="issue" class="warning" role="status">{{ issue }}</p>
        <p class="muted" id="reading-action">只将原问题和所选标识填入新草稿。不会下载 PDF 或发起研究，提交前请核对权限和新任务的预算。</p>
        <div class="actions">
          <span class="muted" role="status">已选 {{ chosen.length }} / 3 篇</span>
          <button type="button" class="button primary compact" :disabled="!ready" aria-describedby="reading-action" @click="prepare">
            确认并填入研究草稿 <ArrowRight :size="15" aria-hidden="true" />
          </button>
        </div>
      </template>
    </div>
  </section>
</template>

<style scoped>
.reading-header, .actions { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.reading-header h3 { display: flex; align-items: center; gap: 8px; }
.browse { display: flex; flex-wrap: wrap; gap: 8px; }
.browse input, .browse select { min-width: 0; max-width: 100%; padding: 8px; background: var(--surface); border: 1px solid var(--edge); border-radius: 8px; font-size: 13px; }
.browse input { flex: 1 1 210px; }
.browse select { flex: 0 1 auto; }
.reading-header > button { flex-shrink: 0; }
.reading-header svg { color: var(--accent); }
.reading-header [aria-expanded=true] svg { transform: rotate(180deg); }
#reading-list { display: grid; gap: 12px; margin-top: 10px; }
.history { display: grid; gap: 5px; padding: 9px 12px; background: var(--field); border-radius: 9px; }
.history span { display: flex; align-items: center; gap: 6px; }
.reading .candidates { list-style: none; padding: 0; margin: 0; border: 1px solid var(--edge); border-radius: 9px; max-height: min(54dvh, 540px); overflow: auto; }
.candidates li { padding: 13px; margin: 0; line-height: 1.45; }
.candidates li + li { border-top: 1px solid var(--line); }
.candidates .chosen { background: var(--field); }
.candidates .check-row { align-items: flex-start; overflow-wrap: anywhere; }
.candidates .check-row input { margin-top: 2px; }
.details, .editor { display: grid; gap: 5px; min-width: 0; font-size: 12px; }
.details { margin: 6px 0 0 24px; }
.details .tag { border: 1px solid var(--edge); }
.details .attention { background: var(--warning-bg); color: var(--warning); border-color: transparent; }
.choice { background: var(--tint); border-radius: 6px; max-width: 100%; padding: 5px 7px; overflow-wrap: anywhere; }
.warning { font-size: 12px; color: var(--warning); }
.editor input { width: 100%; min-width: 0; padding: 9px; background: var(--surface); border: 1px solid var(--edge); border-radius: 7px; font: 13px ui-monospace, monospace; }
</style>
