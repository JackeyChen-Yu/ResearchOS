<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { BookOpen, Download, ExternalLink, FileText, TextSearch, TriangleAlert, X } from 'lucide-vue-next'
import { api, readReport, reportAttachment, type Card, type PdfLocation, type Report, type Run, type Source, type TraceEvent } from '../api'
import { eventLabels, label, modeLabel, safeSourceUrl } from '../display'
import { matchesReference, tableCheckHeaders, tableNotes, type WarningCard } from '../reportEvidence'
import { displayTitle, labeledTitle, reportFileLabels } from '../libraryIdentity'
import { reviewScope, type ReviewScope } from '../reviewScope'
import { topicOutcome } from '../topicOutcome'
import ReportConversation from './ReportConversation.vue'
import CitationActions from './CitationActions.vue'
import ComparisonTable from './ComparisonTable.vue'
import EvidenceCoverage from './EvidenceCoverage.vue'
import ReportClaim from './ReportClaim.vue'
import ReportPassage from './ReportPassage.vue'
import SavePaper from './SavePaper.vue'
import PdfPreview from './PdfPreview.vue'
import StudySources from './StudySources.vue'
import TopicCoverage from './TopicCoverage.vue'
import TopicOutcome from './TopicOutcome.vue'

const props = defineProps<{
  runId: string; ready: boolean; runQuestion?: string; model?: string; studyRevision?: number
  topicRun?: Run | null; events: TraceEvent[]
}>()
const emit = defineEmits<{ openLibrary: [id: string, expectedPdf?: string | null]; started: [id: string] }>()
const saved = ref(new Map<string, string>())
const report = ref<Report | null>(null)
const coverageDigest = ref<string>()
const readOnly = ref(false)
const continueOnly = ref(false)
const standalone = ref(false)
const nativeDownloads = ref(false)
const reload = ref(0)
const downloadError = ref('')
let attachment: AbortController | undefined
onBeforeUnmount(() => attachment?.abort())
const scope = ref<ReviewScope>()
watch(() => [props.runId, props.events, props.studyRevision, report.value] as const,
  async ([id, events, revision, current], _, onCleanup) => {
    scope.value = undefined
    if (!current) return
    let active = true
    onCleanup(() => { active = false })
    const result = await reviewScope(id, events, current, revision)
    if (active) scope.value = result
  })
const leadRows = ref<HTMLElement[]>([])
const bodyRows = ref<HTMLElement[]>([])
async function focusClaim(position: string) {
  const target = bodyRows.value.find(row => row.dataset.position === position)
  if (!target) return
  closeEvidence()
  await nextTick()
  if (!target.isConnected) return
  target.focus({ preventScroll: true })
  target.scrollIntoView({ block: 'center' })
}
function focusLead(id: string) {
  const row = leadRows.value.find(element => element.dataset.source === id)
  row?.focus({ preventScroll: true })
  row?.scrollIntoView({ block: 'center' })
}
const outcome = computed(() => report.value && topicOutcome(props.topicRun, props.events, report.value))
type EvidenceCard = WarningCard & { context_available?: boolean; context?: { before: string; after: string } }
const card = ref<EvidenceCard | null>(null)
const surrounding = ref<EvidenceCard['context']>()
const loadingContext = ref(false)
const contextError = ref('')
const error = ref('')
const evidenceError = ref('')
const drawer = ref<HTMLDialogElement>()
const preview = ref<PdfLocation>()
const labels = computed(() => report.value ? reportFileLabels(report.value) : new Map<string, string>())
function sourceTitle(source: Source) {
  return labeledTitle(source.title, source.library_id ? labels.value.get(source.content_hash) : undefined)
}
// Retain the selected titles for legacy, incomplete or inconsistent study
// manifests. A missing/duplicate record does not identify a selected PDF.
const showSelectedTitles = computed(() => {
  const selected = report.value?.library_titles
  if (!selected?.length) return false
  const resolved = report.value?.study_papers?.filter(item =>
    item.library_id && (item.status === 'local' || item.status === 'downloaded'))
  if (!resolved || selected.length !== resolved.length ||
      new Set(resolved.map(item => item.library_id)).size !== selected.length) return true
  const titles = resolved.map(item => item.title).sort()
  return [...selected].sort().some((title, i) => title !== titles[i])
})
let loadSequence = 0
let cardSequence = 0
const sections = computed(() => {
  if (!report.value) return []
  return [
    { title: '结论摘要', claims: report.value.summary_claims },
    ...report.value.sections,
    { title: '局限与未解决问题', claims: report.value.limitations },
  ].filter(section => section.claims.length)
})
const warningDigest = computed(() => !readOnly.value &&
  (report.value?.status === 'completed' || report.value?.status === 'partial')
    ? coverageDigest.value : undefined)
