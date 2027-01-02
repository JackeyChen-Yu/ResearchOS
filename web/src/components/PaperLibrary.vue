<script setup lang="ts">
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import ResearchMark from './ResearchMark.vue'
import { CheckCircle2, Circle, FileSearch, FileText, Library, Plus, RefreshCw, Search, Upload } from 'lucide-vue-next'
import { api, post, uploadPdf, type Config, type LibraryPaper } from '../api'
import PaperWorkspace from './PaperWorkspace.vue'
import PdfExplanations from './PdfExplanations.vue'
import LibraryBackup from './LibraryBackup.vue'
import LibraryExport from './LibraryExport.vue'
import FullTextResearch from './FullTextResearch.vue'
import { useDrafts } from '../drafts'
import { focusFind } from '../findKeys'
import { retainedSelection, targetIssue, type LibraryTarget } from '../localLookup'
import { alreadyImported, displayName, displayTitle, fileLabels } from '../libraryIdentity'

const props = defineProps<{ target?: LibraryTarget; guideImport?: boolean; model?: string; endpoint?: string; config: Config | null }>()
const emit = defineEmits<{ settings: []; started: [id: string] }>()
const researching = ref(false)
const lookupOnly = ref(false)
const quickLookup = ref<HTMLButtonElement>()
const drafts = useDrafts()
const changedSelection = ref(false)
const starting = ref(false)
const selected = ref<string[]>([])
const selectedPapers = computed(() => papers.value.filter(item => selected.value.includes(item.id)))
const statuses = { unread: '未读', reading: '在读', read: '已读' }
const papers = ref<LibraryPaper[]>([])
const labels = computed(() => fileLabels(papers.value))
const reusedDigest = ref('')
const canLookup = computed(() => import.meta.env.MODE !== 'benchmark' && papers.value.some(item => item.has_pdf))
const current = ref('')
const target = ref(props.target)
const targetError = ref('')
const needsChoice = computed(() => !!target.value && (!current.value || !!targetError.value))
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
const importAction = ref<HTMLButtonElement>()
const identifier = ref('')
const title = ref('')
const paper = computed(() => papers.value.find(item => item.id === current.value))
watch(() => paper.value?.pdf_sha256, value => {
  if (value !== reusedDigest.value) reusedDigest.value = ''
})
const empty = computed(() => !papers.value.length && !targetError.value && !researching.value && !drafts.state.fullText)
const canExport = computed(() => !!papers.value.length && !adding.value && !loading.value &&
  !starting.value && !workspace.value?.editing)
const tags = computed(() => [...new Set(papers.value.flatMap(item => item.tags))].sort())
const matches = computed(() => {
  const terms = query.value.trim().toLowerCase().split(/\s+/).filter(Boolean)
  return papers.value.filter(item => {
    if (status.value && status.value !== item.status) return false
    if (tag.value && !item.tags.includes(tag.value)) return false
    if (!terms.length) return true
    const text = [displayTitle(item.title), ...(item.authors ?? []), item.doi, item.arxiv_id, item.canonical_url,
      labels.value.get(item.id), ...item.tags, item.notes].join(' ').toLowerCase()
    return terms.every(term => text.includes(term))
  })
})
const hiddenSelection = computed(() => selected.value.filter(id => !matches.value.some(item => item.id === id)).length)
function alignCurrent() {
  // Keep explicit report targets pinned, including while the list is filtered
  // or refreshed. Only a deliberate selection may substitute another paper.
  targetError.value = target.value ? targetIssue(target.value, papers.value) : ''
  const preferred = target.value?.id ?? current.value
  const match = matches.value.find(item => item.id === preferred)
  current.value = targetError.value ? '' : match?.id ?? (target.value ? '' : matches.value[0]?.id ?? '')
}
watch([query, status, tag], () => {
  if (workspace.value?.editing || adding.value || reading.value) return
  alignCurrent()
})
watch(() => workspace.value?.editing, editing => {
  // A rejected note save may reveal a replacement PDF. Never unmount the
  // conflict editor until the user has saved or discarded the original draft.
  if (!editing && targetError.value && current.value) alignCurrent()
})

