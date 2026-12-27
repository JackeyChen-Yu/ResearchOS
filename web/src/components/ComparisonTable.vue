<script setup lang="ts">
import { nextTick, ref } from 'vue'
import { Search } from 'lucide-vue-next'
import type { Claim, Comparison, ComparisonPaper, Dimension } from '../api'
import { submissionLocked, submitRun } from '../submission'

const props = defineProps<{ runId: string; comparison: Comparison; model?: string }>()
const emit = defineEmits<{ started: [id: string] }>()
defineSlots<{ default(props: { claim: Claim }): unknown }>()
const dimensions: Record<Dimension, string> = {
  method: '研究方法', dataset: '数据集', metric: '指标',
  budget: '实验预算', result: '主要结果', limitation: '局限',
}
const dialog = ref<HTMLDialogElement>()
const gap = ref<{ paper: ComparisonPaper; field: Dimension }>()
const pending = ref(false)
const error = ref('')

async function reviewGap(paper: ComparisonPaper, field: Dimension) {
  if (pending.value) return
  gap.value = { paper, field }
  error.value = ''
  await nextTick()
  dialog.value?.showModal()
}
async function supplement() {
  if (pending.value || !gap.value || !props.model) return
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
    <div class="scroll" tabindex="0" role="region" aria-label="横向查看论文对比">
      <table aria-labelledby="comparison-title" :style="{ '--papers': comparison.papers.length }">
        <thead>
          <tr>
            <th scope="col">对比项</th>
            <th v-for="paper in comparison.papers" :key="paper.library_id" scope="col">{{ paper.title }}</th>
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
                <span class="muted">未找到依据</span>
                  <button type="button" class="text-button" :disabled="pending || submissionLocked"
                  :aria-label="'补查 ' + paper.title + ' 的' + label" @click="reviewGap(paper, field)">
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
    <p v-else class="muted">未找到依据</p>
    <dialog ref="dialog" class="confirm-dialog" aria-labelledby="supplement-title"
      @cancel="pending && $event.preventDefault()">
      <h2 id="supplement-title">定向补查</h2>
      <p v-if="gap">仅查阅《{{ gap.paper.title }}》的原版 PDF，补查<strong>{{ dimensions[gap.field] }}</strong>。新任务会单独保存，原报告保持不变。</p>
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
table { width: 100%; min-width: calc(var(--row-label) + var(--papers) * 195px); table-layout: fixed; border-spacing: 0; font-size: 13px; line-height: 1.65; }
th, td { padding: 10px 12px; text-align: left; vertical-align: top; }
th { font-weight: 650; background: var(--field); }
tr > :first-child { width: var(--row-label); position: sticky; left: 0; z-index: 1; box-shadow: 1px 0 var(--line); }
tr > :nth-child(n+3) { border-left: 1px solid var(--line); }
tbody tr > * { border-top: 1px solid var(--line); }
.fact + .fact { border-top: 1px solid var(--line); margin-top: 8px; padding-top: 8px; }
.missing { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.missing button { padding: 2px 4px; }
.conditions, .confirm-dialog p { font-size: 14px; line-height: 1.7; }
h3 + p { margin-top: 7px; }
</style>
