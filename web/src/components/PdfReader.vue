<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef } from 'vue'
import { BookOpen, ChevronLeft, ChevronRight, Maximize2, Minimize2, Minus, NotebookPen, Plus, Search, X } from 'lucide-vue-next'
import type { PDFDocumentLoadingTask, PDFDocumentProxy } from 'pdfjs-dist/legacy/build/pdf.mjs'
import workerUrl from 'pdfjs-dist/legacy/build/pdf.worker.mjs?url'
import { api } from '../api'
import { passage, plainPageText, searchKey } from '../pdfText'
import PdfPage from './PdfPage.vue'

const props = defineProps<{ paperId: string; initialPage: number; expectedDigest?: string }>()
const emit = defineEmits<{ page: [number]; note: [string] }>()
const path = '/api/library/' + encodeURIComponent(props.paperId)
const stage = ref<HTMLDivElement>()
const stack = ref<HTMLDivElement>()
const pdf = shallowRef<PDFDocumentProxy>()
const page = ref(1)
const total = ref(0)
const zoom = ref(100)
const baseWidth = ref(1)
const width = computed(() => baseWidth.value * zoom.value / 100)
const renderWidth = ref(1)
const expanded = ref(false)
const error = ref('')
const defaultRatio = ref(612 / 792)
const sizes = reactive(new Map<number, number>())
const visible = reactive(new Set<number>())
const nearby = new Set<number>()
const texts = reactive(new Map<number, string>())
const text = computed(() => texts.get(page.value) ?? '')
const rendering = computed(() => !error.value && !texts.has(page.value))
const selection = shallowRef<{ text: string; page: number } | null>(null)
const excerpt = computed(() => selection.value?.text || text.value)
const scope = computed(() => selection.value ? '选区' : '本页')
let engine: typeof import('pdfjs-dist/legacy/build/pdf.mjs')
let loading: PDFDocumentLoadingTask | undefined
let pages: IntersectionObserver | undefined
let resize: ResizeObserver | undefined
let paintTimer = 0
let scrollFrame = 0
let closed = false

function sheet(number: number) {
  return stack.value?.children.item(number - 1) as HTMLElement | null | undefined
}

function setSize(number: number, ratio: number) {
  if (Number.isFinite(ratio) && ratio > 0) sizes.set(number, ratio)
}

function selectPage(number: number) {
  if (page.value !== number) {
    if (!nearby.has(page.value)) {
      visible.delete(page.value)
      texts.delete(page.value)
    }
    page.value = number
    visible.add(number)
    emit('page', number)
  }
}

function pageAt(offset: number) {
  let first = 1
  let last = total.value
  while (first < last) {
    const mid = Math.floor((first + last) / 2)
    const element = sheet(mid)
    if (!element) return page.value
    if (element.offsetTop + element.offsetHeight <= offset) first = mid + 1
    else last = mid
  }
  return first
}

function followScroll() {
  if (!total.value || scrollFrame) return
  scrollFrame = requestAnimationFrame(() => {
    scrollFrame = 0
    const panel = stage.value
    if (panel) selectPage(pageAt(panel.scrollTop + panel.clientHeight / 2))
  })
}

function scrollToPage(number: number) {
  const panel = stage.value
  const element = sheet(number)
  if (!panel || !element) return
  visible.add(number)
  panel.scrollTop = element.offsetTop
  selectPage(number)
}

async function openPdf() {
  error.value = ''
  try {
    engine = await import('pdfjs-dist/legacy/build/pdf.mjs')
    if (closed) return
    engine.GlobalWorkerOptions.workerSrc = workerUrl
    loading = engine.getDocument({
      url: path + '/pdf' + (props.expectedDigest ? '?sha256=' + encodeURIComponent(props.expectedDigest) : ''),
      withCredentials: true, enableXfa: false, disableWorkerRendering: true,
      cMapUrl: '/assets/pdfjs/cmaps/', cMapPacked: true, iccUrl: '/assets/pdfjs/iccs/',
      standardFontDataUrl: '/assets/pdfjs/standard_fonts/', wasmUrl: '/assets/pdfjs/wasm/',
      canvasMaxAreaInBytes: 64 * 1024 * 1024,
    })
    const document = await loading.promise
    if (props.expectedDigest && (props.initialPage < 1 || props.initialPage > document.numPages)) {
      throw new Error('Invalid PDF citation page')
    }
    const first = await document.getPage(1)
    if (closed) return
    const dimensions = first.getViewport({ scale: 1 })
    defaultRatio.value = dimensions.width / dimensions.height
    pdf.value = document
    total.value = document.numPages
    await nextTick()
    if (closed || !stage.value) return
    pages = new IntersectionObserver(entries => {
      for (const entry of entries) {
        const number = Number((entry.target as HTMLElement).dataset.page)
        if (entry.isIntersecting) {
          nearby.add(number)
          visible.add(number)
        } else {
          nearby.delete(number)
          if (number !== page.value) {
            visible.delete(number)
            texts.delete(number)
          }
        }
      }
    }, { root: stage.value, rootMargin: '480px 0px' })
    for (const element of Array.from(stack.value?.children ?? [])) pages.observe(element)
    scrollToPage(Math.min(total.value, Math.max(1, props.initialPage || 1)))
  } catch (reason) {
    if (closed) return
    error.value = props.expectedDigest ? '原 PDF 已移除、更换或无法打开。仍可展开查看原文片段。'
      : reason instanceof Error && reason.name === 'PasswordException'
      ? '文件已加密，请导入解密后的 PDF。' : '无法打开 PDF，请检查文件是否完整。'
    await loading?.destroy()
  }
}

