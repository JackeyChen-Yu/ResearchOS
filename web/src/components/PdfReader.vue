<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { BookOpen, ChevronLeft, ChevronRight, Maximize2, Minimize2, Minus, NotebookPen, Plus, Search, X } from 'lucide-vue-next'
import type { PDFDocumentLoadingTask, PDFDocumentProxy, PDFPageProxy, RenderTask, TextLayer } from 'pdfjs-dist/legacy/build/pdf.mjs'
import workerUrl from 'pdfjs-dist/legacy/build/pdf.worker.mjs?url'
import { api } from '../api'
import { matchingRuns, passage, searchKey } from '../pdfText'

const props = defineProps<{ paperId: string; initialPage: number }>()
const emit = defineEmits<{ page: [number]; note: [string] }>()
const path = '/api/library/' + encodeURIComponent(props.paperId)
const stage = ref<HTMLDivElement>()
const sheet = ref<HTMLDivElement>()
const page = ref(1)
const jump = ref(1)
const total = ref(0)
const zoom = ref(100)
const expanded = ref(false)
const rendering = ref(true)
const error = ref('')
const text = ref('')
const selectable = ref(false)
const selection = ref('')
const excerpt = computed(() => selection.value || text.value)
const scope = computed(() => selection.value ? '选区' : '本页')
let engine: typeof import('pdfjs-dist/legacy/build/pdf.mjs')
let loading: PDFDocumentLoadingTask | undefined
let pdf: PDFDocumentProxy | undefined
let visible: PDFPageProxy | undefined
let painting: RenderTask | undefined
let layer: TextLayer | undefined
let observer: ResizeObserver
let resizeTimer = 0
let sequence = 0
let closed = false

type Content = Awaited<ReturnType<PDFPageProxy['getTextContent']>>
function plain(content: Content) {
  return content.items.map(item => 'str' in item ? item.str + (item.hasEOL ? '\n' : '') : '').join('').trim()
}

async function openPdf() {
  error.value = ''
  rendering.value = true
  try {
    engine = await import('pdfjs-dist/legacy/build/pdf.mjs')
    if (closed) return
    engine.GlobalWorkerOptions.workerSrc = workerUrl
    loading = engine.getDocument({
      url: path + '/pdf', withCredentials: true, enableXfa: false, disableWorkerRendering: true,
      cMapUrl: '/assets/pdfjs/cmaps/', cMapPacked: true, iccUrl: '/assets/pdfjs/iccs/',
      standardFontDataUrl: '/assets/pdfjs/standard_fonts/', wasmUrl: '/assets/pdfjs/wasm/',
      canvasMaxAreaInBytes: 64 * 1024 * 1024,
    })
    pdf = await loading.promise
    if (closed) return
    total.value = pdf.numPages
    page.value = jump.value = Math.min(total.value, Math.max(1, props.initialPage || 1))
    if (page.value !== props.initialPage) emit('page', page.value)
    await renderPage()
  } catch (reason) {
    if (closed) return
    error.value = reason instanceof Error && reason.name === 'PasswordException'
      ? '文件已加密，请导入解密后的 PDF。' : '无法打开 PDF，请检查文件是否完整。'
    rendering.value = false
    await loading?.destroy()
  }
}

