<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, reactive, ref } from 'vue'
import { ArrowLeft, BookOpen, Download, ExternalLink, FileDown, Paperclip, Trash2 } from 'lucide-vue-next'
import { api, ApiError, connectionLoaded, pdfHeaders, revisionHeaders, uploadPdf, type LibraryPaper } from '../api'
import { changes, paperFields as fields, paperLabels, reconcile, validateDraft, type Field } from '../paperEdits'
import { safeSourceUrl } from '../display'
import { displayTitle, labeledTitle } from '../libraryIdentity'
import { forgetExplanations, hasExplanation } from '../pdfExplanation'
import PdfStructure from './PdfStructure.vue'

const PdfReader = defineAsyncComponent(() => import('./PdfReader.vue'))
const props = defineProps<{
  paper: LibraryPaper; statuses: Record<LibraryPaper['status'], string>; targetError?: string
  fileLabel?: string; reused?: boolean
}>()
const reading = defineModel<boolean>('reading', { required: true })
const emit = defineEmits<{ update: [paper: LibraryPaper]; removed: [id: string] }>()
// The parent keys this workspace by paper ID. Progress writes never replace the editor draft.
const path = `/api/library/${props.paper.id}`
const source = computed(() => safeSourceUrl(props.paper.canonical_url ?? ''))
const picker = ref<HTMLInputElement>()
const confirmation = ref<HTMLDialogElement>()
const removeFile = ref(false)
const busy = ref<'download' | 'upload' | 'save' | 'remove' | null>(null)
const error = ref('')
const message = ref('')
const titleInput = ref<HTMLInputElement>()
const saveError = ref<HTMLElement>()
const notes = ref<HTMLTextAreaElement>()
const openReader = ref<HTMLButtonElement>()
const backToList = ref<HTMLButtonElement>()
const requestedPage = ref<number>()

function focusReader() {
  const button = openReader.value
  if (!button || !button.isConnected) return
  button.focus({ preventScroll: true })
  button.scrollIntoView({ block: 'nearest' })
}

async function setReading(value: boolean, event: MouseEvent) {
  requestedPage.value = undefined
  reading.value = value
  const narrow = window.matchMedia('(max-width: 900px)').matches
  if (event.detail !== 0 && !narrow) return
  await nextTick()
  if (!value) return focusReader()
  backToList.value?.focus()
  if (narrow) backToList.value?.scrollIntoView({ block: 'start' })
}

async function openPage(page: number) {
  requestedPage.value = page
  reading.value = true
  await nextTick()
  backToList.value?.focus()
}

const conflicts = ref<Field[]>([])
const fileChanged = ref(false)
const missing = ref(false)
const conflictPanel = ref<HTMLElement>()
const draft = reactive(fields(props.paper))
const dirty = computed(() => {
  const saved = fields(props.paper)
  return draft.title !== saved.title || draft.authors !== saved.authors || draft.tags !== saved.tags ||
    draft.status !== saved.status || draft.notes !== saved.notes
})
function reset() {
  conflicts.value = []
  fileChanged.value = false
  Object.assign(draft, fields(props.paper))
  error.value = message.value = ''
}

function patch(updates: Partial<LibraryPaper>, base: LibraryPaper) {
  const guard = updates.page !== undefined ? pdfHeaders(base.pdf_sha256) : revisionHeaders(base.revision)
  return api<LibraryPaper>(path, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json', ...guard }, body: JSON.stringify(updates),
  })
}