const tableAlerts = computed(() => card.value ? tableNotes(card.value, sections.value, warningDigest.value) : [])
const indexes = computed(() => Object.fromEntries(
  (report.value?.references ?? []).map(item => [item.evidence.evidence_id, item.number]),
))
const pages = computed(() => Object.fromEntries(
  (report.value?.references ?? []).filter(item => item.source.library_id)
    .map(item => [item.evidence.evidence_id, item.evidence.locator.page]),
))
function paperKey(source: Source) {
  return source.work_id || source.doi?.toLowerCase() || source.arxiv_id || source.canonical_url || source.source_id
}
// Retain every evidence locator, but offer each paper only once across references and leads.
const papers = computed(() => {
  const seen = new Set<string>()
  const fresh = (source: Source) => {
    const key = paperKey(source)
    if (source.library_id || source.source_type !== 'paper' || seen.has(key)) return false
    seen.add(key)
    return true
  }
  const references = report.value?.references.filter(item => fresh(item.source)) ?? []
  return {
    numbers: new Set(references.map(item => item.number)),
    leads: report.value?.leads?.filter(fresh) ?? [],
  }
})
watch(() => [props.runId, props.ready, props.studyRevision, reload.value] as const, async ([runId, ready], _, onCleanup) => {
  const version = ++loadSequence
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  attachment?.abort()
  attachment = undefined
  closeEvidence()
  preview.value = undefined
  report.value = null
  coverageDigest.value = undefined
  saved.value.clear()
  error.value = downloadError.value = ''
  if (!runId || !ready) return
  try {
    const result = await readReport(runId, controller.signal)
    if (version !== loadSequence || controller.signal.aborted) return
    standalone.value = result.standalone
    readOnly.value = result.readOnly
    continueOnly.value = result.continueOnly
    nativeDownloads.value = result.nativeDownloads
    coverageDigest.value = result.coverageDigest
    report.value = result.report
  } catch (reason) {
    if (version === loadSequence && !controller.signal.aborted) error.value = (reason as Error).message
  }
}, { immediate: true })

async function download(event: MouseEvent, suffix: string) {
  // WKWebView handles the native save panel. Browsers stay on the report if an
  // export fails verification instead of navigating to the JSON error page.
  if (nativeDownloads.value) return
  event.preventDefault()
  if (attachment) return
  const controller = new AbortController()
  attachment = controller
  downloadError.value = ''
  const path = (event.currentTarget as HTMLAnchorElement).getAttribute('href')!
  try {
    const file = await reportAttachment(path, controller.signal)
    if (controller.signal.aborted) return
    const link = document.createElement('a')
    link.download = 'researchos-' + props.runId + '.' + suffix
    const url = URL.createObjectURL(file)
    link.href = url
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  } catch (reason) {
    if (!controller.signal.aborted) downloadError.value = (reason as Error).message
  } finally {
    if (attachment === controller) attachment = undefined
  }
}

