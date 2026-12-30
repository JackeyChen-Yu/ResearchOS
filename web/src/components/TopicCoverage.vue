<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useId, watch } from 'vue'
import { ChevronDown, ListChecks } from 'lucide-vue-next'
import { api, type Card, type Report, type Run, type SearchIntent, type Source } from '../api'
import { matchesCandidate, topicCoverage, type TopicRow } from '../topicCoverage'
import { displayTitle } from '../libraryIdentity'

const props = defineProps<{ run: Run; report: Report; leads: Source[] }>()
const emit = defineEmits<{ evidence: [id: string]; lead: [id: string] }>()
const coverage = computed(() => topicCoverage(props.run, props.report, props.leads))
const intents: Record<SearchIntent, string> = {
  explore: '探索方向', original: '查找原作', counterexample: '寻找反例',
}
const outcomes: Record<TopicRow['outcome'], string> = {
  cited: '正文已引用', unused: '有摘要未引用', metadata: '仅题录', empty: '未命中',
  failed: '检索失败', unknown: '请求结果未确认', skipped: '已跳过', incomplete: '记录待核对',
}
const listId = useId()
const expanded = ref(false)
const preview = ref<{ taskId: string; id: string; card?: Card; failed?: boolean }>()
let active: AbortController | undefined

function clear() {
  active?.abort()
  preview.value = undefined
}
watch(() => [props.run.run_id, props.report], () => {
  expanded.value = false
  clear()
}, { flush: 'sync' })
onBeforeUnmount(clear)

function toggle() {
  expanded.value = !expanded.value
  if (!expanded.value) clear()
}
function showing(row: TopicRow, id: string) {
  return preview.value?.taskId === row.task.id && preview.value.id === id
}
async function inspect(row: TopicRow, id: string) {
  const closing = showing(row, id)
  clear()
  if (closing) return
  const controller = new AbortController()
  active = controller
  const target = { taskId: row.task.id, id }
  preview.value = target
  try {
    const path = '/api/runs/' + encodeURIComponent(props.run.run_id) + '/evidence/' + encodeURIComponent(id)
    const card = await api<Card>(path, { signal: controller.signal, cache: 'no-store' })
    if (controller.signal.aborted) return
    if (!matchesCandidate(card, row, id, props.report)) throw new Error()
    preview.value = { ...target, card }
  } catch {
    if (!controller.signal.aborted) preview.value = { ...target, failed: true }
  }
}
</script>

<template>
  <section v-if="coverage" class="report-section coverage" aria-label="问题覆盖与缺口">
    <div class="line">
      <h3><ListChecks :size="17" aria-hidden="true" />问题覆盖与缺口</h3>
      <button type="button" class="text-button" :aria-expanded="expanded" :aria-controls="listId" @click="toggle">
        {{ expanded ? '收起详情' : '逐项核对' }} <ChevronDown :size="15" aria-hidden="true" />
      </button>
    </div>
    <p class="overview">{{ coverage.cited }} / {{ coverage.rows.length }} 项检索有正文引用
      <span v-if="coverage.unused"> · {{ coverage.unused }} 条摘要未引用（已去重）</span>
    </p>
    <div v-show="expanded" :id="listId">
      <p class="muted">同一证据可能来自多项检索。有引用仍需核对是否回答问题。检索意图不代表论文支持或反驳某个观点。</p>
      <ol>
        <li v-for="(row, index) in coverage.rows" :key="index">
          <div class="line">
            <span class="muted">第 {{ row.round }} 轮<template v-if="row.task.search_intent"> · {{ intents[row.task.search_intent] }}</template></span>
            <span class="tag" :class="row.outcome">{{ outcomes[row.outcome] }}</span>
          </div>
          <strong>{{ row.task.objective }}</strong>
          <p v-if="row.task.acceptance" class="muted">核对目标 · {{ row.task.acceptance }}</p>
          <p v-if="row.outcome === 'metadata'" class="hint">仅凭题录无法核对结论，请检查论文版本和摘要。</p>
          <p v-else-if="row.outcome === 'empty'" class="hint">本次条件下没有命中，可核对检索词或日期范围。</p>
          <p v-else-if="row.outcome === 'failed'" class="hint">未取得有效结果，请检查资料来源和研究进度。</p>
          <p v-else-if="row.outcome === 'unknown'" class="hint">请先核对未确认请求，避免重复提交。</p>
          <p v-else-if="row.outcome === 'incomplete'" class="hint">无法将任务、证据和报告对应起来。</p>
          <div v-if="row.cited.length || row.unused.length" class="actions">
            <button v-for="item in row.cited" :key="item.number" class="text-button" type="button"
              @click="emit('evidence', item.evidence.evidence_id)">正文引用 [{{ item.number }}]</button>
            <button v-for="(id, i) in row.unused" :key="id" class="text-button" type="button"
              :aria-expanded="showing(row, id)" @click="inspect(row, id)">未引用摘要 {{ i + 1 }}</button>
          </div>
          <div v-if="preview?.taskId === row.task.id" class="preview" role="status">
            <p v-if="preview.failed" class="hint">无法核对这条摘要的原始快照，请检查本机研究记录。</p>
            <template v-else-if="preview.card">
              <span class="muted">本机摘要片段 · 正文未引用</span>
              <p><strong>{{ displayTitle(preview.card.source.title) }}</strong></p>
              <blockquote>{{ preview.card.evidence.exact_span }}</blockquote>
            </template>
            <p v-else class="muted">正在核对本机摘要…</p>
          </div>
          <button v-for="source in row.leads" :key="source.source_id" class="text-button lead" type="button"
            @click="emit('lead', source.source_id)">定位候选论文 · {{ displayTitle(source.title) }}</button>
        </li>
      </ol>
    </div>
  </section>
</template>

<style scoped>
.line, .line h3, .actions { display: flex; align-items: center; flex-wrap: wrap; gap: 6px 10px; }
.line { justify-content: space-between; }
.line svg { color: var(--accent); }
.line [aria-expanded=true] svg { transform: rotate(180deg); }
.coverage p, .coverage .muted { font-size: 12px; }
.coverage .overview { color: var(--muted); margin-top: 4px; font-variant-numeric: tabular-nums; }
.coverage .overview span, .hint { color: var(--warning); }
.coverage ol { padding: 0; margin: 12px 0 0; list-style: none; border: 1px solid var(--edge); border-radius: 10px; }
.coverage li { margin: 0; padding: 13px; line-height: 1.55; display: grid; gap: 4px; grid-template-columns: minmax(0, 1fr); }
.coverage li + li { border-top: 1px solid var(--line); }
.coverage strong { font-size: 13px; font-weight: 600; }
.coverage .tag { color: var(--warning); background: var(--warning-bg); }
.coverage .tag.cited { color: var(--accent); background: var(--tint); }
.coverage .tag.failed { color: var(--danger); background: var(--danger-bg); }
.preview { padding: 10px; border-radius: 7px; background: var(--field); }
.preview blockquote { margin: 4px 0 0; font-size: 13px; white-space: pre-wrap; }
.lead { text-align: left; display: block; overflow-wrap: anywhere; }
</style>
