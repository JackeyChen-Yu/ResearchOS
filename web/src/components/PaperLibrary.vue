<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { BookOpen, CheckCircle2, Circle, FileSearch, FileText, Library, Plus, RefreshCw, Upload } from 'lucide-vue-next'
import { api, post, uploadPdf, type Config, type LibraryPaper } from '../api'
import PaperWorkspace from './PaperWorkspace.vue'
import PdfExplanations from './PdfExplanations.vue'
import LibraryBackup from './LibraryBackup.vue'
import LibraryExport from './LibraryExport.vue'
import FullTextResearch from './FullTextResearch.vue'
import { useDrafts } from '../drafts'
import { focusFind } from '../findKeys'

const props = defineProps<{ initialId: string; model?: string; endpoint?: string; config: Config | null }>()
const emit = defineEmits<{ settings: []; started: [id: string] }>()
const researching = ref(false)
const drafts = useDrafts()
const changedSelection = ref(false)
const starting = ref(false)
const selected = ref<string[]>([])
const selectedPapers = computed(() => papers.value.filter(item => selected.value.includes(item.id)))
const statuses = { unread: '未读', reading: '在读', read: '已读' }
const papers = ref<LibraryPaper[]>([])
const current = ref('')
const query = ref('')
const status = ref('')
const tag = ref('')
const reading = ref(false)
const workspace = ref<InstanceType<typeof PaperWorkspace>>()
const fullText = ref<InstanceType<typeof FullTextResearch>>()
const catalogSearch = ref<HTMLInputElement>()
const loading = ref(false)
const generation = ref(0)
const adding = ref(false)
const error = ref('')
const addError = ref('')
const dialog = ref<HTMLDialogElement>()
const picker = ref<HTMLInputElement>()
const identifier = ref('')
const title = ref('')
const paper = computed(() => papers.value.find(item => item.id === current.value))
const canExport = computed(() => !!papers.value.length && !adding.value && !loading.value &&
  !starting.value && !workspace.value?.editing)
const tags = computed(() => [...new Set(papers.value.flatMap(item => item.tags))].sort())
const matches = computed(() => {
  const terms = query.value.trim().toLowerCase().split(/\s+/).filter(Boolean)
  return papers.value.filter(item => {
    if (status.value && status.value !== item.status) return false
    if (tag.value && !item.tags.includes(tag.value)) return false
    if (!terms.length) return true
    const text = [item.title, ...(item.authors ?? []), item.doi, item.arxiv_id, item.canonical_url, ...item.tags, item.notes].join(' ').toLowerCase()
    return terms.every(term => text.includes(term))
  })
})
watch([query, status, tag], () => {
  if (workspace.value?.editing || adding.value || reading.value) return
  if (!matches.value.some(item => item.id === current.value)) current.value = matches.value[0]?.id ?? ''
})

async function load() {
  if (loading.value || researching.value || !await savePending()) return
  loading.value = true
  const preferred = current.value || props.initialId
  error.value = ''
  try {
    papers.value = await api<LibraryPaper[]>('/api/library', { cache: 'no-store' })
    if (!tags.value.includes(tag.value)) tag.value = ''
    current.value = matches.value.find(item => item.id === preferred)?.id ?? matches.value[0]?.id ?? ''
    generation.value++
  } catch (reason) {
    error.value = (reason as Error).message
  } finally { loading.value = false }
}
onMounted(load)

async function savePending() {
  if (adding.value || starting.value || loading.value) return false
  const editor = workspace.value
  const id = current.value
  if (!editor) return true
  // Filtering can replace the editor while the previous PDF's page write is pending.
  // A completed save only permits navigation away from that same editor.
  return await editor.savePending() && current.value === id && workspace.value === editor
}
defineExpose({
  savePending,
  focusSearch: (target: EventTarget | null) => researching.value
    ? fullText.value?.focusSearch(target)
    : !reading.value && focusFind(target, catalogSearch.value),
  recoveryText: () => [
    ...(workspace.value?.recoveryText() ?? []),
    ...(identifier.value.trim() ? [{ label: '论文标识', text: identifier.value }] : []),
    ...(title.value.trim() ? [{ label: '待添加的论文标题', text: title.value }] : []),
  ],
  editing: computed(() => !!workspace.value?.editing || adding.value || starting.value ||
    !!identifier.value.trim() || !!title.value.trim()),
})