async function renderPage(keepPosition = false) {
  const box = sheet.value
  const panel = stage.value
  if (!pdf || !panel || !box || !panel.clientWidth) return
  const request = ++sequence
  const position = keepPosition ? panel.scrollTop / panel.scrollHeight : 0
  painting?.cancel()
  layer?.cancel()
  layer = undefined
  rendering.value = true
  selectable.value = false
  error.value = text.value = selection.value = ''
  const number = page.value
  try {
    const source = await pdf.getPage(number)
    if (request !== sequence) return
    if (visible !== source) visible?.cleanup()
    visible = source
    const width = Math.max(1, panel.clientWidth - 24) * zoom.value / 100
    const scale = width / source.getViewport({ scale: 1 }).width
    const viewport = source.getViewport({ scale })
    const height = viewport.height
    if (!Number.isFinite(height) || height < 1 || height > 100000) throw new Error()
    // Bound the backing surface even on high-density screens and oversized pages.
    const ratio = Math.min(
      window.devicePixelRatio || 1, 2, 8192 / Math.max(width, height), Math.sqrt(12000000 / (width * height)),
    )
    const canvas = document.createElement('canvas')
    canvas.width = Math.ceil(width * ratio)
    canvas.height = Math.ceil(height * ratio)
    canvas.setAttribute('aria-hidden', 'true')
    const overlay = document.createElement('div')
    overlay.className = 'textLayer'
    box.style.width = width + 'px'
    box.style.height = height + 'px'
    box.style.setProperty('--total-scale-factor', String(scale * source.userUnit))
    box.replaceChildren(canvas, overlay)
    panel.scrollTop = panel.scrollHeight * position
    if (!keepPosition) panel.scrollLeft = 0
    painting = source.render({
      canvas, viewport, transform: [ratio, 0, 0, ratio, 0, 0],
      annotationMode: engine.AnnotationMode.DISABLE,
    })
    const [content] = await Promise.all([source.getTextContent().catch(() => null), painting.promise])
    if (request !== sequence || !content) return
    text.value = plain(content)
    layer = new engine.TextLayer({ textContentSource: content, container: overlay, viewport })
    await layer.render()
    if (request === sequence) {
      selectable.value = layer.textDivs.length > 0
      highlight(!keepPosition)
    }
  } catch {
    if (request !== sequence) return
    if (!text.value) {
      box.replaceChildren()
      error.value = '本页加载失败，请重试或查看其他页。'
    }
  } finally {
    if (request === sequence) rendering.value = false
  }
}

function navigate(number: number) {
  const target = Number.isInteger(number) ? Math.min(total.value, Math.max(1, number)) : page.value
  jump.value = target
  if (page.value === target) return
  page.value = target
  emit('page', target)
  void renderPage()
}
function magnify(value: number) {
  zoom.value = value
  void renderPage(true)
}
function capture() {
  if (!selectable.value || rendering.value) return
  const current = window.getSelection()
  if (current && sheet.value?.contains(current.anchorNode) && sheet.value.contains(current.focusNode)) {
    selection.value = current.toString().trim()
  }
}

// Index only after a search request. Keep page matches, not a second copy of the document.
const searching = ref(false)
const findBox = ref<HTMLInputElement>()
const keyword = ref('')
const matches = ref<number[]>([])
const scanned = ref(0)
const skipped = ref(0)
let searchId = 0
let activeKey = ''

function highlight(scroll: boolean) {
  if (!layer || !stage.value) return
  if (!activeKey) {
    sheet.value?.querySelectorAll('.match').forEach(span => span.classList.remove('match'))
    return
  }
  const runs = matchingRuns(layer.textContentItemsStr, activeKey)
  layer.textDivs.forEach((span, i) => span.classList.toggle('match', runs[i]))
  const first = layer.textDivs[runs.indexOf(true)]
  if (!scroll || !first) return
  const panel = stage.value
  const rect = first.getBoundingClientRect()
  const area = panel.getBoundingClientRect()
  panel.scrollTop += rect.top - area.top - panel.clientHeight / 3
  panel.scrollLeft += rect.left - area.left - 40
}
function resetSearch() {
  searchId++
  matches.value = []
  scanned.value = skipped.value = 0
  activeKey = ''
  highlight(false)
}
async function toggleSearch() {
  searching.value = !searching.value
  resetSearch()
  await nextTick()
  findBox.value?.focus()
}
function nextMatch(direction: number) {
  const pages = matches.value
  const target = direction > 0
    ? pages.find(n => n > page.value) ?? pages[0]
    : [...pages].reverse().find(n => n < page.value) ?? pages[pages.length - 1]
  if (target === page.value) highlight(true)
  else if (target) navigate(target)
}
async function find() {
  if (!pdf) return
  const key = searchKey(keyword.value)
  if (key && key === activeKey) return nextMatch(1)
  resetSearch()
  if (!key) return
  activeKey = key
  const id = searchId
  for (let number = 1; number <= total.value; number++) {
    try {
      const source = await pdf.getPage(number)
      if (id !== searchId) return
      const contents = plain(await source.getTextContent())
      if (id !== searchId) return
      if (searchKey(contents).includes(key)) {
        matches.value.push(number)
        if (matches.value.length === 1 && !dialog.value?.open) nextMatch(1)
      }
    } catch {
      if (id !== searchId) return
      skipped.value++
    }
    scanned.value = number
  }
}