// Coalesce rapid scrolling and serialize writes so an older position cannot finish last.
let pageWrites = Promise.resolve()
const pendingPage = ref<number>()
// A reader can remount while the latest position still waits for the disk.
const resumePage = computed(() => pendingPage.value ?? props.paper.page)
function savePage(page: number) {
  if (page === resumePage.value || busy.value === 'remove' || missing.value) return
  const base = props.paper
  pendingPage.value = page
  pageWrites = pageWrites.then(async () => {
    if (page !== pendingPage.value || base.pdf_sha256 !== props.paper.pdf_sha256) return
    try {
      const result = await patch({ page }, base)
      if (base.pdf_sha256 !== props.paper.pdf_sha256) return
      // Do not adopt a newer metadata revision without showing its edits.
      emit('update', { ...props.paper, page: result.page, updated_at: result.updated_at })
    } catch (reason) {
      error.value = '阅读进度未保存。' + (reason as Error).message
    } finally {
      if (pendingPage.value === page) pendingPage.value = undefined
    }
  })
}
function appendNote(text: string): boolean {
  const value = [draft.notes.trimEnd(), text.trim()].filter(Boolean).join('\n\n')
  if (value.length > 20000) {
    error.value = '摘录后将超过 20000 字，未添加。请缩短笔记或选择更短的原文。'
    return false
  }
  draft.notes = value
  error.value = ''
  message.value = '已添加到笔记草稿'
  void nextTick(() => {
    if (notes.value) notes.value.scrollTop = notes.value.scrollHeight
  })
  return true
}
function showError(reason: unknown) {
  if (reason instanceof ApiError && reason.status === 404) {
    missing.value = true
    reading.value = false
    error.value = '这篇论文已在其他窗口删除。修改仍保留在下方，请复制需要的笔记后再离开。'
  } else error.value = (reason as Error).message
}
async function reconcileCurrent() {
  const current = await api<LibraryPaper>(path, { cache: 'no-store' })
  const result = reconcile(props.paper, draft, current)
  if (result.fileChanged) {
    reading.value = false
    pendingPage.value = undefined
  }
  fileChanged.value = result.fileChanged
  conflicts.value = result.conflicts
  Object.assign(draft, result.merged)
  emit('update', current)
  await nextTick()
  if (conflicts.value.length) conflictPanel.value?.focus()
}
function resolve(field: Field, useSaved: boolean) {
  if (useSaved) Object.assign(draft, { [field]: fields(props.paper)[field] })
  conflicts.value = conflicts.value.filter(key => key !== field)
  if (!conflicts.value.length) {
    message.value = dirty.value ? '已合并，请保存修改' : '已采用已保存的版本'
    fileChanged.value = false
  }
}
// The user may have clicked a navigation control far above the editor.
// Wait for the alert (and any disabled fieldset) to update before focusing.
async function blockedSave(): Promise<false> {
  await nextTick()
  const target = !draft.title.trim() && !missing.value ? titleInput.value : saveError.value
  target?.focus({ preventScroll: true })
  target?.scrollIntoView({ block: 'center' })
  return false
}
async function savePending(): Promise<boolean> {
  if (busy.value) return false
  if (conflicts.value.length) {
    conflictPanel.value?.focus()
    return false
  }
  if (!dirty.value) {
    await pageWrites
    return !dirty.value
  }
  if (missing.value) return blockedSave()
  error.value = draft.title.trim() ? validateDraft(draft) : '请填写论文标题，修改仍保留在这里。'
  if (error.value) return blockedSave()
  busy.value = 'save'
  message.value = ''
  try {
    await pageWrites
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        const saved = await patch(changes(fields(props.paper), draft), props.paper)
        Object.assign(draft, fields(saved))
        emit('update', saved)
        message.value = attempt === 0 ? '已保存' : '已合并其他窗口的修改并保存'
        return true
      } catch (reason) {
        if (!(reason instanceof ApiError) || reason.status !== 409 || attempt > 0) throw reason
        await reconcileCurrent()
        if (conflicts.value.length) return false
        if (!dirty.value) {
          message.value = '已与最新版本同步'
          return true
        }
      }
    }
  } catch (reason) { showError(reason) }
  finally { busy.value = null }
  return blockedSave()
}
function recoveryText() {
  if (!dirty.value && !conflicts.value.length) return []
  const base = fields(props.paper)
  const order: Field[] = ['notes', 'title', 'authors', 'tags', 'status']
  return order.filter(key => draft[key] !== base[key]).map(key => ({
    label: paperLabels[key] + ' · ' + base.title,
    text: key === 'status' ? props.statuses[draft.status] : draft[key],
  }))
}
defineExpose({ savePending, recoveryText, focusReader, editing: computed(() => dirty.value || !!busy.value || !!conflicts.value.length) })

