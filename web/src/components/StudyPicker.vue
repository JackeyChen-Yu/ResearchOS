<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from 'vue'
import { FileText, Library, Search, X } from 'lucide-vue-next'
import { api, type LibraryPaper } from '../api'
import { displayName, fileLabels } from '../libraryIdentity'

export type StudyPaper = { id: string; title: string; digest: string; name: string }
const papers = defineModel<StudyPaper[]>({ required: true })
const props = defineProps<{ suggestions: string[] }>()
const emit = defineEmits<{ library: []; confirmed: [] }>()
const dialog = ref<HTMLDialogElement>()
const search = ref<HTMLInputElement>()
const query = ref('')
const catalog = ref<LibraryPaper[]>([])
const labels = computed(() => fileLabels(catalog.value))
const chosen = ref<string[]>([])
const loading = ref(false)
const error = ref('')
const changed = ref(false)
let load: AbortController | undefined

const matches = computed(() => {
  const term = query.value.trim().toLowerCase()
  return term ? catalog.value.filter(item =>
    [item.title, ...(item.authors ?? []), item.arxiv_id, item.doi, ...(item.tags ?? [])]
      .some(value => value?.toLowerCase().includes(term))) : catalog.value
})
function available(item: LibraryPaper) {
  return item.has_pdf && /^[a-f0-9]{64}$/.test(item.pdf_sha256 ?? '')
}
function suggested(item: LibraryPaper, id: string) {
  const identifier = id.toLowerCase().replace(/^(arxiv|doi):/i, '')
  return item.arxiv_id?.toLowerCase() === identifier || item.doi?.toLowerCase() === identifier
}
async function open() {
  if (!dialog.value?.open) dialog.value?.showModal()
  query.value = error.value = ''
  search.value?.focus()
  loading.value = true
  changed.value = false
  catalog.value = []
  chosen.value = []
  load?.abort()
  const controller = new AbortController()
  load = controller
  try {
    const items = await api<LibraryPaper[]>('/api/library', { cache: 'no-store', signal: controller.signal })
    if (controller.signal.aborted) return
    catalog.value = items
    // A refreshed library must never silently substitute a changed PDF or title.
    chosen.value = papers.value.filter(p => items.some(item => item.id === p.id && available(item) &&
      item.pdf_sha256 === p.digest && item.title === p.title)).map(p => p.id)
    changed.value = chosen.value.length !== papers.value.length
    for (const id of props.suggestions) {
      const exact = items.filter(item => available(item) && suggested(item, id))
      if (exact.length === 1 && chosen.value.length < 3 && !chosen.value.includes(exact[0].id)) {
        chosen.value.push(exact[0].id)
      }
    }
  } catch {
    if (!controller.signal.aborted) error.value = '无法读取论文库'
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}
function confirm() {
  if (!chosen.value.length || chosen.value.length > 3) return
  papers.value = chosen.value.map(id => {
    const item = catalog.value.find(p => p.id === id)!
    return { id, title: item.title, digest: item.pdf_sha256!, name: displayName(item, labels.value) }
  })
  emit('confirmed')
  dialog.value?.close()
}
function goToLibrary() {
  dialog.value?.close()
  emit('library')
}
defineExpose({ open })
onBeforeUnmount(() => load?.abort())
</script>

<template>
  <section class="study-picker" aria-label="指定论文">
    <div class="controls-head">
      <button class="button secondary compact" type="button" aria-haspopup="dialog" @click="open">
        <Library :size="16" />从论文库选择
      </button>
      <span class="muted">{{ papers.length ? '已选 ' + papers.length + ' / 3 篇' : '1–3 篇 PDF' }}</span>
    </div>
    <div v-for="paper in papers" :key="paper.id" class="chosen">
      <FileText :size="16" /><span>{{ paper.name }}</span>
      <button type="button" class="icon-button" :aria-label="'移除 ' + paper.name"
        @click="papers = papers.filter(p => p.id !== paper.id)"><X :size="16" /></button>
    </div>
    <div v-if="suggestions.length" class="controls-head">
      <button type="button" class="text-button" @click="open">核对报告选读 · {{ suggestions.length }} 篇</button>
      <button type="button" class="icon-button" aria-label="清除选读建议" @click="emit('confirmed')"><X :size="16" /></button>
    </div>
    <dialog ref="dialog" class="confirm-dialog" aria-label="从论文库选择" @close="load?.abort()">
      <div class="picker-body">
        <div class="controls-head">
          <h2>从论文库选择</h2>
          <button class="icon-button" type="button" aria-label="取消选择" @click="dialog?.close()"><X :size="18" /></button>
        </div>
        <div class="search">
          <Search :size="16" />
          <input ref="search" v-model="query" type="search" aria-label="搜索库中论文"
            placeholder="搜索标题、作者、标签或标识" autofocus @keydown.enter.prevent>
        </div>
        <p v-if="suggestions.length" class="muted">报告选读 · {{ suggestions.join('、') }}</p>
        <p v-if="changed" class="notice" role="alert">原论文已更改或移除，请重新选择。</p>
        <div class="results">
          <p v-if="loading" class="muted" role="status">读取中…</p>
          <p v-else-if="error" role="alert">{{ error }} <button type="button" class="text-button" @click="open">重试</button></p>
          <p v-else-if="!matches.length" class="muted">{{ catalog.length ? '没有匹配的论文' : '论文库暂无论文' }}</p>
          <label v-for="item in matches" :key="item.id">
            <input v-model="chosen" :value="item.id" type="checkbox" :aria-label="displayName(item, labels)"
              :disabled="!available(item) || (chosen.length >= 3 && !chosen.includes(item.id))">
            <span>{{ displayName(item, labels) }}
              <small v-if="item.authors?.length || item.published_at" class="muted">
                {{ [item.authors?.slice(0, 2).join('、'), item.published_at?.slice(0, 4)].filter(Boolean).join(' · ') }}
              </small>
            </span>
            <small v-if="!available(item)" class="muted">无 PDF</small>
          </label>
        </div>
        <div class="controls-head">
          <button type="button" class="text-button" @click="goToLibrary">前往论文库</button>
          <div class="control-actions">
            <span class="muted" role="status">已选 {{ chosen.length }} / 3</span>
            <button type="button" class="button primary compact" :disabled="!chosen.length" @click="confirm">确认选择</button>
          </div>
        </div>
      </div>
    </dialog>
  </section>
</template>

<style scoped>
.study-picker { display: grid; gap: 8px; min-width: 0; overflow-wrap: anywhere; }
.chosen, .search, .results label { display: flex; gap: 10px; align-items: center; font-size: 14px; }
.chosen { border-radius: 8px; background: var(--tint); padding: 4px 6px 4px 12px; }
.chosen svg { color: var(--accent); flex: none; }
.chosen button { margin-left: auto; }
dialog.confirm-dialog { width: min(560px, calc(100vw - 24px)); padding: 0; }
.picker-body .control-actions { margin-top: 0; }
.picker-body { padding: clamp(14px, 3vw, 22px); display: flex; flex-direction: column; gap: 14px; max-height: 85dvh; }
.search { background: var(--field); border: 1px solid var(--edge); color: var(--muted); padding: 0 10px; border-radius: 8px; }
.search:focus-within { border-color: var(--accent); }
.search input { flex: 1; min-width: 0; background: none; padding: 10px 0; color: var(--text); border: none; outline: none; }
.results { overflow-y: auto; max-height: 46dvh; border-bottom: 1px solid var(--line); }
.results p { text-align: center; padding-block: 32px; }
.results label { border-radius: 8px; cursor: pointer; padding: 12px; font-weight: 500; line-height: 1.5; }
.results label:hover { background: var(--field); }
.results label:has(:checked) { background: var(--tint); color: var(--accent); }
.results label:has(:disabled) { color: var(--muted); cursor: default; }
.results label > small { white-space: nowrap; margin-left: auto; }
.results input { flex: none; width: 16px; height: 16px; margin: 0; }
.results small { display: block; font-weight: 400; }
</style>
