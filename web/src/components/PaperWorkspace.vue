<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onMounted, onUnmounted, reactive, ref } from 'vue'
import { ArrowLeft, BookOpen, Download, ExternalLink, FileDown, Paperclip, Trash2 } from 'lucide-vue-next'
import { api, post, uploadPdf, type LibraryPaper } from '../api'
import { safeSourceUrl } from '../display'

const PdfReader = defineAsyncComponent(() => import('./PdfReader.vue'))
const props = defineProps<{ paper: LibraryPaper; statuses: Record<LibraryPaper['status'], string> }>()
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
const notes = ref<HTMLTextAreaElement>()

function fields(paper: LibraryPaper) {
  return {
    title: paper.title, authors: (paper.authors ?? []).join('\n'), status: paper.status,
    tags: paper.tags.join('，'), notes: paper.notes,
  }
}
const draft = reactive(fields(props.paper))
const dirty = computed(() => {
  const saved = fields(props.paper)
  return draft.title !== saved.title || draft.authors !== saved.authors || draft.tags !== saved.tags ||
    draft.status !== saved.status || draft.notes !== saved.notes
})
function reset() {
  Object.assign(draft, fields(props.paper))
  error.value = message.value = ''
}
function warnOnExit(event: BeforeUnloadEvent) {
  if (dirty.value) event.preventDefault()
}
onMounted(() => window.addEventListener('beforeunload', warnOnExit))
onUnmounted(() => window.removeEventListener('beforeunload', warnOnExit))

function patch(changes: Partial<LibraryPaper>) {
  return api<LibraryPaper>(path, {
    method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(changes),
  })
}

// Coalesce rapid scrolling and serialize writes so an older position cannot finish last.
let pageWrites = Promise.resolve()
let latestPage = props.paper.page
function savePage(page: number) {
  if (page === latestPage || busy.value === 'remove') return
  latestPage = page
  pageWrites = pageWrites.then(async () => {
    if (page !== latestPage) return
    try {
      const result = await patch({ page })
      emit('update', { ...props.paper, page: result.page, updated_at: result.updated_at })
    } catch (reason) {
      if (latestPage === page) latestPage = props.paper.page
      error.value = '阅读进度未保存。' + (reason as Error).message
    }
  })
}
function appendNote(text: string) {
  const value = [draft.notes.trimEnd(), text.trim()].filter(Boolean).join('\n\n')
  if (value.length > 20000) {
    error.value = '摘录后将超过 20000 字，未添加。请缩短笔记或选择更短的原文。'
    return
  }
  draft.notes = value
  error.value = ''
  message.value = '已添加到笔记草稿'
  void nextTick(() => {
    if (notes.value) notes.value.scrollTop = notes.value.scrollHeight
  })
}
async function savePending() {
  if (busy.value) return false
  if (!dirty.value) {
    await pageWrites
    return true
  }
  const tags = [...new Set(draft.tags.split(/[,，]/).map(value => value.trim()).filter(Boolean))]
  const authors = draft.authors.split('\n').map(value => value.trim()).filter(Boolean)
  if (authors.length > 100 || authors.some(name => Array.from(name).length > 200)) {
    error.value = '最多可录入 100 位作者，每位不超过 200 字。'
    return false
  }
  if (!draft.title.trim() || tags.length > 20 || tags.some(value => value.length > 40)) {
    error.value = '标题不能为空。最多可设置 20 个标签，每个不超过 40 字。'
    return false
  }
  busy.value = 'save'
  error.value = message.value = ''
  try {
    await pageWrites
    const previous = fields(props.paper)
    const saved = await patch({
      title: draft.title !== previous.title ? draft.title : undefined,
      authors: draft.authors !== previous.authors ? authors : undefined,
      tags: draft.tags !== previous.tags ? tags : undefined,
      notes: draft.notes !== previous.notes ? draft.notes : undefined,
      status: draft.status !== previous.status ? draft.status : undefined,
    })
    Object.assign(draft, fields(saved))
    emit('update', saved)
    message.value = '已保存'
    return true
  } catch (reason) {
    error.value = (reason as Error).message
    return false
  } finally { busy.value = null }
}
defineExpose({ savePending, editing: computed(() => dirty.value || !!busy.value) })

