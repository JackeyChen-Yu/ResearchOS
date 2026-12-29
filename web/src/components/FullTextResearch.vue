<script setup lang="ts">
import { computed, onUnmounted, ref, shallowRef, watch } from 'vue'
import { ArrowRight, BookOpen, CircleStop, FileSearch, Search, X } from 'lucide-vue-next'
import { post, type Config, type FullTextResult, type LibraryPaper, type PdfLocation, type RetrievalMode } from '../api'
import PdfPreview from './PdfPreview.vue'
import SearchResults from './SearchResults.vue'
import SearchComparison from './SearchComparison.vue'
import { useDrafts } from '../drafts'
import { submissionLocked, submitRun } from '../submission'
import { focusFind } from '../findKeys'

const props = defineProps<{ papers: LibraryPaper[]; changedSelection: boolean; model?: string; endpoint?: string; config: Config | null }>()
const drafts = useDrafts()
const prior = drafts.state.fullText
const emit = defineEmits<{ settings: []; started: [id: string]; remove: [id: string] }>()
const starting = defineModel<boolean>('starting', { required: true })
const ids = computed(() => props.papers.map(item => item.id))
const versions = computed(() => Object.fromEntries(props.papers.map(item => [item.id, item.pdf_sha256])))
const question = ref(prior?.text ?? '')
const keyword = ref('')
const lookup = ref<HTMLInputElement>()
defineExpose({ focusSearch: (target: EventTarget | null) => focusFind(target, lookup.value) })
const modes = computed(() => (['baseline', 'embedding', 'rrf', 'rerank'] as const)
  .filter(value => value === 'baseline' || props.config?.retrieval_modes?.includes(value)))
const mode = ref<RetrievalMode>(prior && modes.value.includes(prior.mode) ? prior.mode : 'baseline')
watch([question, mode, versions], () => drafts.saveFullText(question.value, mode.value, props.papers))
const labels = {
  baseline: '关键词 · BM25', embedding: '语义 · 本地向量',
  rrf: '混合 · BM25 + 向量（RRF）', rerank: '混合 + 重排序',
}
const retrieval = computed(() => mode.value === 'baseline' ? undefined : mode.value)
const service = computed(() => {
  try { return props.endpoint ? new URL(props.endpoint).host : '' }
  catch { return '' }
})
const limits = computed(() => ({
  max_model_calls: Math.min(8, props.config?.max_model_calls ?? 8),
  max_tools: Math.min(8, props.config?.max_tools ?? 8),
  max_rounds: Math.min(3, props.config?.max_rounds ?? 3, props.config?.round_limit ?? 3),
}))
const request = computed(() => ({
  question: question.value.trim(), library_ids: ids.value, pdf_versions: versions.value,
  library_titles: Object.fromEntries(props.papers.map(paper => [paper.id, paper.title])),
  mode: 'live', retrieval: retrieval.value, ...limits.value,
}))
const canStart = computed(() => !starting.value && !submissionLocked.value && !!props.model && limits.value.max_model_calls >= 4
  && ids.value.length > 0 && !!question.value.trim())
const confirmation = ref<HTMLDialogElement>()
// A focus refresh may replace the config object without changing the approved request.
const context = computed(() => JSON.stringify([
  props.model, props.endpoint, request.value,
]))
let reviewed = ''
const activeSearch = shallowRef<AbortController>()
const searching = computed(() => !!activeSearch.value)
const result = ref<FullTextResult>()
const preview = ref<PdfLocation>()
const error = ref('')
const searchError = ref('')
let sequence = 0
function resetSearch() {
  sequence++
  activeSearch.value?.abort()
  activeSearch.value = undefined
  result.value = preview.value = undefined
  searchError.value = ''
}
function staleComparison() {
  resetSearch()
  searchError.value = '两次查找的原件、连接或名次无法核对，请刷新论文库后重新查找。'
}
watch(modes, available => {
  if (!available.includes(mode.value)) mode.value = 'baseline'
})
watch([versions, mode], resetSearch)
watch(keyword, resetSearch)
watch(context, current => {
  error.value = ''
  if (reviewed && reviewed !== current) {
    dismiss()
    error.value = '研究内容或设置已变化，请重新确认。'
  }
})
onUnmounted(resetSearch)