const dialog = ref<HTMLDialogElement>()
const fragment = ref('')
const fragmentPage = ref(1)
const truncated = ref(false)
const question = ref('')
const consent = ref(false)
const pending = ref(false)
const explanation = ref<{ answer: string; model: string }>()
const explainError = ref('')
let request: AbortController | undefined
function note(value: string, label: string, number = page.value) {
  emit('note', '第 ' + number + ' 页 · ' + label + '\n' + value)
}
function showExplain() {
  fragmentPage.value = page.value
  fragment.value = passage(excerpt.value)
  truncated.value = fragment.value.length < excerpt.value.length
  question.value = '请解释这段文字的核心观点、依据与局限。'
  explanation.value = undefined
  consent.value = false
  explainError.value = ''
  dialog.value?.showModal()
}
async function explain() {
  if (pending.value || !consent.value || !question.value.trim()) return
  pending.value = true
  explainError.value = ''
  request = new AbortController()
  try {
    explanation.value = await api(path + '/explain', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: request.signal,
      body: JSON.stringify({
        page: fragmentPage.value, text: fragment.value, question: question.value.trim(), allow_external: true,
      }),
    })
  } catch (reason) {
    if (!request.signal.aborted) explainError.value = (reason as Error).message
  } finally {
    pending.value = consent.value = false
  }
}

onMounted(() => {
  let lastWidth = 0
  observer = new ResizeObserver(() => {
    const width = stage.value?.clientWidth
    if (!width || width === lastWidth) return
    const refit = !!lastWidth || !!pdf
    lastWidth = width
    window.clearTimeout(resizeTimer)
    if (refit) resizeTimer = window.setTimeout(() => void renderPage(true), 120)
  })
  observer.observe(stage.value!)
  document.addEventListener('selectionchange', capture)
  void openPdf()
})
onBeforeUnmount(() => {
  closed = true
  sequence++
  searchId++
  window.clearTimeout(resizeTimer)
  observer.disconnect()
  document.removeEventListener('selectionchange', capture)
  request?.abort()
  painting?.cancel()
  layer?.cancel()
  void loading?.destroy()
})
</script>

