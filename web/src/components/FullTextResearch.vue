<script setup lang="ts">
import { computed, onUnmounted, ref, watch } from 'vue'
import { ArrowRight, BookOpen, FileSearch, Search, X } from 'lucide-vue-next'
import { post, type FullTextResult, type LibraryPaper, type PdfLocation } from '../api'
import PdfPreview from './PdfPreview.vue'

const props = defineProps<{ papers: LibraryPaper[]; modelReady: boolean }>()
const emit = defineEmits<{ settings: []; started: [id: string]; remove: [id: string] }>()
const starting = defineModel<boolean>('starting', { required: true })
const ids = computed(() => props.papers.map(item => item.id))
const versions = computed(() => Object.fromEntries(props.papers.map(item => [item.id, item.pdf_sha256])))
const question = ref('')
const keyword = ref('')
const searching = ref(false)
const result = ref<FullTextResult>()
const preview = ref<PdfLocation>()
const error = ref('')
const searchError = ref('')
let sequence = 0
function resetSearch() {
  sequence++
  result.value = preview.value = undefined
  searchError.value = ''
  searching.value = false
}
watch(ids, () => {
  error.value = ''
  resetSearch()
})
watch(keyword, resetSearch)
onUnmounted(resetSearch)

async function search() {
  if (searching.value || !keyword.value.trim() || !ids.value.length) return
  resetSearch()
  const version = sequence
  searching.value = true
  try {
    const page = await post<FullTextResult>('/api/library/search', {
      paper_ids: ids.value, pdf_versions: versions.value, query: keyword.value.trim(),
    })
    if (version === sequence) result.value = page
  } catch (reason) {
    if (version === sequence) searchError.value = (reason as Error).message
  } finally {
    if (version === sequence) searching.value = false
  }
}
async function start() {
  if (starting.value || !props.modelReady || !question.value.trim() || !ids.value.length) return
  starting.value = true
  error.value = ''
  try {
    const run = await post<{ run_id: string }>('/api/runs', {
      question: question.value.trim(), library_ids: ids.value, pdf_versions: versions.value, mode: 'live', allow_external: true,
      max_rounds: 3, max_tools: 8, max_model_calls: 8,
    })
    emit('started', run.run_id)
  } catch (reason) {
    error.value = (reason as Error).message
  } finally { starting.value = false }
}
</script>

<template>
  <section class="research" aria-label="论文全文研究">
    <form class="card panel" @submit.prevent="start">
      <h2><BookOpen :size="19" />{{ papers.length > 1 ? '跨论文对比' : '全文研究' }}</h2>
      <div v-if="papers.length" class="selection">
        <button v-for="item in papers" :key="item.id" type="button" :disabled="starting"
          :aria-label="'取消选择 ' + item.title" @click="emit('remove', item.id)">
          <span>{{ item.title }}</span><X :size="14" />
        </button>
      </div>
      <p v-else class="muted">从论文列表选择带 PDF 的条目。选择多篇即可对比研究。</p>
      <label for="pdf-question">研究问题</label>
      <textarea id="pdf-question" v-model="question" rows="3" maxlength="4000" :disabled="starting"
        :placeholder="papers.length > 1 ? '这些论文的方法和实验设置有什么差异？哪些结果可以直接比较？' : '这篇论文解决了什么问题？请结合实验结果说明。'"></textarea>
      <p v-if="error" class="notice danger" role="alert">{{ error }}</p>
      <div class="actions">
        <span class="muted">仅研究所选 PDF，引用可回到原页。</span>
        <button v-if="modelReady" class="button primary" type="submit" :disabled="starting || !papers.length || !question.trim()">
          {{ starting ? '正在准备全文…' : '开始研究' }}<ArrowRight :size="16" />
        </button>
        <button v-else class="button secondary" type="button" @click="emit('settings')">连接模型</button>
      </div>
    </form>
    <form class="card panel" aria-label="本机全文检索" @submit.prevent="search">
      <h2><FileSearch :size="19" />在所选论文中查找</h2>
      <div class="lookup">
        <input v-model="keyword" type="search" aria-label="全文关键词" maxlength="500" placeholder="输入原文关键词，例如 feedback">
        <button class="button secondary" :disabled="searching || !papers.length || !keyword.trim()">
          <Search :size="15" />查找
        </button>
      </div>
      <p v-if="searchError" class="notice danger" role="alert">{{ searchError }}</p>
      <p v-else-if="searching" class="muted" role="status">正在本机解析和检索 PDF…</p>
      <template v-else-if="result">
        <p class="muted" role="status">{{ result.total_pages }} 页中有 {{ result.pages }} 页可检索 ·
          {{ result.hits.length ? '展示 ' + result.hits.length + ' 个片段' : '没有匹配的片段，请尝试其他关键词' }}</p>
        <button v-for="hit in result.hits" :key="hit.paper_id + '-' + hit.page + '-' + hit.start"
          type="button" class="hit" @click="preview = hit">
          <strong>{{ hit.title }} · 第 {{ hit.page }} 页</strong>
          <span v-if="hit.section" class="muted">{{ hit.section }}</span>
          <span class="excerpt">{{ hit.excerpt }}</span>
        </button>
      </template>
      <p v-else class="muted">关键词检索在本机运行，无需连接模型。</p>
    </form>
    <PdfPreview v-if="preview" :location="preview" @close="preview = undefined" />
  </section>
</template>

<style scoped>
.research, .panel { display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; }
.panel { gap: 12px; padding: 20px; }
h2, .selection, .actions, .lookup, .selection button { display: flex; align-items: center; gap: 8px; }
h2 svg { color: var(--accent); }
.selection, .actions { flex-wrap: wrap; }
.selection button { min-width: 0; max-width: 100%; color: var(--accent); background: var(--tint); border-radius: 8px; border: none; padding: 7px 10px; font-size: 13px; }
.selection span { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.selection svg { flex-shrink: 0; }
.actions { justify-content: space-between; }
label { font-size: 14px; font-weight: 600; }
input { flex: 1; min-width: 0; min-height: 40px; font-size: 14px; border: 1px solid var(--edge); background: var(--field); border-radius: 9px; padding: 8px 12px; }
.hit { display: grid; gap: 4px; text-align: left; background: transparent; border: none; border-top: 1px solid var(--line); padding: 12px 0 0; font-size: 13px; overflow-wrap: anywhere; }
.hit strong { color: var(--accent); }
.hit:hover strong { text-decoration: underline; }
.excerpt { display: -webkit-box; -webkit-line-clamp: 4; -webkit-box-orient: vertical; line-height: 1.58; overflow: hidden; }
</style>