async function obtain(file?: File) {
  if (busy.value) return
  busy.value = file ? 'upload' : 'download'
  error.value = message.value = ''
  try {
    const updated = file
      ? await uploadPdf(file, props.paper.id)
      : await post<LibraryPaper>(`${path}/download`, { allow_external: true })
    if (!dirty.value) Object.assign(draft, fields(updated))
    emit('update', updated)
    latestPage = updated.page
    message.value = 'PDF 已保存到本机'
  } catch (reason) {
    error.value = (reason as Error).message
  } finally { busy.value = null }
}
function attach() {
  const file = picker.value?.files?.[0]
  if (file) void obtain(file)
  if (picker.value) picker.value.value = ''
}
function askToRemove(fileOnly: boolean) {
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
      const result = await api<LibraryPaper>(`${path}/pdf`, { method: 'DELETE' })
      reading.value = false
      emit('update', result)
      message.value = '已移除 PDF'
    } else {
      await api<void>(path, { method: 'DELETE' })
      emit('removed', props.paper.id)
    }
  } catch (reason) {
    error.value = (reason as Error).message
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
        <button class="button compact secondary" @click="reading = false"><ArrowLeft :size="15" />返回列表</button>
        <strong>{{ paper.title }}</strong>
      </div>
      <PdfReader :key="paper.id" :paper-id="paper.id" :initial-page="paper.page" :inert="!!busy"
        @page="savePage" @note="appendNote" />
    </div>
    <div class="card editor">
      <template v-if="!reading">
        <div class="identity">
          <div class="tag-row">
            <span class="tag">{{ statuses[paper.status] }}</span>
            <span v-if="paper.published_at" class="muted">{{ paper.published_at.slice(0, 10) }}</span>
            <a v-if="source" class="text-button" :href="source" target="_blank" rel="noopener noreferrer">
              论文主页 <ExternalLink :size="13" />
            </a>
          </div>
          <h2>{{ paper.title }}</h2>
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
        <div v-if="paper.has_pdf" class="files">
          <div class="control-actions">
            <button class="button compact primary" @click="reading = true"><BookOpen :size="15" />阅读 PDF</button>
            <a class="button compact secondary" :href="`${path}/pdf?download=true`"><FileDown :size="15" />导出 PDF</a>
            <button class="text-button cancel" :disabled="!!busy" @click="askToRemove(true)">移除 PDF</button>
          </div>
          <span class="muted">本地 PDF · {{ (paper.pdf_bytes / 1048576).toFixed(2) }} MiB · 第 {{ paper.page }} 页</span>
        </div>
        <div v-else class="files">
          <div class="control-actions">
            <button v-if="paper.arxiv_id || paper.doi || source" class="button compact primary" :disabled="!!busy" @click="obtain()">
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
        <p v-if="error" class="notice danger" role="alert">{{ error }}</p>
        <fieldset :disabled="!!busy">
          <label>论文标题<input v-model="draft.title" required maxlength="500"></label>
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
            <button class="button compact primary" type="submit" :disabled="!!busy || !dirty">保存修改</button>
          </div>
        </div>
      </form>
      <button v-if="!reading" type="button" class="text-button cancel" :disabled="!!busy" @click="askToRemove(false)">
        <Trash2 :size="14" />删除论文
      </button>
    </div>
    <dialog ref="confirmation" class="confirm-dialog" aria-labelledby="remove-heading" @cancel="busy && $event.preventDefault()">
      <h2 id="remove-heading">{{ removeFile ? '移除 PDF？' : '删除这篇论文？' }}</h2>
      <p class="delete-question">{{ paper.title }}</p>
      <p v-if="removeFile">移除论文库中的 PDF 副本，保留论文信息、标签和笔记。</p>
      <p v-else>将永久删除论文库中的记录、PDF 副本和全部笔记。研究报告和原始文件会保留。</p>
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
.editor, form, fieldset, label, .identity, .files { display: grid; gap: 12px; min-width: 0; }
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
@media (max-width: 1080px) {
  .reading { grid-template-columns: minmax(0, 1fr); }
}
</style>