<template>
  <section class="pdf-reader card" :class="{ expanded }" aria-label="PDF 阅读器" data-testid="pdf-reader">
    <div class="reader-tools">
      <div class="tools">
        <button class="icon-button" aria-label="上一页" title="上一页" :disabled="page <= 1" @click="navigate(page - 1)"><ChevronLeft /></button>
        <form class="pager" @submit.prevent="navigate(jump)">
          <input v-model.number="jump" type="number" min="1" :max="total" :disabled="!total" aria-label="跳转页码" @change="navigate(jump)">
          <span>/ {{ total || '…' }}</span>
        </form>
        <button class="icon-button" aria-label="下一页" title="下一页" :disabled="page >= total" @click="navigate(page + 1)"><ChevronRight /></button>
      </div>
      <div class="tools">
        <button class="icon-button" aria-label="缩小" title="缩小" :disabled="zoom <= 50" @click="magnify(zoom - 25)"><Minus /></button>
        <button class="fit" aria-label="适合宽度" title="适合宽度" @click="magnify(100)">{{ zoom === 100 ? '适宽' : zoom + '%' }}</button>
        <button class="icon-button" aria-label="放大" title="放大" :disabled="zoom >= 300" @click="magnify(zoom + 25)"><Plus /></button>
      </div>
      <div class="tools">
        <button class="icon-button" aria-label="搜索全文" title="搜索全文" :aria-pressed="searching" :disabled="!total" @click="toggleSearch"><Search /></button>
        <button class="icon-button" :aria-label="expanded ? '收起阅读' : '展开阅读'" :title="expanded ? '收起阅读' : '展开阅读'" @click="expanded = !expanded"><Minimize2 v-if="expanded" /><Maximize2 v-else /></button>
      </div>
    </div>
    <form v-if="searching" class="find" role="search" @submit.prevent="find" @keydown.esc="toggleSearch">
      <input ref="findBox" v-model="keyword" aria-label="搜索关键词" type="search" maxlength="200" placeholder="在全文中查找" @input="resetSearch">
      <button class="text-button" :disabled="!keyword.trim()">查找</button>
      <div class="tools">
        <button type="button" class="icon-button" aria-label="上一个匹配页" :disabled="!matches.length" @click="nextMatch(-1)"><ChevronLeft /></button>
        <button type="button" class="icon-button" aria-label="下一个匹配页" :disabled="!matches.length" @click="nextMatch(1)"><ChevronRight /></button>
        <button type="button" class="icon-button" aria-label="关闭搜索" @click="toggleSearch"><X /></button>
      </div>
      <p v-if="scanned" class="muted" role="status">
        {{ matches.length ? matches.length + ' 页匹配' : scanned === total ? '无匹配页' : '查找中…' }}
        <span v-if="scanned < total"> · 已查 {{ scanned }} / {{ total }} 页</span>
        <span v-if="skipped"> · {{ skipped }} 页读取失败</span>
      </p>
    </form>
    <div class="extract">
      <div class="tools">
        <button class="text-button" :disabled="!excerpt" @mousedown.prevent @click="note(excerpt, '原文摘录')"><NotebookPen />摘录{{ scope }}</button>
        <button class="text-button" :disabled="!excerpt || pending" @mousedown.prevent @click="showExplain"><BookOpen />解读{{ scope }}</button>
      </div>
      <span v-if="rendering" class="muted" role="status">正在读取第 {{ page }} 页…</span>
      <span v-else-if="selection" class="muted">已选 {{ selection.length }} 字</span>
      <span v-else-if="text" class="muted">{{ selectable ? '拖选原文可摘录片段' : '本页仅可整页摘录' }}</span>
      <span v-else-if="!error" class="muted">本页无可提取文字</span>
    </div>
    <div ref="stage" class="stage" tabindex="0" :aria-label="'PDF 第 ' + page + ' 页'" :aria-busy="rendering"
      @keydown.left.prevent="page > 1 && navigate(page - 1)" @keydown.right.prevent="page < total && navigate(page + 1)"
      @pointerdown="selection = ''">
      <div v-if="error" class="empty-state" role="alert">
        <p>{{ error }}</p><button class="button secondary compact" @click="total ? renderPage() : openPdf()">重新加载</button>
      </div>
      <div ref="sheet" v-show="!error" class="sheet"></div>
    </div>
    <dialog ref="dialog" class="explain" aria-labelledby="reader-explain-title" @close="request?.abort()">
      <div class="controls-head">
        <h2 id="reader-explain-title">解读第 {{ fragmentPage }} 页</h2>
        <button class="icon-button" aria-label="关闭解读" @click="dialog?.close()"><X /></button>
      </div>
      <details>
        <summary>查看发送的原文 · {{ fragment.length }} 字{{ truncated ? '（已截取）' : '' }}</summary>
        <p>{{ fragment }}</p>
      </details>
      <form v-if="!explanation" @submit.prevent="explain">
        <textarea v-model="question" :readonly="pending" aria-label="向模型提问" maxlength="2000" required rows="3"></textarea>
        <label class="check-row"><input v-model="consent" :disabled="pending" type="checkbox">允许将上述原文和问题发送给已配置的模型，可能产生费用。</label>
        <p v-if="explainError" role="alert" class="notice danger">{{ explainError }}</p>
        <button class="button primary compact" :disabled="pending || !consent || !question.trim()">{{ pending ? '正在解读…' : '开始解读' }}</button>
      </form>
      <template v-else>
        <p><strong>{{ question }}</strong></p>
        <p class="answer">{{ explanation.answer }}</p>
        <p class="muted">{{ explanation.model }} · 模型解读，请结合原文核对。</p>
        <div class="control-actions">
          <button class="button secondary compact" @click="explanation = undefined">重新提问</button>
          <button class="button primary compact" @click="note(question + '\n' + explanation.answer, '模型解读', fragmentPage); dialog?.close()">解读加入笔记</button>
        </div>
      </template>
    </dialog>
  </section>