async function choose(id: string) {
  if (researching.value) {
    changedSelection.value = false
    if (selected.value.includes(id)) selected.value = selected.value.filter(key => key !== id)
    else if (selected.value.length < 3) selected.value.push(id)
    return
  }
  if (id !== current.value && await savePending()) current.value = id
}
async function toggleResearch() {
  if (!await savePending()) return
  const restored = drafts.restoreSelection(papers.value)
  changedSelection.value = restored.changed
  // Do not auto-select a different paper for an existing question.
  selected.value = drafts.state.fullText ? restored.ids : paper.value?.has_pdf ? [current.value] : []
  researching.value = !researching.value
}
function replace(value: LibraryPaper) {
  const index = papers.value.findIndex(item => item.id === value.id)
  if (index === -1) papers.value.unshift(value)
  else papers.value[index] = value
  if (!tags.value.includes(tag.value)) tag.value = ''
}
function remove(id: string) {
  papers.value = papers.value.filter(item => item.id !== id)
  if (!tags.value.includes(tag.value)) tag.value = ''
  current.value = matches.value[0]?.id ?? ''
  reading.value = false
}
function resetFilters() {
  query.value = status.value = tag.value = ''
}
function afterRestore() {
  resetFilters()
  void load()
}
async function startAdding() {
  if (!await savePending()) return
  identifier.value = title.value = addError.value = ''
  dialog.value?.showModal()
}
async function add(file?: File) {
  if (adding.value || (!file && !identifier.value.trim())) return
  if (file && !await savePending()) return
  adding.value = true
  error.value = addError.value = ''
  try {
    const result = file
      ? await uploadPdf(file)
      : await post<LibraryPaper>('/api/library', {
        identifier: identifier.value.trim(), title: title.value.trim() || undefined,
      })
    // A duplicate import can return newer notes from another window. Refresh
    // the entire editor, so a stale draft never inherits the new revision.
    if (current.value === result.id) generation.value++
    replace(result)
    resetFilters()
    current.value = result.id
    dialog.value?.close()
  } catch (reason) {
    if (file) error.value = (reason as Error).message
    else addError.value = (reason as Error).message
  } finally { adding.value = false }
}
function importFile() {
  const file = picker.value?.files?.[0]
  if (file) void add(file)
  if (picker.value) picker.value.value = ''
}
</script>

<template>
  <section aria-label="本地论文库" class="library" :class="{ reading }">
    <aside v-if="!reading" class="card catalog" aria-label="论文列表">
      <div class="filters">
        <div class="controls-head">
          <h2><Library :size="18" />全部论文</h2>
          <div class="tag-row">
            <span class="muted">{{ matches.length }} / {{ papers.length }} 篇</span>
            <button v-if="!researching" class="icon-button" title="刷新论文库" aria-label="刷新论文库"
              :disabled="adding || loading" @click="load"><RefreshCw :size="15" /></button>
          </div>
        </div>
        <PdfExplanations :papers="papers" @empty="catalogSearch?.focus()" />
        <div v-if="!researching" class="pair">
          <button class="button compact primary" :disabled="loading || adding" @click="startAdding">
            <Plus :size="15" />添加论文
          </button>
          <button class="button compact secondary" :disabled="loading || adding" @click="picker?.click()">
            <Upload :size="15" />导入 PDF
          </button>
          <input ref="picker" type="file" accept="application/pdf,.pdf" aria-label="导入 PDF" hidden @change="importFile">
        </div>
        <button v-if="papers.length || drafts.state.fullText || researching" class="button compact secondary" :disabled="loading || adding || starting"
          :aria-pressed="researching" @click="toggleResearch">
          <FileSearch :size="15" />{{ researching ? '返回论文详情' : '全文研究' }}
          <span v-if="!researching && drafts.state.fullText" class="tag" aria-hidden="true">草稿</span>
        </button>
        <p v-if="researching" class="muted">选择 1–3 篇带 PDF 的论文 · 已选 {{ selected.length }} 篇</p>
        <input ref="catalogSearch" v-model="query" type="search" aria-label="搜索论文" placeholder="标题、作者、标识、标签或笔记"
          :aria-keyshortcuts="researching ? undefined : 'Meta+f Control+f'" :title="researching ? undefined : '搜索论文（⌘F / Ctrl+F）'">
        <div class="pair">
          <select v-model="status" aria-label="按阅读状态筛选">
            <option value="">全部状态</option>
            <option v-for="(name, value) in statuses" :key="value" :value="value">{{ name }}</option>
          </select>
          <select v-model="tag" aria-label="按标签筛选">
            <option value="">全部标签</option>
            <option v-for="value in tags" :key="value" :value="value">{{ value }}</option>
          </select>
        </div>
        <div v-if="error" class="notice danger" role="alert">
          {{ error }} <button v-if="!papers.length" class="text-button" @click="load">重新加载</button>
        </div>
        <p v-if="loading || adding" class="muted" role="status">{{ loading ? '正在读取论文库…' : '正在保存论文…' }}</p>
      </div>
      <div v-if="matches.length" class="results">
        <button v-for="item in matches" :key="item.id" class="result"
          :aria-pressed="researching ? selected.includes(item.id) : current === item.id" :aria-label="item.title"
          :disabled="adding || loading || starting || (researching && (!item.has_pdf || (selected.length === 3 && !selected.includes(item.id))))"
          @click="choose(item.id)">
          <strong>
            <component :is="selected.includes(item.id) ? CheckCircle2 : Circle" v-if="researching" :size="16" />
            {{ item.title }}
          </strong>
          <span class="tag-row">
            <span class="muted">{{ statuses[item.status] }}</span>
            <span v-if="item.has_pdf" class="pdf"><FileText :size="12" />PDF</span>
            <span v-else-if="researching" class="muted">未添加 PDF</span>
            <span v-for="label in item.tags.slice(0, 2)" :key="label" class="tag">{{ label }}</span>
          </span>
        </button>
      </div>
      <p v-else-if="papers.length" class="empty-state">
        没有匹配的论文
        <button class="text-button" @click="resetFilters">清除筛选</button>
      </p>
      <div class="pair exports">
        <LibraryExport :papers="papers" :disabled="!canExport" :settle="savePending" @refresh="load" />
        <LibraryBackup v-if="!researching" :disabled="loading || adding || !!workspace?.editing" @restored="afterRestore" />
        <p v-if="workspace?.editing" class="muted">请在修改保存后导出。</p>
      </div>
    </aside>
    <FullTextResearch v-if="researching" ref="fullText" v-model:starting="starting" :papers="selectedPapers" :changed-selection="changedSelection"
      :model="model" :endpoint="endpoint" :config="config"
      @remove="choose" @settings="emit('settings')" @started="emit('started', $event)" />
    <PaperWorkspace v-else-if="paper" :key="paper.id + ':' + generation" ref="workspace" v-model:reading="reading" :inert="adding || loading"
      :paper="paper" :statuses="statuses" @update="replace" @removed="remove" />
    <div v-else-if="!loading && !papers.length && !error" class="card empty-card">
      <BookOpen :size="30" />
      <h2>添加第一篇论文</h2>
      <p>从报告的参考来源加入论文，也可以输入 arXiv ID、DOI 或导入本地 PDF。</p>
      <p class="muted">论文和阅读笔记保存在本机。单个 PDF 最大 40 MiB。</p>
    </div>
    <dialog ref="dialog" class="confirm-dialog" aria-labelledby="add-title" @cancel="adding && $event.preventDefault()"
      @close="identifier = title = ''">
      <form @submit.prevent="add()">
        <h2 id="add-title">添加论文</h2>
        <label>论文标识
          <input v-model="identifier" autofocus required maxlength="1024" placeholder="arXiv、DOI 或 OpenAlex 编号及链接" :disabled="adding">
        </label>
        <label>论文标题（可选）
          <input v-model="title" maxlength="500" :disabled="adding">
        </label>
        <p v-if="addError" class="notice danger" role="alert">{{ addError }}</p>
        <div class="control-actions">
          <button class="button secondary" type="button" :disabled="adding" @click="dialog?.close()">取消</button>
          <button class="button primary" type="submit" :disabled="adding || !identifier.trim()">确认添加</button>
        </div>
      </form>
    </dialog>
  </section>