const canExpand = computed(() => card.value?.verified && card.value.context_available && !!card.value.source.library_id)
function resetEvidence() {
  cardSequence++
  card.value = null
  evidenceError.value = contextError.value = ''
  surrounding.value = undefined
  loadingContext.value = false
}
function closeEvidence() {
  resetEvidence()
  drawer.value?.close()
}
async function toggleContext() {
  if (!card.value || !canExpand.value || loadingContext.value) return
  if (surrounding.value) {
    surrounding.value = undefined
    return
  }
  const current = card.value
  const version = cardSequence
  const id = encodeURIComponent(current.evidence.evidence_id)
  contextError.value = ''
  loadingContext.value = true
  try {
    const result = await api<EvidenceCard>(`/api/runs/${props.runId}/evidence/${id}?context=true`)
    if (version !== cardSequence) return
    if (!result.verified || !result.context_available || !result.context || !matchesReference(result, current)) {
      throw new Error('原快照缺失或版本不一致，无法查看上下文。')
    }
    surrounding.value = result.context
  } catch (reason) {
    if (version === cardSequence) contextError.value = (reason as Error).message
  } finally {
    if (version === cardSequence) loadingContext.value = false
  }
}
function openPage(value: Card) {
  const { source, evidence } = value
  if (!value.verified || !source.library_id || !source.content_hash || !evidence.locator.page) return false
  preview.value = {
    paper_id: source.library_id, title: source.title, page: evidence.locator.page,
    sha256: source.content_hash, excerpt: evidence.exact_span, section: evidence.locator.section,
  }
  return true
}
async function openEvidence(id: string, jump = false) {
  resetEvidence()
  const version = cardSequence
  await nextTick()
  if (version !== cardSequence) return
  if (!jump && !drawer.value?.open) drawer.value?.showModal()
  try {
    const headers = jump ? undefined : tableCheckHeaders(sections.value, id, warningDigest.value)
    const value = await api<EvidenceCard>(`/api/runs/${props.runId}/evidence/${encodeURIComponent(id)}`, { headers })
    if (version !== cardSequence) return
    const references = report.value?.references.filter(item => item.evidence.evidence_id === id)
    if (!references?.length || !references.every(reference => matchesReference(value, reference))) {
      throw new Error('证据与报告引用不一致，无法确认原文或页码。')
    }
    card.value = value
    if (jump && !openPage(value)) drawer.value?.showModal()
  } catch (reason) {
    if (version !== cardSequence) return
    evidenceError.value = (reason as Error).message
    if (jump) drawer.value?.showModal()
  }
}
</script>

