<script setup lang="ts">
import { computed, nextTick, ref, useId } from 'vue'
import { ChevronDown, Search } from 'lucide-vue-next'
import type { Claim, Comparison, ComparisonPaper, Dimension, Report } from '../api'
import { dimensions, hasUnlisted, paperCitations } from '../comparisonCitations'
import { submissionLocked, submitRun } from '../submission'
import { labeledTitle, type FileLabels } from '../libraryIdentity'

const props = defineProps<{
  runId: string; comparison: Comparison; references: Report['references']
  fileLabels: FileLabels; model?: string; readOnly?: boolean
}>()
const paperTitle = (paper: ComparisonPaper) => labeledTitle(paper.title, props.fileLabels.get(paper.sha256))
const emit = defineEmits<{ started: [id: string]; evidence: [id: string] }>()
defineSlots<{ default(props: { claim: Claim }): unknown }>()
const citations = computed(() => paperCitations(props.comparison.papers, props.references))
const incomplete = computed(() => hasUnlisted(props.comparison))
const panel = useId()
const expanded = ref<string>()
const cell = (paper: ComparisonPaper, field: Dimension) => paper.library_id + ':' + field
function toggle(paper: ComparisonPaper, field: Dimension) {
  const key = cell(paper, field)
  expanded.value = expanded.value === key ? undefined : key
}
const dialog = ref<HTMLDialogElement>()
const gap = ref<{ paper: ComparisonPaper; field: Dimension }>()
const pending = ref(false)
const error = ref('')

async function reviewGap(paper: ComparisonPaper, field: Dimension) {
  if (pending.value || props.readOnly) return
  gap.value = { paper, field }
  error.value = ''
  await nextTick()
  dialog.value?.showModal()
}
async function supplement() {
  if (pending.value || !gap.value || !props.model || props.readOnly) return
  pending.value = true
  error.value = ''
  const { paper, field } = gap.value
  try {
    const run = await submitRun(`/api/runs/${props.runId}/supplement`, {
      library_id: paper.library_id, field, allow_external: true,
    })
    dialog.value?.close()
    if (run) emit('started', run.run_id)
  } catch (reason) {
    error.value = (reason as Error).message
  } finally { pending.value = false }
}
</script>

<template>
  <section class="report-section comparison" aria-labelledby="comparison-title">
    <h3 id="comparison-title">跨论文对比</h3>
    <p v-if="incomplete" class="muted">本表只列单独归类的陈述，正文或引文中可能还有相关信息。</p>
    <div class="scroll" tabindex="0" role="region" aria-label="横向查看论文对比">
      <table aria-labelledby="comparison-title" :style="{ '--papers': comparison.papers.length }">
        <thead>
          <tr>
            <th scope="col">对比项</th>
            <th v-for="paper in comparison.papers" :key="paper.library_id" scope="col">{{ paperTitle(paper) }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(label, field) in dimensions" :key="field">
            <th scope="row">{{ label }}</th>
            <td v-for="paper in comparison.papers" :key="paper.library_id">
              <template v-if="paper.cells[field]">
                <div class="fact"><slot :claim="paper.cells[field]" /></div>
                <div v-for="item in paper.additional_claims?.[field]" :key="item.claim_id" class="fact">
                  <slot :claim="item" />
                </div>
              </template>
              <div v-else class="missing">
                <span class="muted">未单列</span>
                <button v-if="citations.has(paper.library_id)" type="button" class="text-button links-toggle"
                  :aria-label="'看本篇引文 · ' + paperTitle(paper) + ' · ' + label"
                  :aria-expanded="expanded === cell(paper, field)"
                  :aria-controls="expanded === cell(paper, field) ? panel : undefined" @click="toggle(paper, field)">
                  看本篇引文<ChevronDown :size="12" aria-hidden="true" />
                </button>
                <div v-if="expanded === cell(paper, field) && citations.has(paper.library_id)"
                  :id="panel" role="group" :aria-label="paperTitle(paper) + ' 的本篇引文'" class="paper-links">
                  <span class="muted">本篇引文，未按对比项筛选</span>
                  <button v-for="item in citations.get(paper.library_id)" :key="item.id" type="button"
                    class="text-button" @click="emit('evidence', item.id)">
                    [{{ item.number }}] 第 {{ item.page }} 页
                  </button>
                </div>
                <button v-if="!readOnly" type="button" class="text-button" :disabled="pending || submissionLocked"
                  :aria-label="'补查 ' + paperTitle(paper) + ' 的' + label" @click="reviewGap(paper, field)">
                  <Search :size="13" />补查
                </button>
              </div>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <h3>实验条件与可比性</h3>
    <p v-if="comparison.conditions" class="conditions"><slot :claim="comparison.conditions" /></p>
    <p v-else class="muted">未单列</p>
    <dialog ref="dialog" class="confirm-dialog" aria-labelledby="supplement-title"
      @cancel="pending && $event.preventDefault()">
      <h2 id="supplement-title">定向补查</h2>
      <p v-if="gap">仅查阅《{{ paperTitle(gap.paper) }}》的原版 PDF，补查<strong>{{ dimensions[gap.field] }}</strong>。新任务会单独保存，原报告保持不变。</p>
      <p v-if="model">将原问题、补查目标、该篇论文的相关片段和研究上下文发送给当前模型 {{ model }}。</p>
      <p v-else class="notice">请先在设置中连接模型。</p>
      <p>最多 4 次模型请求，可能产生费用。仅运行 1 轮，最多 2 次本机检索，不访问外部论文接口。</p>
      <p v-if="error" class="notice danger" role="alert">{{ error }}</p>
      <div class="control-actions">
        <button class="button secondary" autofocus :disabled="pending" @click="dialog?.close()">取消</button>
        <button class="button primary" :disabled="pending || submissionLocked || !model" @click="supplement">
          {{ pending ? '正在提交…' : '确认补查' }}
        </button>
      </div>
    </dialog>
  </section>
</template>

<style scoped>
.comparison { --row-label: 84px; overflow-wrap: anywhere; }
.scroll { margin: 12px 0 16px; overflow-x: auto; scroll-padding-inline-start: var(--row-label); border: 1px solid var(--edge); border-radius: 10px; }
table { width: 100%; min-width: calc(var(--row-label) + var(--papers) * 214px); table-layout: fixed; border-spacing: 0; font-size: 13px; line-height: 1.65; }
th, td { padding: 10px 12px; text-align: left; vertical-align: top; }
th { font-weight: 650; background: var(--field); }
tr > :first-child { width: var(--row-label); position: sticky; left: 0; z-index: 1; box-shadow: 1px 0 var(--line); }
tr > :nth-child(n+3) { border-left: 1px solid var(--line); }
tbody tr > * { border-top: 1px solid var(--line); }
.fact + .fact { border-top: 1px solid var(--line); margin-top: 8px; padding-top: 8px; }
.missing, .paper-links { display: flex; align-items: center; gap: 4px 8px; flex-wrap: wrap; }
.missing button { gap: 3px; padding: 4px 2px; }
.links-toggle[aria-expanded=true] svg { transform: rotate(180deg); }
.paper-links { order: 1; flex: 0 0 100%; max-height: 140px; overflow-y: auto; padding: 6px 8px; border-radius: 8px; background: var(--field); }
.paper-links span { width: 100%; }
.paper-links button { font-variant-numeric: tabular-nums; }
.conditions, .confirm-dialog p { font-size: 14px; line-height: 1.7; }
h3 + p { margin-top: 7px; }
</style>