async function load() {
  if (loading.value || (researching.value && !lookupOnly.value) || !await savePending()) return
  reusedDigest.value = ''
  loading.value = true
  const prior = selectedPapers.value
  error.value = ''
  try {
    papers.value = await api<LibraryPaper[]>('/api/library', { cache: 'no-store' })
    if (lookupOnly.value) {
      selected.value = retainedSelection(prior, papers.value)
      changedSelection.value = selected.value.length !== prior.length
    }
    if (!tags.value.includes(tag.value)) tag.value = ''
    alignCurrent()
    generation.value++
  } catch (reason) {
    error.value = (reason as Error).message
  } finally { loading.value = false }
}
onMounted(async () => {
  await load()
  await nextTick()
  if (document.activeElement !== document.body) return
  if (props.guideImport) importAction.value?.focus()
  else if (target.value && window.matchMedia('(max-width: 900px)').matches) workspace.value?.focusReader()
})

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
  if (id !== current.value && await savePending()) {
    target.value = undefined
    targetError.value = ''
    current.value = id
  }
  if (id === current.value && window.matchMedia('(max-width: 900px)').matches) {
    await nextTick()
    if (current.value === id) workspace.value?.focusReader()
  }
}
async function toggleResearch(local = false) {
  const trigger = document.activeElement
  if (!await savePending()) return
  reusedDigest.value = ''
  if (researching.value) {
    const returning = lookupOnly.value
    researching.value = lookupOnly.value = changedSelection.value = false
    selected.value = []
    if (returning) {
      await nextTick()
      if (needsChoice.value) catalogSearch.value?.focus()
      else quickLookup.value?.focus()
    }
    return
  }
  if (needsChoice.value) return
  researching.value = true
  lookupOnly.value = local
  if (local) {
    selected.value = paper.value?.has_pdf ? [current.value] : []
    await nextTick()
    fullText.value?.focusSearch(null)
    return
  }
  const restored = drafts.restoreSelection(papers.value)
  changedSelection.value = restored.changed
  // Do not auto-select a different paper for an existing question.
  selected.value = drafts.state.fullText ? restored.ids : paper.value?.has_pdf ? [current.value] : []
  // On narrow screens the question is below the entire catalog. Only a
  // deliberate entry may move focus, never a later draft or selection update.
  if (window.matchMedia('(max-width: 900px)').matches) {
    await nextTick()
    if (document.activeElement === trigger) fullText.value?.revealQuestion()
  }
}
function replace(value: LibraryPaper) {
  const index = papers.value.findIndex(item => item.id === value.id)
  if (index === -1) papers.value.unshift(value)
  else papers.value[index] = value
  if (target.value?.id === value.id) {
    targetError.value = targetIssue(target.value, [value])
    if (targetError.value && !workspace.value?.editing) current.value = ''
  }
  if (!tags.value.includes(tag.value)) tag.value = ''
}
function remove(id: string) {
  papers.value = papers.value.filter(item => item.id !== id)
  if (!tags.value.includes(tag.value)) tag.value = ''
  alignCurrent()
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
  reusedDigest.value = ''
  error.value = addError.value = ''
  try {
    const result = file
      ? await uploadPdf(file)
      : await post<LibraryPaper>('/api/library', {
        identifier: identifier.value.trim(), title: title.value.trim() || undefined,
      })
    // A duplicate import can return newer notes from another window. Refresh
    // the entire editor, so a stale draft never inherits the new revision.
    if (file && alreadyImported(papers.value, result)) reusedDigest.value = result.pdf_sha256 ?? ''
    if (current.value === result.id) generation.value++
    target.value = undefined
    targetError.value = ''
    replace(result)
    resetFilters()
    current.value = result.id
    dialog.value?.close()
    if (file) {
      adding.value = false
      await nextTick()
      // A slow upload must not steal focus if the user started filtering.
      if (current.value === result.id && (document.activeElement === document.body ||
        document.activeElement === importAction.value)) workspace.value?.focusReader()
    }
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
  <section aria-label="本地论文库" class="library" :class="{ reading, empty }">
    <aside v-if="!reading" class="card catalog" aria-label="论文列表">
      <div class="filters">
        <div class="controls-head">
          <h2 v-if="!empty"><Library :size="18" />全部论文</h2>
          <div class="tag-row">
            <span v-if="!empty" class="muted"><template v-if="matches.length !== papers.length">{{ matches.length }} / </template>{{ papers.length }} 篇</span>
            <button v-if="!researching || lookupOnly" class="icon-button" title="刷新论文库" aria-label="刷新论文库"
              :disabled="adding || loading" @click="load"><RefreshCw :size="15" /></button>
          </div>
        </div>
        <PdfExplanations :papers="papers" @empty="catalogSearch?.focus()" />
        <div v-if="empty && !loading && !error" class="library-welcome">
          <ResearchMark />
          <h2>添加第一篇论文</h2>
          <p class="muted">本机 PDF（最大 40 MiB）或论文标识</p>
        </div>
        <div v-if="!researching" class="pair add-actions">
          <button class="button compact secondary" title="使用 arXiv ID、DOI 或 OpenAlex 编号" :disabled="loading || adding" @click="startAdding">
            <Plus :size="15" />添加论文
          </button>
          <button ref="importAction" class="button compact primary"
            :disabled="loading || adding" @click="picker?.click()">
            <Upload :size="15" />导入 PDF
          </button>
          <input ref="picker" type="file" accept="application/pdf,.pdf" aria-label="导入 PDF" hidden @change="importFile">
        </div>
        <div v-if="papers.length || drafts.state.fullText || researching" :class="{ pair: !researching && canLookup }">
          <button v-if="!researching && canLookup" ref="quickLookup" class="button compact secondary"
            :disabled="loading || adding || needsChoice" @click="toggleResearch(true)"><Search :size="15" />本机查找</button>
          <button class="button compact secondary research-button" :disabled="loading || adding || starting || (!researching && needsChoice)"
            :aria-pressed="researching" @click="toggleResearch()">
            <FileSearch :size="15" />{{ researching ? '返回论文详情' : '全文研究' }}
            <span v-if="!researching && drafts.state.fullText" class="tag" aria-hidden="true">草稿</span>
          </button>
        </div>
        <p v-if="researching" class="muted" aria-live="polite">
          选择 1–3 篇带 PDF 的论文 · 已选 {{ selected.length }} 篇
          <template v-if="hiddenSelection">（含筛选隐藏的 {{ hiddenSelection }} 篇）</template>
        </p>
        <div class="catalog-search">
          <Search :size="15" aria-hidden="true" />
          <input ref="catalogSearch" v-model="query" type="search" aria-label="搜索论文" placeholder="搜索标题、作者、标签或笔记"
            :aria-keyshortcuts="researching ? undefined : 'Meta+f Control+f'" :title="researching ? undefined : '搜索论文（⌘F / Ctrl+F）'">
        </div>
        <div v-if="!empty" class="pair">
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
          :aria-pressed="researching ? selected.includes(item.id) : current === item.id" :aria-label="displayName(item, labels)"
          :disabled="adding || loading || starting || (researching && (!item.has_pdf || (selected.length === 3 && !selected.includes(item.id))))"
          @click="choose(item.id)">
          <strong>
            <component :is="selected.includes(item.id) ? CheckCircle2 : Circle" v-if="researching" :size="16" />
            {{ displayTitle(item.title) }}
          </strong>
          <span class="tag-row">
            <span class="muted">{{ statuses[item.status] }}</span>
            <span v-if="item.has_pdf" class="pdf">
              <FileText :size="12" />PDF<template v-if="labels.has(item.id)"> · {{ (item.pdf_bytes / 1048576).toFixed(2) }} MiB</template>
            </span>
            <span v-else-if="researching" class="muted">未添加 PDF</span>
            <span v-if="labels.has(item.id)" class="file-label muted">{{ labels.get(item.id) }}</span>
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
      :file-labels="labels"
      :lookup-only="lookupOnly" :refreshing="loading"
      :model="model" :endpoint="endpoint" :config="config"
      @remove="choose" @settings="emit('settings')" @started="emit('started', $event)" />
    <PaperWorkspace v-else-if="paper" :key="paper.id + ':' + generation" ref="workspace" v-model:reading="reading" :inert="adding || loading"
      :target-error="targetError" :file-label="labels.get(paper.id)" :reused="!!reusedDigest && reusedDigest === paper.pdf_sha256"
      :paper="paper" :statuses="statuses" @settings="emit('settings')" @update="replace" @removed="remove" />
    <div v-if="targetError && !paper" class="card empty-card lost-target" role="alert">
      <FileSearch :size="28" />
      <h2>{{ targetError }}</h2>
      <p>未自动选择其他论文。请返回报告核对，或在论文库手动选择。</p>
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
.library { display: grid; gap: 16px; align-items: start; grid-template-columns: clamp(274px, 32%, 360px) minmax(0, 1fr); }
.library.reading { grid-template-columns: minmax(0, 1fr); }
.catalog { overflow: hidden; }
.library.empty { display: block; }
.empty .catalog { max-width: 680px; margin: clamp(12px, 6vh, 64px) auto 0; }
.empty .filters { grid-template-columns: minmax(0, 1fr) auto; padding: 18px 22px 36px; align-items: center; }
.empty .filters > * { grid-column: 1 / -1; }
.empty .filters .controls-head { grid-area: 1 / 2; }
.empty .filters .catalog-search { grid-area: 1 / 1; }
.empty .add-actions { width: min(100%, 280px); margin: 12px auto 0; }
.empty .add-actions .button { min-height: 40px; }
.empty .exports { display: flex; flex-wrap: wrap; justify-content: center; gap: 10px 24px; }
.library-welcome { display: grid; justify-items: center; gap: 10px; text-align: center; margin-top: 26px; }
.library-welcome h2 { font-size: 21px; }
.library-welcome p { font-size: 13px; }
.library-welcome svg { width: 138px; margin-bottom: 6px; }
.filters h2 svg { color: var(--accent); }
.catalog-search { position: relative; display: flex; align-items: center; }
.catalog-search svg { position: absolute; left: 10px; color: var(--muted); pointer-events: none; }
.catalog-search input[type=search] { padding-left: 31px; }
.exports :deep(> .text-button) { font-weight: 500; color: var(--muted); }
.exports :deep(> .text-button:hover:not(:disabled)) { color: var(--accent); }
.lost-target { align-self: start; padding: 24px; }
.lost-target h2 { line-height: 1.5; }
.research + .lost-target { grid-column: 1 / -1; }
.filters { display: grid; gap: 10px; padding: 16px; }
.filters h2, .pdf { display: flex; align-items: center; gap: 6px; }
.pair { display: grid; gap: 8px; grid-template-columns: repeat(2, minmax(0, 1fr)); }
.pair button { padding-inline: 5px; }
.research-button { width: 100%; }
input:not([type=file]), select { width: 100%; min-width: 0; min-height: 36px; padding: 7px 9px; font-size: 13px; border: 1px solid var(--edge); background: var(--field); border-radius: 8px; }
.exports { padding: 10px 16px; border-top: 1px solid var(--line); }
.exports p { grid-column: 1 / -1; }
.results { max-height: max(280px, calc(100dvh - 365px)); overflow-y: auto; border-top: 1px solid var(--line); }
.result { display: grid; grid-template-columns: minmax(0, 1fr); width: 100%; gap: 7px; text-align: left; padding: 15px 16px; background: transparent; border: 0; border-bottom: 1px solid var(--line); font-size: 14px; }
.result strong { line-height: 1.55; font-weight: 600; overflow-wrap: anywhere; }
.result strong svg { vertical-align: -3px; margin-right: 4px; }
.result .tag { overflow: hidden; }
.result .file-label { overflow-wrap: anywhere; max-width: 100%; }
.result:hover { background: var(--field); }
.result[aria-pressed=true] { background: var(--tint); color: var(--accent); box-shadow: inset 3px 0 var(--accent); }
.result:focus-visible { outline-offset: -3px; }
.pdf { color: var(--success); gap: 3px; font-size: 11px; }
label { display: grid; gap: 6px; margin-top: 16px; }
@media (max-width: 900px) {
  .library { grid-template-columns: minmax(0, 1fr); }
  .lost-target { grid-row: 1; min-height: 0; padding: 16px; }
  .results { max-height: 28dvh; }
}
@media (max-width: 480px) {
  .filters, .empty .filters { padding: 10px 12px 12px; gap: 8px; }
  .empty .catalog { margin-top: 0; }
  .empty .exports { gap: 8px 16px; }
  .empty .add-actions .button { min-height: 44px; }
  .library-welcome { margin-top: 12px; }
  .filters .button, .filters .icon-button { min-height: 44px; }
  .filters .icon-button { width: 44px; }
  .result { padding: 12px; }
  .result .pdf, .result .muted { flex-shrink: 0; font-size: 12px; }
  .result .tag { white-space: normal; overflow-wrap: anywhere; }
}
</style>
