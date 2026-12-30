<script setup lang="ts">
import { onBeforeUnmount, ref, shallowRef, useId } from 'vue'
import { BookOpen, ChevronDown, FileSearch } from 'lucide-vue-next'
import { ApiError, readEvidenceCoverage, type PdfLocation, type Report } from '../api'
import { coverageRows } from '../evidenceCoverage'
import ReportPassage from './ReportPassage.vue'

const props = defineProps<{ runId: string; digest: string; report: Report }>()
const emit = defineEmits<{ page: [location: PdfLocation]; evidence: [id: string]; reload: [] }>()
const panel = useId()
const rows = shallowRef<ReturnType<typeof coverageRows>>()
const expanded = ref(false)
const original = ref(false)
const error = ref('')
const groups = { unused: '未引用', cited: '最终引用' }
const step = 4
const active = ref<{ id: string; group: keyof typeof groups; limit: number }>()
let request: AbortController | undefined

// ReportView keys us by run and report digest. A different revision must not
// inherit the previous selection, cached response or in-flight request.
onBeforeUnmount(() => request?.abort())
async function load() {
  request?.abort()
  const controller = new AbortController()
  request = controller
  error.value = ''
  try {
    const data = await readEvidenceCoverage(props.runId, props.digest, controller.signal)
    if (controller.signal.aborted) return
    rows.value = coverageRows(data, props.digest, props.report)
    if (!rows.value) error.value = '片段记录与当前报告不一致，请重新读取报告。'
  } catch (reason) {
    if (!controller.signal.aborted) {
      error.value = reason instanceof ApiError && reason.status === 409
        ? '无法确认这份报告的归档版本，请重新读取报告。'
        : '暂时无法读取本机片段记录，请重试。'
    }
  }
}
function toggle() {
  expanded.value = !expanded.value
  if (!expanded.value) request?.abort()
  else if (!rows.value) void load()
}
function showing(id: string, group: keyof typeof groups) {
  return active.value?.id === id && active.value.group === group
}
function select(id: string, group: keyof typeof groups) {
  active.value = showing(id, group) ? undefined : { id, group, limit: step }
}
</script>

<template>
  <section class="coverage" aria-label="证据去向">
    <button type="button" class="toggle" aria-label="证据去向" :aria-controls="panel"
      :aria-expanded="expanded" @click="toggle">
      <FileSearch :size="17" aria-hidden="true" />证据去向
      <span class="muted">按篇核对检索、预选与引用</span>
      <ChevronDown :size="16" class="chevron" aria-hidden="true" />
    </button>
    <div v-show="expanded" :id="panel" class="panel">
      <div v-if="error" role="alert" class="actions">
        {{ error }}
        <button type="button" class="text-button" @click="load">重试</button>
        <button type="button" class="text-button" @click="emit('reload')">重新读取报告</button>
      </div>
      <template v-else-if="rows">
        <p class="muted">仅查看本机归档，不调用模型。片段跨轮去重。写作预选表示至少一次写作尝试选中过该片段，无法确认模型实际读到。</p>
        <p class="caution">未引用片段未经结论核验，请回到 PDF 原页核对。</p>
        <article v-for="row in rows" :key="row.paper.paper_id" :aria-label="row.displayTitle">
          <h4>{{ row.displayTitle }}</h4>
          <div class="counts">
            <span>检索返回 {{ row.paper.hits.length }}</span>
            <span>写作预选 {{ row.selected }}</span>
            <div class="actions">
              <template v-for="(label, key) in groups" :key="key">
                <button v-if="row[key].length" type="button" class="text-button"
                  :aria-expanded="showing(row.paper.paper_id, key)" @click="select(row.paper.paper_id, key)">
                  {{ label }} {{ row[key].length }}
                  <ChevronDown :size="14" class="chevron" aria-hidden="true" />
                </button>
                <span v-else>{{ label }} 0</span>
              </template>
            </div>
          </div>
          <template v-if="active?.id === row.paper.paper_id">
            <div class="reading-options">
              <label><input v-model="original" type="checkbox" />保留原文换行</label>
              <span class="muted">{{ original ? '显示完整片段' : '按屏宽折行，表格请核对原页' }}</span>
            </div>
            <ol :aria-label="groups[active.group] + '片段'">
              <li v-for="hit in row[active.group].slice(0, active.limit)"
                :key="hit.evidence_id">
                <div class="actions">
                  <button type="button" class="text-button" @click="emit('page', {
                    paper_id: row.paper.paper_id, sha256: row.paper.sha256, title: row.paper.title,
                    page: hit.page, excerpt: hit.excerpt, section: hit.section,
                  })"><BookOpen :size="14" aria-hidden="true" />打开 PDF 第 {{ hit.page }} 页</button>
                  <button v-if="hit.citation != null" type="button" class="text-button"
                    @click="emit('evidence', hit.evidence_id)">查看引用 [{{ hit.citation }}]</button>
                  <span v-else class="caution">未引用</span>
                  <span class="muted">{{ hit.selected ? '曾预选' : '未预选' }}</span>
                </div>
                <p v-if="hit.rounds.length || hit.section" class="muted">
                  <template v-if="hit.rounds.length">第 {{ hit.rounds.join('、') }} 轮</template>
                  <template v-if="hit.rounds.length && hit.section"> · </template>{{ hit.section }}
                </p>
                <ReportPassage kind="excerpt" :text="hit.excerpt" :original="original" />
              </li>
            </ol>
            <button v-if="active.limit < row[active.group].length"
              type="button" class="text-button" @click="active.limit += step">显示更多片段</button>
          </template>
        </article>
      </template>
      <p v-else-if="expanded" class="muted" role="status">正在读取本机片段记录…</p>
    </div>
  </section>
</template>

<style scoped>
.coverage { padding-inline: clamp(14px, 2vw, 24px); border-bottom: 1px solid var(--line); }
.toggle { display: flex; align-items: center; width: 100%; gap: 8px; padding: 14px 0; border: 0; background: transparent; color: var(--accent); font-size: 14px; font-weight: 680; }
.toggle .muted { text-align: left; font-weight: 450; flex: 1; }
.toggle svg { flex-shrink: 0; }
[aria-expanded=true] > .chevron { transform: rotate(180deg); }
.panel { padding-bottom: 14px; font-size: 12px; line-height: 1.6; overflow-wrap: anywhere; }
.caution { color: var(--warning); }
[role=alert] { color: var(--danger); }
article { border: 1px solid var(--edge); padding: 10px 12px; border-radius: 10px; margin-top: 9px; }
h4 { font-size: 13px; margin: 0 0 3px; font-weight: 600; }
.counts, .actions { display: flex; align-items: center; flex-wrap: wrap; gap: 4px 12px; }
.counts { color: var(--muted); font-variant-numeric: tabular-nums; }
.counts .actions { margin-left: auto; }
.counts button[aria-expanded=true] { text-decoration: underline; text-underline-offset: 3px; }
ol { list-style: none; margin: 7px 0 0; padding: 0; }
li { padding: 8px 0; border-top: 1px solid var(--line); }
.reading-options, .reading-options label { display: flex; align-items: center; }
.reading-options { flex-wrap: wrap; margin-top: 5px; gap: 2px 12px; }
.reading-options label { gap: 5px; min-height: 26px; cursor: pointer; font-weight: 550; font-size: 12px; }
.reading-options input { accent-color: var(--accent); margin: 0; width: 15px; height: 15px; }
@media (max-width: 540px) {
  .toggle { font-size: 13px; gap: 5px; }
  .toggle .muted { font-size: 11px; }
  .counts .actions { flex-basis: 100%; }
}
</style>
