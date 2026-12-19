<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { BookOpen, Download, ExternalLink, FileText, X } from 'lucide-vue-next'
import { api, type Card, type Report } from '../api'
import { label, modeLabel, safeSourceUrl } from '../display'

const props = defineProps<{ runId: string; ready: boolean }>()
const report = ref<Report | null>(null)
const card = ref<Card | null>(null)
const error = ref('')
const evidenceError = ref('')
const drawer = ref<HTMLDialogElement>()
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
watch(() => [props.runId, props.ready] as const, async ([runId, ready]) => {
  const version = ++loadSequence
  cardSequence++
  drawer.value?.close()
  report.value = null
  error.value = ''
  if (!runId || !ready) return
  try {
    const result = await api<Report>(`/api/runs/${runId}/report`)
    if (version === loadSequence) report.value = result
  } catch (reason) {
    if (version === loadSequence) error.value = (reason as Error).message
  }
}, { immediate: true })

async function openEvidence(id: string) {
  const version = ++cardSequence
  card.value = null
  evidenceError.value = ''
  await nextTick()
  if (!drawer.value?.open) drawer.value?.showModal()
  try {
    const value = await api<Card>(`/api/runs/${props.runId}/evidence/${encodeURIComponent(id)}`)
    if (version === cardSequence) card.value = value
  } catch (reason) {
    if (version === cardSequence) evidenceError.value = (reason as Error).message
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
        <p v-if="report.publication_dates">检索日期范围 · {{ report.publication_dates.join(' 至 ') }}</p>
        <p v-if="report.research_date">研究基准日 · {{ report.research_date }}</p>
      </div>
      <div class="download-actions">
        <a class="button secondary compact" :href="`/api/runs/${runId}/report?format=md&download=true`"><Download :size="15" /> Markdown</a>
        <a class="button secondary compact" :href="`/api/runs/${runId}/report?format=json&download=true`">JSON</a>
      </div>
    </div>
    <section v-for="section in sections" :key="section.title" class="report-section">
      <h3>{{ section.title }}</h3>
      <ul>
        <li v-for="claim in section.claims" :key="claim.claim_id">
          <span>{{ claim.text }}</span>
          <button v-for="id in claim.evidence_ids" :key="id" class="cite"
            :aria-label="`查看引用 ${indexes[id] ?? id}`" @click="openEvidence(id)">[{{ indexes[id] ?? '·' }}]</button>
        </li>
      </ul>
    </section>
    <section v-if="report.references.length" class="report-section">
      <h3>参考来源</h3>
      <button v-for="item in report.references" :key="item.number" class="reference-row" @click="openEvidence(item.evidence.evidence_id)">
        <span class="ref-num">{{ item.number }}</span><span>{{ item.source.title }}</span><ExternalLink :size="15" />
      </button>
    </section>
    <p class="document-stop">停止原因 · {{ label(report.stop_reason) }}</p>
  </section>
  <section v-else class="card empty-card">
    <BookOpen :size="28" />
    <h2>{{ ready ? '正在读取报告' : '尚无可查看的报告' }}</h2>
    <p v-if="!ready">运行完成后，可以在这里查看结论和引用原文。</p>
  </section>
  <dialog ref="drawer" class="drawer" aria-labelledby="evidence-title" @click.self="drawer?.close()">
    <div class="drawer-header"><h2 id="evidence-title">引用证据</h2><button class="icon-button" aria-label="关闭证据" @click="drawer?.close()"><X :size="21" /></button></div>
    <p v-if="evidenceError" class="notice danger" role="alert">{{ evidenceError }}</p>
    <template v-else-if="card">
      <div class="tag-row"><span class="tag">{{ card.verified ? '原文可定位' : '定位失败' }}</span><span class="tag">{{ card.source.source_type === 'fictitious' ? '合成材料' : card.evidence.scope === 'abstract' ? '论文摘要' : card.evidence.scope }}</span></div>
      <h3>{{ card.source.title }}</h3>
      <blockquote>{{ card.evidence.exact_span }}</blockquote>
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
      <a v-if="safeSourceUrl(card.source.canonical_url)" class="button secondary" :href="safeSourceUrl(card.source.canonical_url)" target="_blank" rel="noopener noreferrer">
        打开原始来源 <ExternalLink :size="15" />
      </a>
    </template>
    <p v-else role="status">正在读取证据…</p>
  </dialog>
</template>