async function obtain(file?: File) {
  if (busy.value || conflicts.value.length || missing.value || (!file && !connectionLoaded.value)) return
  busy.value = file ? 'upload' : 'download'
  error.value = message.value = ''
  try {
    const updated = file
      ? await uploadPdf(file, props.paper.id, props.paper.revision)
      : await api<LibraryPaper>(`${path}/download`, {
        method: 'POST', headers: { 'Content-Type': 'application/json', ...revisionHeaders(props.paper.revision) },
        body: JSON.stringify({ allow_external: true }),
      })
    if (!dirty.value) Object.assign(draft, fields(updated))
    emit('update', updated)
    pendingPage.value = undefined
    message.value = 'PDF 已保存到本机'
    await nextTick()
    if (document.activeElement === document.body) focusReader()
  } catch (reason) {
    showError(reason)
  } finally { busy.value = null }
}
function attach() {
  const file = picker.value?.files?.[0]
  if (file) void obtain(file)
  if (picker.value) picker.value.value = ''
}
function askToRemove(fileOnly: boolean) {
  if (conflicts.value.length || missing.value) return
  removeFile.value = fileOnly
  confirmation.value?.showModal()
}
async function remove() {
  if (busy.value) return
  busy.value = 'remove'
  error.value = message.value = ''
  try {
    await pageWrites
    if (removeFile.value) {
      const result = await api<LibraryPaper>(`${path}/pdf`, {
        method: 'DELETE', headers: revisionHeaders(props.paper.revision),
      })
      reading.value = false
      emit('update', result)
      message.value = '已移除 PDF'
    } else {
      await api<void>(path, { method: 'DELETE', headers: revisionHeaders(props.paper.revision) })
      emit('removed', props.paper.id)
    }
    forgetExplanations(props.paper.id)
  } catch (reason) {
    if (reason instanceof ApiError && reason.status === 409) {
      try {
        await reconcileCurrent()
        error.value = '论文已在其他窗口更新，未删除。请核对后再决定。'
      } catch (refreshError) { showError(refreshError) }
    } else showError(reason)
  } finally {
    confirmation.value?.close()
    busy.value = null
  }
}
</script>