async function search() {
  if (searching.value || !keyword.value.trim() || !ids.value.length) return
  resetSearch()
  const version = sequence
  activeSearch.value = new AbortController()
  try {
    const page = await post<FullTextResult>('/api/library/search', {
      paper_ids: ids.value, pdf_versions: versions.value, query: keyword.value.trim(),
      retrieval: retrieval.value,
    }, activeSearch.value.signal)
    if (version === sequence) result.value = page
  } catch (reason) {
    if (version === sequence) searchError.value = (reason as Error).message
  } finally {
    if (version === sequence) activeSearch.value = undefined
  }
}
function review() {
  if (!canStart.value || confirmation.value?.open) return
  error.value = ''
  reviewed = context.value
  confirmation.value?.showModal()
}
function dismiss() {
  reviewed = ''
  confirmation.value?.close()
}
async function start() {
  if (!canStart.value || !confirmation.value?.open || reviewed !== context.value) return
  // Consume this confirmation synchronously, before Vue propagates v-model to the parent.
  dismiss()
  starting.value = true
  error.value = ''
  try {
    const run = await submitRun('/api/runs', {
      ...request.value, allow_external: true,
    })
    if (!run) return
    drafts.state.fullText = null
    emit('started', run.run_id)
  } catch (reason) {
    error.value = (reason as Error).message
  } finally { starting.value = false }
}
</script>

<template>
  <section class="research" aria-label="论文全文研究">
    <form class="card panel" @submit.prevent="review">
      <h2><BookOpen :size="19" />{{ papers.length > 1 ? '跨论文对比' : '全文研究' }}</h2>
      <p v-if="changedSelection" class="notice" role="status">草稿中的 PDF 已更换或移除。问题已保留，请重新选择论文。</p>
      <div v-if="papers.length" class="selection">
        <button v-for="item in papers" :key="item.id" type="button" :disabled="starting"
          :aria-label="'取消选择 ' + item.title" @click="emit('remove', item.id)">
          <span>{{ item.title }}</span><X :size="14" />
        </button>
      </div>
      <p v-else class="muted">从论文列表选择带 PDF 的条目。选择多篇即可对比研究。</p>
      <div v-if="modes.length > 1" class="retrieval">
        <label for="pdf-retrieval">检索方式</label>
        <select id="pdf-retrieval" v-model="mode" :disabled="starting" aria-describedby="pdf-retrieval-hint">
          <option v-for="value in modes" :key="value" :value="value">{{ labels[value] }}</option>
        </select>
        <span id="pdf-retrieval-hint" class="muted">
          用于本机查找和全文研究<span v-if="mode === 'rerank'">。本机 CPU 分批重排序，可能需要更长时间。</span>
        </span>
      </div>
      <label for="pdf-question">研究问题</label>
      <textarea id="pdf-question" v-model="question" rows="3" maxlength="4000" :disabled="starting"
        :placeholder="papers.length > 1 ? '这些论文的方法和实验设置有什么差异？哪些结果可以直接比较？' : '这篇论文解决了什么问题？请结合实验结果说明。'"></textarea>
      <div v-if="question.trim()" class="controls-head">
        <span class="muted">草稿仅在当前窗口保留</span>
        <button type="button" class="text-button" :disabled="starting" @click="question = ''">清空问题</button>
      </div>
      <p v-if="error" class="notice danger" role="alert">{{ error }}</p>
      <div class="actions">
        <span v-if="model && limits.max_model_calls < 4" class="muted">全文研究至少需要 4 次模型请求额度，仍可在本机查找。</span>
        <span v-else class="muted">全文研究最多 {{ limits.max_model_calls }} 次模型请求，可能产生费用。</span>
        <button v-if="model" class="button primary" type="submit" :disabled="!canStart" aria-haspopup="dialog">
          {{ starting ? '正在准备全文…' : '开始研究' }}<ArrowRight :size="16" />
        </button>
        <button v-else class="button secondary" type="button" @click="emit('settings')">连接模型</button>
      </div>
    </form>
    <dialog ref="confirmation" class="confirm-dialog" aria-labelledby="pdf-review-title"
      aria-describedby="pdf-review-scope pdf-review-budget" @cancel.prevent="dismiss">
      <h2 id="pdf-review-title">确认全文研究</h2>
      <div class="review-selection" tabindex="0" aria-label="本次问题和论文">
        <strong>{{ request.question }}</strong>
        <ul><li v-for="paper in papers" :key="paper.id">{{ paper.title }}</li></ul>
      </div>
      <p id="pdf-review-scope">将研究问题、所选论文标题、相关原文片段（含命中的表格）与页码、研究上下文发送给模型
        <strong>{{ model }}</strong><template v-if="service">（{{ service }}）</template>。</p>
      <p class="muted">仅在所选 PDF 中检索，不发送 PDF 文件和笔记，不访问外部论文接口。</p>
      <p>{{ labels[mode] }} · 最多 {{ limits.max_rounds }} 轮，最多 {{ limits.max_tools }} 次本机检索。</p>
      <p id="pdf-review-budget"><strong>最多 {{ limits.max_model_calls }} 次模型请求</strong>，可能产生费用。</p>
      <div class="control-actions">
        <button type="button" class="button secondary" autofocus @click="dismiss">取消</button>
        <button type="button" class="button primary" :disabled="!canStart" @click="start">确认开始研究</button>
      </div>
    </dialog>
    <form class="card panel" aria-label="本机全文检索" @submit.prevent="search">
      <h2><FileSearch :size="19" />在所选论文中查找<span class="muted">本机免费</span></h2>
      <div class="lookup">
        <input ref="lookup" v-model="keyword" type="search" aria-label="全文关键词" maxlength="500"
          aria-keyshortcuts="Meta+f Control+f" title="本机全文查找（⌘F / Ctrl+F）"
          :placeholder="retrieval ? '输入问题或关键词，例如如何利用反馈' : '输入原文关键词，例如 feedback'">
        <button class="button secondary" :disabled="searching || !papers.length || !keyword.trim()">
          <Search :size="15" />查找
        </button>
        <button v-if="searching" type="button" class="icon-button" title="取消查找" aria-label="取消查找" @click="resetSearch">
          <CircleStop :size="18" />
        </button>
      </div>
      <p v-if="searchError" class="notice danger" role="alert">{{ searchError }}</p>
      <p v-else-if="searching" class="muted" role="status">正在本机解析和检索 PDF…</p>
      <template v-else-if="result">
        <p class="muted" role="status">{{ result.total_pages }} 页中有 {{ result.pages }} 页可检索 ·
          {{ result.hits.length ? '共返回 ' + result.hits.length + ' 个片段' : '没有匹配的片段，请尝试其他关键词' }}
          <template v-if="result.encoding">
            · {{ result.encoding.passages ? '本机编码 ' + result.encoding.passages + ' 段' : '已复用段落向量' }}
            <template v-if="result.encoding.scored_pairs"> · 重排 {{ result.encoding.scored_pairs }} 段</template>
          </template>
        </p>
        <details v-if="result.inference" class="inference muted">
          <summary>本机推理配置</summary>
          <p>CPU · 算子内线程 {{ result.inference.intra_op_num_threads }} · E5 每批最多 {{ result.inference.embedding.batch_size }} 段<template v-if="result.inference.reranker"> · 重排每批最多 {{ result.inference.reranker.batch_size }} 对</template></p>
          <p>ONNX Runtime {{ result.inference.runtime.onnxruntime }} · Tokenizers {{ result.inference.runtime.tokenizers }} · NumPy {{ result.inference.runtime.numpy }}</p>
          <p v-if="Object.values(result.inference.runtime).includes('unavailable')">部分依赖版本未知，跨设备比较时请核对运行环境。</p>
        </details>
        <SearchComparison :base="result" :method="mode" :modes="modes" :query="keyword.trim()"
          :versions="versions" :ids="ids" @stale="staleComparison" @preview="preview = $event">
          <SearchResults :result="result" :papers="papers" @preview="preview = $event" />
        </SearchComparison>
      </template>
      <p v-else-if="mode === 'rerank'" class="muted">混合检索后，由本机 Cross-Encoder 对候选片段重新评分。查找无需联网。</p>
      <p v-else-if="retrieval" class="muted">查找时使用本机向量模型，无需联网。</p>
      <p v-else class="muted">关键词检索在本机运行，无需连接模型。</p>
    </form>
    <PdfPreview v-if="preview" :location="preview" @close="preview = undefined" />
  </section>