</template>

<style scoped>
.pdf-reader { overflow: hidden; min-width: 0; align-self: start; }
.reader-tools, .tools, .pager, .find, .extract { display: flex; align-items: center; }
.reader-tools, .find, .extract { padding: 8px 12px; gap: 6px; flex-wrap: wrap; border-bottom: 1px solid var(--line); }
.reader-tools, .extract { justify-content: space-between; }
.reader-tools, .pager { font-size: 13px; font-variant-numeric: tabular-nums; color: var(--muted); }
.icon-button { color: var(--text); }
.icon-button[aria-pressed=true] { background: var(--tint); color: var(--accent); }
.icon-button :deep(svg) { width: 17px; height: 17px; }
.fit { padding: 0 5px; min-width: 50px; height: 30px; border: 1px solid var(--edge); border-radius: 7px; background: var(--field); color: var(--text); font-size: 12px; }
.pager { gap: 5px; }
.pager input, .find input { background: var(--field); color: var(--text); height: 30px; min-height: 30px; border: 1px solid var(--edge); border-radius: 7px; padding: 0 8px; }
.pager input { text-align: center; width: 46px; appearance: textfield; padding: 0; }
.pager input::-webkit-inner-spin-button { appearance: none; }
.find input { min-width: 100px; flex: 1; font-size: 13px; }
.find p { width: 100%; }
.extract .tools { gap: 16px; }
.extract :deep(svg) { width: 15px; height: 15px; }
.stage { padding: 12px; overflow: auto; height: clamp(315px, 65dvh, 1000px); background: var(--sidebar); scrollbar-gutter: stable; overflow-anchor: none; }
.expanded .stage { height: 80dvh; }
.sheet { margin-inline: auto; position: relative; background: white; box-shadow: 0 2px 8px #0a173325; }
.sheet :deep(canvas) { width: 100%; height: 100%; display: block; }
/* PDF.js positions its transparent, selectable text runs via CSS variables. */
.sheet :deep(.textLayer) {
  position: absolute; inset: 0; overflow: hidden; color-scheme: only light; line-height: 1;
  transform-origin: 0 0; -webkit-text-size-adjust: none; text-size-adjust: none; forced-color-adjust: none;
  --scale-round-x: 1px; --scale-round-y: 1px; --min-font-size: 1;
}
.sheet :deep([data-main-rotation="90"]) { transform: rotate(90deg) translateY(-100%); }
.sheet :deep([data-main-rotation="180"]) { transform: rotate(180deg) translate(-100%, -100%); }
.sheet :deep([data-main-rotation="270"]) { transform: rotate(270deg) translateX(-100%); }
.sheet :deep(.textLayer :is(span, br)) {
  color: transparent; position: absolute; white-space: pre; cursor: text;
  -webkit-user-select: text; user-select: text; transform-origin: 0 0;
  font-size: calc(var(--total-scale-factor) * var(--min-font-size) * var(--font-height, 0px));
  transform: rotate(var(--rotate, 0deg)) scaleX(var(--scale-x, 1)) scale(calc(1 / var(--min-font-size)));
}
.sheet :deep(.match) { background: #ffcb2990; }
.sheet :deep(span::selection) { background: #498eff66; }
.explain { width: min(580px, calc(100vw - 28px)); max-height: 85dvh; border: 1px solid var(--edge); color: var(--text); background: var(--surface); border-radius: 14px; padding: 18px; overflow-wrap: anywhere; }
.explain::backdrop { background: #10182880; }
.explain[open], .explain form { display: grid; gap: 14px; font-size: 14px; }
.explain textarea { min-height: 85px; }
.explain summary { cursor: pointer; color: var(--muted); font-size: 13px; }
.explain details p, .answer { white-space: pre-wrap; }
.explain details p { max-height: 24dvh; overflow: auto; margin-top: 8px; padding: 10px; background: var(--field); border-radius: 8px; }
.explain .check-row { font-weight: 450; }
.explain .button { justify-self: end; }
</style>