<template>
  <section class="workspace-paper" :class="{ reading }" aria-label="论文详情">
    <div v-if="reading && paper.has_pdf" class="reader-pane">
      <div class="reader-header">
        <button ref="backToList" class="button compact secondary" @click="setReading(false, $event)"><ArrowLeft :size="15" />返回列表</button>
        <strong>{{ displayTitle(paper.title) }}</strong>
        <span v-if="fileLabel" class="muted">{{ fileLabel }}</span>
      </div>
      <PdfReader :key="paper.pdf_sha256 ?? paper.id" :paper-id="paper.id" :library-digest="paper.pdf_sha256"
        :initial-page="requestedPage ?? resumePage" :paper-title="paper.title" :inert="!!busy"
        :append-note="appendNote" @page="savePage" @edit-notes="notes?.focus()" />
    </div>
    <div class="card editor">
      <template v-if="!reading">
        <div class="identity">
          <div class="tag-row">
            <span class="tag">{{ statuses[paper.status] }}</span>
            <span v-if="fileLabel" class="muted">{{ fileLabel }}</span>
            <span v-if="paper.published_at" class="muted">{{ paper.published_at.slice(0, 10) }}</span>
            <a v-if="source" class="text-button" :href="source" target="_blank" rel="noopener noreferrer">
              论文主页 <ExternalLink :size="13" />
            </a>
          </div>
          <h2>{{ displayTitle(paper.title) }}</h2>
          <details v-if="paper.authors && paper.authors.length > 6">
            <summary>{{ paper.authors.slice(0, 3).join('、') }} 等 {{ paper.authors.length }} 位作者</summary>
            <p>{{ paper.authors.join('、') }}</p>
          </details>
          <p v-else-if="paper.authors?.length" class="muted">作者 · {{ paper.authors.join('、') }}</p>
          <span v-if="paper.arxiv_id" class="muted">arXiv · {{ paper.arxiv_id }}</span>
          <span v-if="paper.doi" class="muted">DOI · {{ paper.doi }}</span>
          <details v-if="paper.abstract">
            <summary>摘要摘录</summary>
            <p>{{ paper.abstract }}</p>
          </details>
        </div>
        <p v-if="targetError" class="notice" role="alert">{{ targetError }}请先核对未保存的修改。</p>
        <div v-else-if="paper.has_pdf" class="files">
          <div class="control-actions">
            <button ref="openReader" class="button compact primary" @click="setReading(true, $event)"><BookOpen :size="15" />阅读 PDF</button>
            <a class="button compact secondary" :href="`${path}/pdf?download=true` + (paper.pdf_sha256 ? '&sha256=' + paper.pdf_sha256 : '')"><FileDown :size="15" />导出 PDF</a>
            <button class="text-button cancel" :disabled="!!busy" @click="askToRemove(true)">移除 PDF</button>
          </div>
          <span v-if="reused" class="muted" role="status">已打开库中相同的 PDF，未重复导入。</span>
          <span class="muted">本地 PDF · {{ (paper.pdf_bytes / 1048576).toFixed(2) }} MiB · 第 {{ resumePage }} 页<template v-if="pendingPage"> · 正在保存进度…</template></span>
          <PdfStructure v-if="paper.pdf_sha256" :key="paper.pdf_sha256" :path="path" :digest="paper.pdf_sha256" @open-page="openPage" />
        </div>
        <div v-else class="files">
          <div class="control-actions">
            <button v-if="paper.arxiv_id || paper.doi || source" class="button compact primary"
              :disabled="!!busy || !connectionLoaded" @click="obtain()">
              <Download :size="15" />联网下载 PDF
            </button>
            <button class="button compact secondary" :disabled="!!busy" @click="picker?.click()">
              <Paperclip :size="15" />关联 PDF
            </button>
            <input ref="picker" aria-label="关联 PDF" type="file" accept="application/pdf,.pdf" hidden @change="attach">
          </div>
          <p class="muted">联网下载会向论文服务发送标识以获取开放全文。也可关联本地 PDF，最大 40 MiB。</p>
        </div>
      </template>
      <form @submit.prevent="savePending" @input="message = ''">
        <h2 v-if="reading">精读笔记</h2>
        <p v-if="error" id="paper-edit-error" ref="saveError" class="notice danger" role="alert" tabindex="-1">{{ error }}</p>
        <section v-if="conflicts.length" ref="conflictPanel" class="conflict" role="region"
          tabindex="-1" aria-label="核对修改">
          <h2>核对修改</h2>
          <p>{{ fileChanged ? '原 PDF 已更换或移除，请确认笔记是否仍适用。' : '另一窗口也修改了以下内容。未冲突的字段已合并。' }}</p>
          <div v-for="key in conflicts" :key="key" class="difference">
            <strong>{{ paperLabels[key] }}</strong>
            <small>当前草稿</small>
            <p>{{ key === 'status' ? statuses[draft.status] : draft[key] || '（空白）' }}</p>
            <small>已保存的版本</small>
            <p>{{ key === 'status' ? statuses[paper.status] : fields(paper)[key] || '（空白）' }}</p>
            <div class="control-actions">
              <button type="button" class="button compact secondary" @click="resolve(key, false)">保留我的修改</button>
              <button type="button" class="button compact secondary" @click="resolve(key, true)">采用已存版本</button>
            </div>
          </div>
        </section>
        <fieldset :disabled="!!busy">
          <label>论文标题<input ref="titleInput" v-model="draft.title" required maxlength="500"
            :aria-invalid="error && !draft.title.trim() ? true : undefined"
            :aria-describedby="error && !draft.title.trim() ? 'paper-edit-error' : undefined"></label>
          <details v-if="!reading" class="byline">
            <summary>{{ draft.authors ? '编辑作者' : '添加作者' }}</summary>
            <label>作者（每行一位）<textarea v-model="draft.authors" rows="3"></textarea></label>
          </details>
          <div class="metadata">
            <label>阅读状态
              <select v-model="draft.status" aria-label="阅读状态">
                <option v-for="(name, value) in statuses" :key="value" :value="value">{{ name }}</option>
              </select>
            </label>
            <label>标签<input v-model="draft.tags" placeholder="用逗号分隔"></label>
          </div>
          <label>阅读笔记
            <textarea ref="notes" v-model="draft.notes" :rows="reading ? 10 : 5" maxlength="20000"
              placeholder="记录研究问题、关键证据与疑问…"></textarea>
          </label>
        </fieldset>
        <div class="controls-head">
          <span class="muted" role="status">
            <template v-if="busy === 'download'">正在下载开放全文…</template>
            <template v-else-if="busy">正在保存…</template>
            <template v-else>{{ message || (dirty ? '切换论文时自动保存' : `${draft.notes.length} / 20000`) }}</template>
          </span>
          <div class="control-actions">
            <button v-if="dirty" type="button" class="text-button" :disabled="!!busy" @click="reset">撤销修改</button>
            <button class="button compact primary" type="submit" :disabled="!!busy || !dirty || !!conflicts.length || missing">保存修改</button>
          </div>
        </div>
      </form>
      <button v-if="!reading" type="button" class="text-button cancel" :disabled="!!busy" @click="askToRemove(false)">
        <Trash2 :size="14" />删除论文
      </button>
    </div>
    <dialog ref="confirmation" class="confirm-dialog" aria-labelledby="remove-heading" @cancel="busy && $event.preventDefault()">
      <h2 id="remove-heading">{{ removeFile ? '移除 PDF？' : '删除这篇论文？' }}</h2>
      <p class="delete-question">{{ labeledTitle(paper.title, fileLabel) }}</p>
      <p v-if="removeFile">移除论文库中的 PDF 副本，保留论文信息、标签和笔记。</p>
      <p v-else>将永久删除论文库中的记录、PDF 副本和全部笔记。研究报告和原始文件会保留。</p>
      <p v-if="hasExplanation(paper.id)" class="notice">本窗口中这篇论文的解读记录也会清除。已经发出的请求仍可能计费。</p>
      <div class="control-actions">
        <button class="button secondary" autofocus :disabled="!!busy" @click="confirmation?.close()">取消</button>
        <button class="button danger" :disabled="!!busy" @click="remove">{{ removeFile ? '确认移除' : '确认删除' }}</button>
      </div>
    </dialog>
  </section>