async function resizePages(value: number, nextWidth: number, clientX?: number, clientY?: number) {
  const panel = stage.value
  if (!panel || (zoom.value === value && baseWidth.value === nextWidth)) return
  const box = panel.getBoundingClientRect()
  const x = clientX !== undefined ? Math.min(box.width, Math.max(0, clientX - box.left)) : panel.clientWidth / 2
  const y = clientY !== undefined ? Math.min(box.height, Math.max(0, clientY - box.top)) : panel.clientHeight / 3
  const offset = panel.scrollTop + y
  const number = pageAt(offset)
  const before = sheet(number)
  const vertical = before ? (offset - before.offsetTop) / Math.max(1, before.offsetHeight) : 0
  const horizontal = before ? (panel.scrollLeft + x - before.offsetLeft) / Math.max(1, before.offsetWidth) : 0
  zoom.value = value
  baseWidth.value = nextWidth
  await nextTick()
  const after = sheet(number)
  if (after) {
    panel.scrollTop = after.offsetTop + after.offsetHeight * vertical - y
    panel.scrollLeft = after.offsetLeft + after.offsetWidth * horizontal - x
  }
  window.clearTimeout(paintTimer)
  paintTimer = window.setTimeout(() => { renderWidth.value = width.value }, 120)
}

let zoomFrame = 0
let queuedZoom = 100
function magnify(value: number, clientX?: number, clientY?: number) {
  queuedZoom = Math.round(Math.min(300, Math.max(50, value)))
  cancelAnimationFrame(zoomFrame)
  zoomFrame = requestAnimationFrame(() => {
    zoomFrame = 0
    void resizePages(queuedZoom, baseWidth.value, clientX, clientY)
  })
}

let gestureZoom: number | undefined
function startGesture(event: Event) {
  event.preventDefault()
  gestureZoom = zoom.value
}
function changeGesture(event: Event) {
  event.preventDefault()
  const { scale, clientX, clientY } = event as Event & { scale: number; clientX?: number; clientY?: number }
  if (gestureZoom !== undefined && Number.isFinite(scale)) magnify(gestureZoom * scale, clientX, clientY)
}
function endGesture(event: Event) {
  event.preventDefault()
  gestureZoom = undefined
}
function pinchWheel(event: WheelEvent) {
  if (!event.ctrlKey) return
  event.preventDefault()
  if (gestureZoom !== undefined) return
  const delta = event.deltaY * (event.deltaMode === WheelEvent.DOM_DELTA_LINE ? 16 : 1)
  magnify((zoomFrame ? queuedZoom : zoom.value) * Math.exp(-delta * .012), event.clientX, event.clientY)
}

function nativePinch(event: Event) {
  const { x, y, delta } = (event as CustomEvent<{ x: number; y: number; delta: number }>).detail
  if (!stage.value?.contains(document.elementFromPoint(x, y)) || !Number.isFinite(delta)) return
  magnify((zoomFrame ? queuedZoom : zoom.value) * (1 + delta), x, y)
}

function capture() {
  const current = window.getSelection()
  function pageOf(node: Node | null) {
    const element = node instanceof Element ? node : node?.parentElement
    const source = element?.closest<HTMLElement>('.sheet')
    return source && stage.value?.contains(source) ? Number(source.dataset.page) : null
  }
  const start = pageOf(current?.anchorNode ?? null)
  const selected = current?.toString().trim()
  selection.value = start && selected && pageOf(current?.focusNode ?? null) === start
    ? { page: start, text: selected } : null
}