<template>
  <p v-if="runQuestion && (error || (report && report.question !== runQuestion))" class="run-question">
    本次运行问题 · {{ runQuestion }}
  </p>
  <p v-if="error" class="notice danger" role="alert">{{ error }}
    <button class="text-button" type="button" @click="reload++">重新核对</button>
  </p>
  <section v-else-if="report" class="card document" aria-label="研究报告">
    <div class="card-header report-heading">
      <div class="card-icon"><FileText :size="19" /></div>
      <div class="heading-content">
        <div class="tag-row"><span class="tag">{{ modeLabel(report.mode) }}</span><span class="tag">{{ label(report.status) }}</span></div>
        <h2>{{ displayTitle(report.title) }}</h2>
        <ReportPassage v-if="report.question !== report.title" kind="question" :text="report.question" />
        <p v-if="showSelectedTitles">所选 PDF · {{ report.library_titles?.map(displayTitle).join('、') }}</p>
        <p v-if="report.publication_dates">检索日期范围 · {{ report.publication_dates.join(' 至 ') }}</p>
        <p v-if="report.research_date">研究基准日 · {{ report.research_date }}</p>
        <p v-if="scope" class="review-scope" aria-label="主张送审范围">
          <strong>本次送审 {{ scope.sent }} / {{ scope.total }} 条候选主张</strong>
          <span v-if="scope.sent < scope.total"> · {{ scope.total - scope.sent }} 条未送审</span>
          <template v-if="scope.before != null"> · 合并重复题名前可容纳 {{ scope.before }} 条</template>。
          送审数量不代表核验通过数或报告完整度。
        </p>
      </div>
      <div class="download-actions">
        <a class="button secondary compact" :href="`/api/runs/${runId}/report?format=md&download=true`" @click="download($event, 'md')"><Download :size="15" /> Markdown</a>
        <a class="button secondary compact" :href="`/api/runs/${runId}/report?format=json&download=true`" @click="download($event, 'json')">JSON</a>
        <a v-if="studyRevision" class="button secondary compact" :href="`/api/runs/${runId}/previous-study-report`" @click="download($event, 'previous.json')">上一份报告 JSON</a>
      </div>
    </div>
    <p v-if="downloadError" class="notice danger" role="alert">下载失败。{{ downloadError }}
      <button class="text-button" type="button" @click="reload++">重新核对</button>
    </p>
    <p v-if="continueOnly" class="notice" role="status">
      暂无可用原文。可在论文库导入 PDF 后补入原文并继续研究。追问和补查已停用。
    </p>
    <p v-else-if="readOnly" class="notice" role="status">
      <strong>仅供阅读。</strong>{{ standalone ? '原始证据账本或主张核验记录不完整，暂时无法核对报告。' : '引文已与归档快照核对，当前无法确认原研究身份或本机运行账本。' }}
      追问和补查已停用。
      <button v-if="!downloadError" class="text-button" type="button" @click="reload++">重新核对</button>
    </p>
    <section v-if="report.study_papers?.length" class="report-section study-scope" aria-label="指定论文与全文范围">
      <h3>指定论文与全文范围</h3>
      <ol>
        <li v-for="paper in report.study_papers" :key="paper.identifier">
          <button v-if="paper.library_id && !readOnly" type="button" class="text-button study-title"
            @click="emit('openLibrary', paper.library_id, paper.status === 'missing' ? undefined : paper.sha256 ?? null)">{{ displayTitle(paper.title || paper.identifier) }}</button>
          <span v-else class="study-title">{{ displayTitle(paper.title || paper.identifier) }}</span>
          <div class="study-meta" :class="{ missing: paper.status === 'missing' }">
            <span>{{ eventLabels['paper_study_' + paper.status] }}</span>
            <span v-if="paper.version" class="version">{{ paper.version }}</span>
            <span v-if="paper.sha256 && labels.has(paper.sha256)">{{ labels.get(paper.sha256) }}</span>
            <span v-if="paper.reason">{{ paper.reason }}</span>
          </div>
        </li>
      </ol>
      <template v-if="report.study_papers.some(paper => paper.status === 'missing')">
        <p class="muted">涉及缺失论文的方法、结果和跨篇差异仍需原文核实。</p>
        <StudySources v-if="!readOnly || continueOnly" :run-id="runId" :model="model" @started="emit('started', $event)"
          @open-library="(id, digest) => emit('openLibrary', id, digest)" />
      </template>
    </section>
    <TopicOutcome v-if="outcome" :outcome="outcome" />
    <TopicCoverage v-if="topicRun?.run_id === runId" :key="runId" :run="topicRun"
      :report="report" :leads="papers.leads" @evidence="openEvidence" @lead="focusLead" />
    <EvidenceCoverage v-if="coverageDigest" :key="runId + ':' + coverageDigest"
      :run-id="runId" :digest="coverageDigest" :report="report"
      @page="preview = $event" @evidence="openEvidence" @reload="reload++" />
    <slot v-if="!readOnly" name="reading" :report="report" />
    <ReportConversation v-if="!readOnly" :key="runId" :run-id="runId" :report="report" :file-labels="labels" :no-topic-evidence="!!outcome" @evidence="openEvidence" />
    <ComparisonTable v-if="report.comparison" :key="'comparison-' + runId" :run-id="runId" :read-only="readOnly"
      :comparison="report.comparison" :references="standalone ? [] : report.references" :file-labels="labels"
      :model="model" @started="emit('started', $event)" @evidence="openEvidence" v-slot="{ claim }">
      <ReportClaim :claim="claim" :indexes="indexes" :pages="pages" @evidence="openEvidence" />
    </ComparisonTable>
    <section v-for="(section, i) in sections" :key="i" class="report-section">
      <h3>{{ displayTitle(section.title) }}</h3>
      <ul>
        <li v-for="(claim, j) in section.claims" :key="j" ref="bodyRows"
          :data-position="i + '/' + j" tabindex="-1">
          <ReportClaim :claim="claim" :indexes="indexes" :pages="pages" @evidence="openEvidence" />
        </li>
      </ul>
    </section>
    <section v-if="report.references.length" class="report-section">
      <h3>参考来源</h3>
      <div v-for="item in report.references" :key="item.number" class="paper-row">
        <button class="reference-row" @click="openEvidence(item.evidence.evidence_id)">
          <span class="ref-num">{{ item.number }}</span>
          <span>{{ sourceTitle(item.source) }}<template v-if="item.evidence.locator.page"> · 第 {{ item.evidence.locator.page }} 页</template></span>
          <ExternalLink :size="15" />
        </button>
        <SavePaper v-if="!readOnly && papers.numbers.has(item.number)" :run-id="runId" :source-id="item.source.source_id"
          :paper-id="saved.get(paperKey(item.source))" @saved="saved.set(paperKey(item.source), $event)" @open="emit('openLibrary', $event)" />
      </div>
    </section>
    <section v-if="papers.leads.length" class="report-section">
      <h3>{{ outcome?.metadata ? '候选论文题录' : '其他候选论文' }}</h3>
      <p class="muted">{{ outcome?.metadata ? '未取得摘要，请核对标题和版本。' : '检索到的相关论文，尚未作为报告引用。' }}</p>
      <div v-for="source in papers.leads" :key="source.source_id" ref="leadRows" class="paper-row"
        :data-source="source.source_id" tabindex="-1">
        <a v-if="safeSourceUrl(source.canonical_url)" :href="safeSourceUrl(source.canonical_url)" target="_blank" rel="noopener noreferrer">
          {{ displayTitle(source.title) }} <ExternalLink :size="13" />
        </a>
        <span v-else>{{ displayTitle(source.title) }}</span>
        <SavePaper v-if="!readOnly" :run-id="runId" :source-id="source.source_id" :paper-id="saved.get(paperKey(source))"
          @saved="saved.set(paperKey(source), $event)" @open="emit('openLibrary', $event)" />
      </div>
    </section>
    <p class="document-stop">停止原因 · {{ label(report.stop_reason) }}</p>
  </section>
  <section v-else class="card empty-card">
    <BookOpen :size="28" />
    <h2>{{ ready ? '正在读取报告' : '尚无可查看的报告' }}</h2>
    <p v-if="!ready">运行完成后，可以在这里查看结论和引用原文。</p>
  </section>
  <dialog ref="drawer" class="drawer" aria-labelledby="evidence-title" @click.self="closeEvidence" @cancel.prevent="closeEvidence">
    <div class="drawer-header"><h2 id="evidence-title">引用证据</h2><button class="icon-button" aria-label="关闭证据" @click="closeEvidence"><X :size="21" /></button></div>
    <p v-if="evidenceError" class="notice danger" role="alert">{{ evidenceError }}</p>
    <template v-else-if="card">
      <div class="tag-row"><span class="tag">{{ card.verified ? '原文可定位' : '定位失败' }}</span>
        <span v-if="card.source.library_id" class="tag">PDF 快照 · 第 {{ card.evidence.locator.page }} 页</span>
        <span v-else class="tag">{{ card.source.source_type === 'fictitious' ? '合成材料' : card.evidence.scope === 'abstract' ? '论文摘要' : card.evidence.scope }}</span>
      </div>
      <h3>{{ sourceTitle(card.source) }}</h3>
      <p v-if="card.evidence.locator.section" class="muted">{{ card.evidence.locator.section }}</p>
      <aside v-for="note in tableAlerts" :key="note.position" class="table-warning" role="note" aria-label="表号核对提示">
        <TriangleAlert :size="16" aria-hidden="true" />
        <div>
          <p>{{ note.message }}</p>
          <button type="button" class="text-button" @click="focusClaim(note.position)">
            查看正文 · {{ displayTitle(note.title) }}第 {{ note.index }} 条
          </button>
        </div>
      </aside>
      <div class="control-actions">
        <button v-if="card.source.library_id && card.verified" class="button secondary compact" @click="openPage(card)">
          <BookOpen :size="15" />打开 PDF 第 {{ card.evidence.locator.page }} 页
        </button>
        <button v-if="canExpand" class="button secondary compact" :aria-expanded="!!surrounding"
          :disabled="loadingContext" @click="toggleContext">
          <TextSearch :size="15" />{{ loadingContext ? '正在读取…' : surrounding ? '收起上下文' : '查看上下文' }}
        </button>
      </div>
      <CitationActions :key="card.evidence.evidence_id" :card="card" :sections="sections"
        :file-label="card.source.library_id ? labels.get(card.source.content_hash) : undefined" @jump="focusClaim" />
      <p v-if="contextError" class="notice danger" role="alert">{{ contextError }}</p>
      <template v-if="surrounding">
        <p class="muted context-note">高亮部分为报告引文，前后文字来自同页快照，仅供核对。</p>
        <blockquote>{{ surrounding.before }}<mark>{{ card.evidence.exact_span }}</mark>{{ surrounding.after }}</blockquote>
      </template>
      <blockquote v-else>{{ card.evidence.exact_span }}</blockquote>
      <dl class="evidence-meta">
        <template v-if="card.source.published_at">
          <dt>发表日期</dt><dd>{{ card.source.published_at.slice(0, 10) }}</dd>
        </template>
        <template v-if="card.source.cited_by_count != null">
          <dt>OpenAlex 引用次数</dt>
          <dd>{{ card.source.cited_by_count }}<template v-if="card.source.citation_count_retrieved_at"> · 截至 {{ card.source.citation_count_retrieved_at.slice(0, 10) }}</template></dd>
        </template>
        <dt>字符区间</dt><dd>{{ card.evidence.locator.start }}–{{ card.evidence.locator.end }}</dd>
        <dt>快照</dt><dd>{{ card.evidence.snapshot_id }}</dd>
        <dt>获取时间</dt><dd>{{ new Date(card.source.retrieved_at).toLocaleString('zh-CN') }}</dd>
      </dl>
      <div class="control-actions">
        <a v-if="safeSourceUrl(card.source.canonical_url)" class="button secondary" :href="safeSourceUrl(card.source.canonical_url)" target="_blank" rel="noopener noreferrer">
          打开原始来源 <ExternalLink :size="15" />
        </a>
        <SavePaper v-if="card.source.source_type === 'paper' && !card.source.library_id" :run-id="runId" :source-id="card.source.source_id"
          :paper-id="saved.get(paperKey(card.source))" @saved="card && saved.set(paperKey(card.source), $event)" @open="emit('openLibrary', $event)" />
      </div>
    </template>
    <p v-else role="status">正在读取证据…</p>
  </dialog>
  <PdfPreview v-if="preview" :location="preview" :file-label="labels.get(preview.sha256)" @close="preview = undefined" />