</template>

<style scoped>
.research, .panel { display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; }
.panel { gap: 12px; padding: 20px; }
.inference { font-size: 12px; line-height: 1.6; overflow-wrap: anywhere; }
.inference summary { color: var(--accent); cursor: pointer; }
.inference p { margin-top: 4px; }
h2, .selection, .actions, .lookup, .selection button { display: flex; align-items: center; gap: 8px; }
h2 svg { color: var(--accent); }
.selection, .actions { flex-wrap: wrap; }
.selection button { min-width: 0; max-width: 100%; color: var(--accent); background: var(--tint); border-radius: 8px; border: none; padding: 7px 10px; font-size: 13px; }
.selection span { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.selection svg { flex-shrink: 0; }
.actions { justify-content: space-between; }
.confirm-dialog { font-size: 14px; line-height: 1.6; overflow-wrap: anywhere; }
.review-selection { margin-top: 12px; max-height: min(23dvh, 170px); overflow: auto; background: var(--field); padding: 10px 12px; border-radius: 9px; }
.review-selection strong { white-space: pre-wrap; }
.review-selection ul { margin: 5px 0 0; padding-inline-start: 18px; color: var(--muted); }
.retrieval { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; }
.retrieval select { width: auto; max-width: 100%; min-height: 32px; font-size: 13px; }
label { font-size: 14px; font-weight: 600; }
input { flex: 1; min-width: 0; min-height: 40px; font-size: 14px; border: 1px solid var(--edge); background: var(--field); border-radius: 9px; padding: 8px 12px; }
</style>