</template>

<style scoped>
.workspace-paper { display: grid; min-width: 0; gap: 14px; grid-template-columns: minmax(0, 1fr); align-items: start; }
.reading { grid-template-columns: minmax(0, 1fr) 300px; }
.reading:has(.pdf-reader.expanded) { grid-template-columns: minmax(0, 1fr); }
.reader-pane { min-width: 0; }
.reader-header { display: flex; align-items: center; gap: 12px; margin-bottom: 10px; }
.reader-header strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 14px; }
.reader-header .muted { flex-shrink: 0; max-width: 40%; overflow-wrap: anywhere; }
.editor, form, fieldset, label, .identity, .files { display: grid; gap: 12px; min-width: 0; }
.conflict, .difference { display: grid; min-width: 0; gap: 8px; }
.conflict { padding: 12px; background: var(--tint); border-radius: 12px; font-size: 13px; }
.difference { border-top: 1px solid var(--line); padding-top: 12px; }
.difference small { color: var(--muted); }
.difference p { margin: 0; padding: 8px; background: var(--surface); max-height: 12em; overflow: auto; white-space: pre-wrap; border-radius: 7px; }
.editor { padding: clamp(14px, 2vw, 22px); overflow-wrap: anywhere; gap: 16px; }
.identity, label, .files { gap: 7px; }
.identity h2 { line-height: 1.55; }
details { font-size: 13px; }
summary { cursor: pointer; font-weight: 600; }
details p { margin-top: 8px; white-space: pre-wrap; }
.byline summary { color: var(--accent); }
.byline label { margin-top: 8px; }
.files { padding-block: 12px; border-block: 1px solid var(--line); }
.metadata { display: grid; grid-template-columns: 100px minmax(0, 1fr); gap: 10px; }
input, select, textarea { min-width: 0; width: 100%; font-weight: 400; }
input, select { min-height: 38px; padding: 7px 9px; border: 1px solid var(--edge); border-radius: 8px; background: var(--field); }
.reading .editor { padding: 14px; }
.reading textarea { max-height: 55dvh; }
@media (max-width: 900px) {
  .files .button.primary { scroll-margin-block: 16px min(14dvh, 102px); }
  .reader-header button { scroll-margin-top: 12px; }
}
@media (max-width: 1080px) {
  .reading { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 480px) {
  .files > .control-actions, .reader-header { gap: 8px; }
  .files > .control-actions .button, .reader-header .button { padding-inline: 7px; min-height: 44px; }
  .files > .control-actions .cancel { margin-left: auto; min-height: 44px; padding-inline: 3px; }
  .identity .tag, .identity .muted { font-size: 12px; }
}
</style>