</template>

<style scoped>
.context-note { margin-top: 10px; }
.table-warning {
  display: flex; align-items: flex-start; gap: 8px; margin: 10px 0; padding: 10px 12px;
  border-radius: 10px; background: var(--warning-bg); color: var(--warning);
  font-size: 13px; line-height: 1.55; overflow-wrap: anywhere;
}
.table-warning svg { flex: none; margin-top: 2px; }
.table-warning div { min-width: 0; }
.table-warning p { margin: 0 0 4px; }
.table-warning button { white-space: normal; text-align: left; }
.drawer blockquote { white-space: pre-wrap; }
.drawer mark { background: var(--warning-bg); color: var(--warning); border-radius: 3px; }
.run-question { font-size: 13px; overflow-wrap: anywhere; }
.report-heading .heading-content { overflow-wrap: anywhere; }
.report-heading .download-actions { flex: none; max-width: min(100%, 230px); }
.study-scope ol { margin: 8px 0 0; padding-inline-start: 20px; }
.study-scope li { margin: 0; font-size: 13px; line-height: 1.45; }
.study-scope li + li { margin-top: 7px; }
.study-scope li::marker { color: var(--muted); font-variant-numeric: tabular-nums; }
.study-title { display: inline-block; max-width: 100%; vertical-align: top; padding: 0; font-size: 13px; text-align: left; overflow-wrap: anywhere; font-weight: 600; }
.study-meta { display: flex; align-items: baseline; flex-wrap: wrap; gap: 2px 8px; color: var(--muted); font-size: 12px; margin-top: 2px; }
.study-meta.missing { color: var(--warning); }
.version { background: var(--field); border: 1px solid var(--line); border-radius: 5px; padding: 0 5px; }
.report-heading .review-scope { color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; }
.review-scope strong { color: var(--text); font-weight: 600; }
.review-scope span { color: var(--warning); }
.paper-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: 10px; padding-block: 5px; font-size: 13px; overflow-wrap: anywhere; }
.paper-row + .paper-row { border-top: 1px solid var(--line); }
.paper-row[data-source]:focus { background: var(--tint); border-radius: 6px; outline: 2px solid var(--accent); }
.report-section li[data-position]:focus { background: var(--tint); border-radius: 5px; outline: 2px solid var(--accent); outline-offset: 4px; }
.paper-row a { text-decoration: none; }
.paper-row a:hover { text-decoration: underline; }
@media (max-width: 540px) {
  .report-heading .card-icon { display: none; }
  .report-heading .heading-content { flex-basis: 100%; }
  .report-heading h2 { font-size: 18px; }
  .paper-row { grid-template-columns: minmax(0, 1fr); justify-items: start; gap: 3px; }
}
</style>