</template>

<style scoped>
.library { display: grid; gap: 16px; align-items: start; grid-template-columns: clamp(260px, 30%, 340px) minmax(0, 1fr); }
.library.reading { grid-template-columns: minmax(0, 1fr); }
.catalog { overflow: hidden; }
.filters { display: grid; gap: 10px; padding: 16px; }
.filters h2, .pdf { display: flex; align-items: center; gap: 6px; }
.pair { display: grid; gap: 8px; grid-template-columns: repeat(2, minmax(0, 1fr)); }
.pair button { padding-inline: 5px; }
input:not([type=file]), select { width: 100%; min-width: 0; min-height: 36px; padding: 7px 9px; font-size: 13px; border: 1px solid var(--edge); background: var(--field); border-radius: 8px; }
.exports { padding: 10px 16px; border-top: 1px solid var(--line); }
.exports p { grid-column: 1 / -1; }
.results { max-height: max(280px, calc(100dvh - 365px)); overflow-y: auto; border-top: 1px solid var(--line); }
.result { display: grid; grid-template-columns: minmax(0, 1fr); width: 100%; gap: 7px; text-align: left; padding: 14px 16px; background: transparent; border: 0; border-bottom: 1px solid var(--line); font-size: 13px; }
.result strong { line-height: 1.55; font-weight: 600; overflow-wrap: anywhere; }
.result strong svg { vertical-align: -3px; margin-right: 4px; }
.result .tag { overflow: hidden; }
.result:hover { background: var(--field); }
.result[aria-pressed=true] { background: var(--tint); color: var(--accent); box-shadow: inset 3px 0 var(--accent); }
.result:focus-visible { outline-offset: -3px; }
.pdf { color: var(--success); gap: 3px; font-size: 11px; }
label { display: grid; gap: 6px; margin-top: 16px; }
@media (max-width: 900px) {
  .library { grid-template-columns: minmax(0, 1fr); }
  .results { max-height: 28dvh; }
}
</style>
