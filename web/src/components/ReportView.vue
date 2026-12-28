<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { BookOpen, Download, ExternalLink, FileText, TextSearch, X } from 'lucide-vue-next'
import { api, type Card, type PdfLocation, type Report, type Source } from '../api'
import { eventLabels, label, modeLabel, safeSourceUrl } from '../display'
import { matchesReference } from '../reportEvidence'
import ReportConversation from './ReportConversation.vue'
import ComparisonTable from './ComparisonTable.vue'
import ReportClaim from './ReportClaim.vue'
import SavePaper from './SavePaper.vue'
import PdfPreview from './PdfPreview.vue'
import StudySources from './StudySources.vue'

const props = defineProps<{ runId: string; ready: boolean; model?: string; studyRevision?: number }>()
const emit = defineEmits<{ openLibrary: [id: string]; started: [id: string] }>()
const saved = ref(new Map<string, string>())
const report = ref<Report | null>(null)
type EvidenceCard = Card & { context_available?: boolean; context?: { before: string; after: string } }
const card = ref<EvidenceCard | null>(null)
const surrounding = ref<EvidenceCard['context']>()
const loadingContext = ref(false)
const contextError = ref('')
const error = ref('')
const evidenceError = ref('')
const drawer = ref<HTMLDialogElement>()
const preview = ref<PdfLocation>()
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
watch(() => [props.runId, props.ready] as const, async ([runId, ready]) => {
  const version = ++loadSequence
  closeEvidence()
  preview.value = undefined
  report.value = null
  saved.value.clear()
  error.value = ''
  if (!runId || !ready) return
  try {
    const result = await api<Report>(`/api/runs/${runId}/report`)
    if (version === loadSequence) report.value = result
  } catch (reason) {
    if (version === loadSequence) error.value = (reason as Error).message
  }
}, { immediate: true })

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
    const value = await api<EvidenceCard>(`/api/runs/${props.runId}/evidence/${encodeURIComponent(id)}`)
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
  <p v-if="error" class="notice danger" role="alert">{{ error }}</p>
  <section v-else-if="report" class="card document" aria-label="研究报告">
    <div class="card-header report-heading">
      <div class="card-icon"><FileText :size="19" /></div>
      <div class="heading-content">
        <div class="tag-row"><span class="tag">{{ modeLabel(report.mode) }}</span><span class="tag">{{ label(report.status) }}</span></div>
        <h2>{{ report.title }}</h2>
        <p>{{ report.question }}</p>
        <p v-if="report.library_titles?.length">所选 PDF · {{ report.library_titles.join('、') }}</p>
        <p v-if="report.publication_dates">检索日期范围 · {{ report.publication_dates.join(' 至 ') }}</p>
        <p v-if="report.research_date">研究基准日 · {{ report.research_date }}</p>
      </div>
      <div class="download-actions">
        <a class="button secondary compact" :href="`/api/runs/${runId}/report?format=md&download=true`"><Download :size="15" /> Markdown</a>
        <a class="button secondary compact" :href="`/api/runs/${runId}/report?format=json&download=true`">JSON</a>
        <a v-if="studyRevision" class="button secondary compact" :href="`/api/runs/${runId}/previous-study-report`">上一份报告 JSON</a>
      </div>
    </div>
    <section v-if="report.study_papers?.length" class="report-section">
      <h3>指定论文与全文范围</h3>
      <ul>
        <li v-for="paper in report.study_papers" :key="paper.identifier">
          <button v-if="paper.library_id" type="button" class="text-button"
            @click="emit('openLibrary', paper.library_id)">{{ paper.title || paper.identifier }}</button>
          <span v-else>{{ paper.title || paper.identifier }}</span>
          · {{ eventLabels['paper_study_' + paper.status] }}<template v-if="paper.version"> · {{ paper.version }}</template>
          <template v-if="paper.reason"> · {{ paper.reason }}</template>
        </li>
      </ul>
      <template v-if="report.study_papers.some(paper => paper.status === 'missing')">
        <p class="muted">涉及缺失论文的方法、结果和跨篇差异仍需原文核实。</p>
        <StudySources :run-id="runId" :model="model" @started="emit('started', $event)"
          @open-library="emit('openLibrary', $event)" />
      </template>
    </section>
    <ReportConversation :key="runId" :run-id="runId" :report="report" @evidence="openEvidence" />
    <ComparisonTable v-if="report.comparison" :key="'comparison-' + runId" :run-id="runId"
      :comparison="report.comparison" :model="model" @started="emit('started', $event)" v-slot="{ claim }">
      <ReportClaim :claim="claim" :indexes="indexes" :pages="pages" @evidence="openEvidence" />
    </ComparisonTable>
    <section v-for="section in sections" :key="section.title" class="report-section">
      <h3>{{ section.title }}</h3>
      <ul>
        <li v-for="claim in section.claims" :key="claim.claim_id">
          <ReportClaim :claim="claim" :indexes="indexes" :pages="pages" @evidence="openEvidence" />
        </li>
      </ul>
    </section>
    <section v-if="report.references.length" class="report-section">
      <h3>参考来源</h3>
      <div v-for="item in report.references" :key="item.number" class="paper-row">
        <button class="reference-row" @click="openEvidence(item.evidence.evidence_id)">
          <span class="ref-num">{{ item.number }}</span>
          <span>{{ item.source.title }}<template v-if="item.evidence.locator.page"> · 第 {{ item.evidence.locator.page }} 页</template></span>
          <ExternalLink :size="15" />
        </button>
        <SavePaper v-if="papers.numbers.has(item.number)" :run-id="runId" :source-id="item.source.source_id"
          :paper-id="saved.get(paperKey(item.source))" @saved="saved.set(paperKey(item.source), $event)" @open="emit('openLibrary', $event)" />
      </div>
    </section>
    <section v-if="papers.leads.length" class="report-section">
      <h3>其他候选论文</h3>
      <p class="muted">检索到的相关论文，尚未作为报告引用。</p>
      <div v-for="source in papers.leads" :key="source.source_id" class="paper-row">
        <a v-if="safeSourceUrl(source.canonical_url)" :href="safeSourceUrl(source.canonical_url)" target="_blank" rel="noopener noreferrer">
          {{ source.title }} <ExternalLink :size="13" />
        </a>
        <span v-else>{{ source.title }}</span>
        <SavePaper :run-id="runId" :source-id="source.source_id" :paper-id="saved.get(paperKey(source))"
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
      <h3>{{ card.source.title }}</h3>
      <p v-if="card.evidence.locator.section" class="muted">{{ card.evidence.locator.section }}</p>
      <div class="control-actions">
        <button v-if="card.source.library_id && card.verified" class="button secondary compact" @click="openPage(card)">
          <BookOpen :size="15" />打开 PDF 第 {{ card.evidence.locator.page }} 页
        </button>
        <button v-if="canExpand" class="button secondary compact" :aria-expanded="!!surrounding"
          :disabled="loadingContext" @click="toggleContext">
          <TextSearch :size="15" />{{ loadingContext ? '正在读取…' : surrounding ? '收起上下文' : '查看上下文' }}
        </button>
      </div>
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
  <PdfPreview v-if="preview" :location="preview" @close="preview = undefined" />
</template>

<style scoped>
.context-note { margin-top: 10px; }
.drawer blockquote { white-space: pre-wrap; }
.drawer mark { background: var(--warning-bg); color: var(--warning); border-radius: 3px; }
.report-heading .heading-content { overflow-wrap: anywhere; }
.paper-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: 10px; padding-block: 5px; font-size: 13px; overflow-wrap: anywhere; }
.paper-row + .paper-row { border-top: 1px solid var(--line); }
.paper-row a { text-decoration: none; }
.paper-row a:hover { text-decoration: underline; }
@media (max-width: 540px) {
  .paper-row { grid-template-columns: minmax(0, 1fr); justify-items: start; gap: 3px; }
}
</style>