const searching = ref(false)
const findBox = ref<HTMLInputElement>()
const keyword = ref('')
const matches = ref<number[]>([])
const scanned = ref(0)
const skipped = ref(0)
const activeKey = ref('')
let searchId = 0
let targetMatch: number | undefined

function scrollMatch() {
  if (!stage.value || !targetMatch) return
  const first = sheet(targetMatch)?.querySelector('.match')
  if (!first) return
  const rect = first.getBoundingClientRect()
  const area = stage.value.getBoundingClientRect()
  stage.value.scrollTop = Math.max(
    sheet(targetMatch)?.offsetTop ?? 0,
    stage.value.scrollTop + rect.top - area.top - stage.value.clientHeight / 3,
  )
  selectPage(targetMatch)
  if (rect.left < area.left || rect.right > area.right) stage.value.scrollLeft += rect.left - area.left - 24
  targetMatch = undefined
}

function pageReady(number: number, content: string) {
  texts.set(number, content)
  if (number === targetMatch) scrollMatch()
}
function resetSearch() {
  searchId++
  matches.value = []
  scanned.value = skipped.value = 0
  targetMatch = undefined
  activeKey.value = ''
}
async function toggleSearch() {
  searching.value = !searching.value
  resetSearch()
  await nextTick()
  findBox.value?.focus()
}
function nextMatch(direction: number) {
  const hits = matches.value
  const target = direction > 0
    ? hits.find(n => n > page.value) ?? hits[0]
    : [...hits].reverse().find(n => n < page.value) ?? hits[hits.length - 1]
  if (!target) return
  targetMatch = target
  if (target !== page.value) scrollToPage(target)
  void nextTick(scrollMatch)
}
async function find() {
  const document = pdf.value
  if (!document) return
  const key = searchKey(keyword.value)
  if (key && key === activeKey.value) return nextMatch(1)
  resetSearch()
  if (!key) return
  activeKey.value = key
  const id = searchId
  for (let number = 1; number <= total.value; number++) {
    try {
      const source = await document.getPage(number)
      if (id !== searchId) return
      const contents = plainPageText(await source.getTextContent())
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
const pending = ref(false)
const explanation = ref<{ answer: string; model: string }>()
const explainError = ref('')
let request: AbortController | undefined
function note(value: string, label: string, number = selection.value?.page ?? page.value) {
  emit('note', '第 ' + number + ' 页 · ' + label + '\n' + value)
}
function showExplain() {
  fragmentPage.value = selection.value?.page ?? page.value
  fragment.value = passage(excerpt.value)
  truncated.value = fragment.value.length < excerpt.value.length
  question.value = '请解释这段文字的核心观点、依据与局限。'
  explanation.value = undefined
  explainError.value = ''
  dialog.value?.showModal()
}
async function explain() {
  if (pending.value || !question.value.trim()) return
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
    pending.value = false
  }
}

onMounted(() => {
  const panel = stage.value!
  const fitWidth = () => Math.max(1, panel.clientWidth - 24)
  baseWidth.value = renderWidth.value = fitWidth()
  resize = new ResizeObserver(() => void resizePages(zoom.value, fitWidth()))
  resize.observe(panel)
  panel.addEventListener('gesturestart', startGesture, { passive: false })
  panel.addEventListener('gesturechange', changeGesture, { passive: false })
  panel.addEventListener('gestureend', endGesture, { passive: false })
  panel.addEventListener('wheel', pinchWheel, { passive: false })
  window.addEventListener('researchos:pdf-magnify', nativePinch)
  document.addEventListener('selectionchange', capture)
  void openPdf()
})
onBeforeUnmount(() => {
  closed = true
  searchId++
  cancelAnimationFrame(zoomFrame)
  cancelAnimationFrame(scrollFrame)
  window.clearTimeout(paintTimer)
  resize?.disconnect()
  pages?.disconnect()
  stage.value?.removeEventListener('gesturestart', startGesture)
  stage.value?.removeEventListener('gesturechange', changeGesture)
  stage.value?.removeEventListener('gestureend', endGesture)
  stage.value?.removeEventListener('wheel', pinchWheel)
  window.removeEventListener('researchos:pdf-magnify', nativePinch)
  document.removeEventListener('selectionchange', capture)
  request?.abort()
  void loading?.destroy()
})
</script>

<template>
  <section class="pdf-reader card" :class="{ expanded }" aria-label="PDF 阅读器" data-testid="pdf-reader">
    <div class="reader-tools">
      <span aria-label="阅读页码">第 {{ page }} / {{ total || '…' }} 页</span>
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
    <div v-if="!expectedDigest" class="extract">
      <div class="tools">
        <button class="text-button" :disabled="!excerpt" @mousedown.prevent @click="note(excerpt, '原文摘录')"><NotebookPen />摘录{{ scope }}</button>
        <button class="text-button" :disabled="!excerpt || pending" @mousedown.prevent @click="showExplain"><BookOpen />解读{{ scope }}</button>
      </div>
      <span v-if="rendering" class="muted" role="status">正在读取第 {{ page }} 页…</span>
      <span v-else-if="selection" class="muted">已选 {{ selection.text.length }} 字</span>
      <span v-else-if="text" class="muted">拖选原文可摘录片段</span>
      <span v-else-if="!error" class="muted">本页无可提取文字</span>
    </div>
    <div ref="stage" class="stage" tabindex="0" aria-label="连续阅读 PDF" :aria-busy="rendering"
      @scroll.passive="followScroll" @pointerdown="selection = null">
      <div v-if="error" class="empty-state" role="alert">
        <p>{{ error }}</p><button class="button secondary compact" @click="openPdf">重新加载</button>
      </div>
      <div v-else ref="stack" class="page-stack" :style="{ '--sheet-width': width + 'px' }">
        <div v-for="number in total" :key="number" class="sheet" :data-page="number"
          :style="{ aspectRatio: String(sizes.get(number) ?? defaultRatio) }">
          <PdfPage v-if="visible.has(number) && pdf" :engine="engine" :pdf="pdf" :number="number"
            :width="width" :render-width="renderWidth" :keyword="activeKey"
            @size="setSize" @ready="pageReady" />
        </div>
      </div>
    </div>
    <dialog v-if="!expectedDigest" ref="dialog" class="explain" aria-labelledby="reader-explain-title" @close="request?.abort()">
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
        <p v-if="explainError" role="alert" class="notice danger">{{ explainError }}</p>
        <button class="button primary compact" :disabled="pending || !question.trim()">{{ pending ? '正在解读…' : '开始解读' }}</button>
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
.reader-tools, .tools, .find, .extract { display: flex; align-items: center; }
.reader-tools, .find, .extract { padding: 8px 12px; gap: 6px; flex-wrap: wrap; border-bottom: 1px solid var(--line); }
.reader-tools, .extract { justify-content: space-between; }
.reader-tools { font-size: 13px; font-variant-numeric: tabular-nums; color: var(--muted); }
.icon-button { color: var(--text); }
.icon-button[aria-pressed=true] { background: var(--tint); color: var(--accent); }
.icon-button :deep(svg) { width: 17px; height: 17px; }
.fit { padding: 0 5px; min-width: 50px; height: 30px; border: 1px solid var(--edge); border-radius: 7px; background: var(--field); color: var(--text); font-size: 12px; }
.find input { background: var(--field); color: var(--text); height: 30px; min-height: 30px; border: 1px solid var(--edge); border-radius: 7px; padding: 0 8px; }
.find input { min-width: 100px; flex: 1; font-size: 13px; }
.find p { width: 100%; }
.extract .tools { gap: 16px; }
.extract :deep(svg) { width: 15px; height: 15px; }
.stage { position: relative; overflow: auto; height: clamp(315px, 65dvh, 1000px); background: var(--sidebar); scrollbar-gutter: stable; }
.expanded .stage { height: 80dvh; }
.page-stack { display: grid; justify-items: center; gap: 12px; width: max(100%, calc(var(--sheet-width) + 16px)); padding: 12px 8px; box-sizing: border-box; }
.sheet { width: var(--sheet-width); position: relative; overflow: hidden; background: white; box-shadow: 0 2px 8px #0a173325; }
.explain { width: min(580px, calc(100vw - 28px)); max-height: 85dvh; border: 1px solid var(--edge); color: var(--text); background: var(--surface); border-radius: 14px; padding: 18px; overflow-wrap: anywhere; }
.explain::backdrop { background: #10182880; }
.explain[open], .explain form { display: grid; gap: 14px; font-size: 14px; }
.explain textarea { min-height: 85px; }
.explain summary { cursor: pointer; color: var(--muted); font-size: 13px; }
.explain details p, .answer { white-space: pre-wrap; }
.explain details p { max-height: 24dvh; overflow: auto; margin-top: 8px; padding: 10px; background: var(--field); border-radius: 8px; }
.explain .button { justify-self: end; }
</style>
