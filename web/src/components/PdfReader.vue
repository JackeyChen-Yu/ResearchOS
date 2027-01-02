<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef } from 'vue'
import { BookOpen, ChevronDown, ChevronLeft, ChevronRight, ChevronsLeft, ChevronsRight, Maximize2, Minimize2, Minus, NotebookPen, PanelLeft, Plus, Search, X } from 'lucide-vue-next'
import type { PDFDocumentLoadingTask, PDFDocumentProxy } from 'pdfjs-dist/legacy/build/pdf.mjs'
import workerUrl from 'pdfjs-dist/legacy/build/pdf.worker.mjs?url'
import { usePdfExplanation } from '../pdfExplanation'
import { connectionLoaded } from '../api'
import { editingElsewhere, isFindKey, pageNumber, usableKey } from '../findKeys'
import { anchoredTop } from '../pdfPosition'
import { countPageMatches, passage, searchKey } from '../pdfText'
import { lookupRuns } from '../formulaMetadata'
import PdfNavigation from './PdfNavigation.vue'
import PdfPage from './PdfPage.vue'

const props = defineProps<{
  paperId: string; initialPage: number; expectedDigest?: string; libraryDigest?: string | null; citation?: string
  paperTitle?: string; appendNote?: (text: string) => boolean
}>()
const emit = defineEmits<{ page: [number]; editNotes: [] }>()
const path = '/api/library/' + encodeURIComponent(props.paperId)
const reader = ref<HTMLElement>()
const stage = ref<HTMLDivElement>()
const stack = ref<HTMLDivElement>()
const pdf = shallowRef<PDFDocumentProxy>()
const page = ref(1)
const total = ref(0)
const zoom = ref(100)
const baseWidth = ref(1)
const width = computed(() => baseWidth.value * zoom.value / 100)
const renderWidth = ref(1)
const expanded = defineModel<boolean>('expanded', { default: false })
const navigation = ref(window.matchMedia('(min-width: 1024px)').matches)
function goTo(number: number) {
  if (!total.value || number < 1 || number > total.value || !Number.isInteger(number)) return
  targetMatch = undefined
  if (window.matchMedia('(max-width: 760px)').matches) navigation.value = false
  scrollToPage(number)
  stage.value?.focus({ preventScroll: true })
  stage.value?.scrollIntoView({ block: 'nearest' })
}
defineExpose({ goTo })
const error = ref('')
const located = ref<boolean>()
const defaultRatio = ref(612 / 792)
const sizes = reactive(new Map<number, number>())
const visible = reactive(new Set<number>())
const nearby = new Set<number>()
const texts = reactive(new Map<number, { original: string; folded: number }>())
const text = computed(() => texts.get(page.value)?.original ?? '')
const folded = computed(() => texts.get(page.value)?.folded ?? 0)
const rawDialog = ref<HTMLDialogElement>()
const rendering = computed(() => !error.value && !texts.has(page.value))
const selection = shallowRef<{ text: string; page: number } | null>(null)
const blockedSelection = ref(false)
const excerpt = computed(() => blockedSelection.value ? '' : selection.value?.text ?? text.value)
const scope = computed(() => selection.value || blockedSelection.value ? '选区' : '本页')
let engine: typeof import('pdfjs-dist/legacy/build/pdf.mjs')
let loading: PDFDocumentLoadingTask | undefined
let pages: IntersectionObserver | undefined
let resize: ResizeObserver | undefined
let paintTimer = 0
let scrollFrame = 0
let pinned: { top: number; offset: number } | undefined
let closed = false

function sheet(number: number) {
  return stack.value?.children.item(number - 1) as HTMLElement | null | undefined
}

function setSize(number: number, ratio: number) {
  if (!Number.isFinite(ratio) || ratio <= 0 || ratio === (sizes.get(number) ?? defaultRatio.value)) return
  const panel = stage.value
  if (!panel) return
  // A jump pins its requested sheet, even at the end of a short document.
  // In free reading only correct changes strictly above the visible sheet.
  const position = pinned
  const held = atJump(panel)
  const index = held ? page.value : pageAt(panel.scrollTop)
  const target = sheet(index)
  const priorWidth = width.value
  const before = { scroll: panel.scrollTop, sheet: target?.offsetTop ?? 0, offset: held ? position?.offset : undefined }
  sizes.set(number, ratio)
  if (!target || (!held && number >= index)) return
  void nextTick(() => {
    if (closed || position !== pinned || priorWidth !== width.value || target !== sheet(index)) return
    const next = anchoredTop(before, {
      sheet: target.offsetTop, scroll: panel.scrollTop, max: panel.scrollHeight - panel.clientHeight,
    })
    if (next === null) return
    panel.scrollTop = next
    if (held && position) position.top = panel.scrollTop
  })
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

// Several landscape sheets can fit in one viewport. A jump selects a specific
// sheet, even when scrollTop is clamped and a different sheet covers the center.
function jump(panel: HTMLElement, number: number, top: number) {
  panel.scrollTop = top
  pinned = { top: panel.scrollTop, offset: top - (sheet(number)?.offsetTop ?? top) }
  selectPage(number)
}

function atJump(panel: HTMLElement) {
  return pinned !== undefined && Math.abs(panel.scrollTop - pinned.top) < 1
}

function followScroll() {
  if (!total.value || scrollFrame) return
  scrollFrame = requestAnimationFrame(() => {
    scrollFrame = 0
    const panel = stage.value
    if (!panel || atJump(panel)) return
    pinned = undefined
    targetMatch = undefined
    if (panel.scrollTop <= 0) selectPage(1)
    else if (panel.scrollTop + panel.clientHeight >= panel.scrollHeight - 1) selectPage(total.value)
    else selectPage(pageAt(panel.scrollTop + panel.clientHeight / 2))
  })
}

function scrollToPage(number: number) {
  const panel = stage.value
  const element = sheet(number)
  if (!panel || !element) return
  visible.add(number)
  jump(panel, number, element.offsetTop)
}

async function openPdf() {
  error.value = ''
  try {
    engine = await import('pdfjs-dist/legacy/build/pdf.mjs')
    if (closed) return
    engine.GlobalWorkerOptions.workerSrc = workerUrl
    const digest = props.expectedDigest ?? props.libraryDigest
    loading = engine.getDocument({
      url: path + '/pdf' + (digest ? '?sha256=' + encodeURIComponent(digest) : ''),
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
    // Restoring the saved location is not a new progress write.
    page.value = Math.min(total.value, Math.max(1, props.initialPage || 1))
    scrollToPage(page.value)
  } catch (reason) {
    if (closed) return
    error.value = props.expectedDigest ? '原 PDF 已移除、更换或无法打开。仍可展开查看原文片段。'
      : reason instanceof Error && reason.name === 'PasswordException'
      ? '文件已加密，请导入解密后的 PDF。' : props.libraryDigest
        ? 'PDF 已移除、更换或无法打开，请返回论文列表并刷新。'
        : '无法打开 PDF，请检查文件是否完整。'
    await loading?.destroy()
  }
}

async function resizePages(value: number, nextWidth: number, clientX?: number, clientY?: number) {
  const panel = stage.value
  if (!panel || (zoom.value === value && baseWidth.value === nextWidth)) return
  const box = panel.getBoundingClientRect()
  const x = clientX !== undefined ? Math.min(box.width, Math.max(0, clientX - box.left)) : panel.clientWidth / 2
  const target = atJump(panel) ? sheet(page.value) : undefined
  const y = clientY !== undefined ? Math.min(box.height, Math.max(0, clientY - box.top))
    : target ? Math.max(0, target.offsetTop - panel.scrollTop) : panel.clientHeight / 3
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
    if (target && target.offsetTop < panel.scrollTop + panel.clientHeight &&
        target.offsetTop + target.offsetHeight > panel.scrollTop) {
      pinned = { top: panel.scrollTop, offset: panel.scrollTop - target.offsetTop }
    } else {
      pinned = undefined
      followScroll()
    }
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
  // showModal makes the reader inert. Chromium may then report a non-collapsed
  // range with no text. The disclosure has already frozen the original passage.
  if (dialog.value?.open) return
  const current = window.getSelection()
  const panel = stage.value
  // Ignore selections in the notes editor, search fields and other controls.
  // A virtualized page may disappear during a drag. After a rejected selection,
  // require a new single-page range or an explicit clear before using a whole page.
  if (!panel || !current || current.isCollapsed ||
      !Array.from({ length: current.rangeCount }, (_, i) => current.getRangeAt(i)).some(range => range.intersectsNode(panel))) {
    selection.value = null
    return
  }
  function pageOf(node: Node | null) {
    const element = node instanceof Element ? node : node?.parentElement
    const source = element?.closest('.textLayer')?.closest<HTMLElement>('.sheet')
    return source && panel?.contains(source) ? Number(source.dataset.page) : null
  }
  const start = pageOf(current.anchorNode)
  const samePage = current.rangeCount === 1 && start && pageOf(current.focusNode) === start
  const selected = samePage ? current.toString().trim() : ''
  selection.value = start && selected ? { page: start, text: selected } : null
  blockedSelection.value = !selection.value
}
function clearSelection() {
  window.getSelection()?.removeAllRanges()
  selection.value = null
  blockedSelection.value = false
  stage.value?.focus()
}
function currentPassage() {
  // selectionchange is asynchronous. Check the actual range before either action.
  capture()
  if (!excerpt.value) return null
  return { text: excerpt.value, page: selection.value?.page ?? page.value }
}

const tool = ref<'find' | 'jump'>()
const findButton = ref<HTMLButtonElement>()
const findBox = ref<HTMLInputElement>()
const pageButton = ref<HTMLButtonElement>()
const pageBox = ref<HTMLInputElement>()
const requestedPage = ref('')
const invalidPage = ref(false)
const keyword = ref('')
type MatchPage = { page: number; before: number; count: number }
const matches = ref<MatchPage[]>([])
const current = ref<(MatchPage & { local: number })>()
const hitCount = computed(() => {
  const last = matches.value.at(-1)
  return last ? last.before + last.count : 0
})
const scanned = ref(0)
const skipped = ref(0)
const activeKey = ref('')
let searchId = 0
let targetMatch: number | undefined

function scrollMatch() {
  if (closed || !stage.value || !targetMatch || current.value?.page !== targetMatch ||
      tool.value !== 'find' || dialog.value?.open || targetMatch !== page.value) return
  const first = sheet(targetMatch)?.querySelector('.current-match')
  if (!first) return
  const rect = first.getBoundingClientRect()
  const area = stage.value.getBoundingClientRect()
  jump(stage.value, targetMatch, Math.max(
    sheet(targetMatch)?.offsetTop ?? 0,
    stage.value.scrollTop + rect.top - area.top - stage.value.clientHeight / 3,
  ))
  if (rect.left < area.left || rect.right > area.right) stage.value.scrollLeft += rect.left - area.left - 24
  targetMatch = undefined
}

function revealCitation() {
  const panel = stage.value
  const target = sheet(props.initialPage)
  const line = target?.querySelector('.citation-line')
  if (!panel || !target || !line || !atJump(panel) || page.value !== props.initialPage || tool.value || selection.value) return
  // Respect scrolling while the page was rendering. Only move within the target page.
  const initial = Math.min(target.offsetTop, panel.scrollHeight - panel.clientHeight)
  if (Math.abs(panel.scrollTop - initial) > 2) return
  const rect = line.getBoundingClientRect()
  const area = panel.getBoundingClientRect()
  const top = rect.top - area.top
  if (rect.left < area.left || rect.right > area.right) panel.scrollLeft += rect.left - area.left - 24
  if (top > panel.clientHeight * 0.75) {
    jump(panel, props.initialPage, Math.min(panel.scrollTop + top - panel.clientHeight / 3,
      target.offsetTop + target.offsetHeight - panel.clientHeight / 2 - 1))
  }
}

async function returnToCitation() {
  capture()
  if (selection.value || blockedSelection.value || !props.expectedDigest || !total.value) return
  tool.value = undefined
  resetSearch()
  await nextTick()
  if (closed || !stage.value) return
  const target = props.initialPage
  // A distant sheet may have been virtualized. In that case pageReady will
  // recheck uniqueness and reveal the line only if the user hasn't moved.
  if (!texts.has(target)) located.value = undefined
  stage.value.scrollLeft = 0
  scrollToPage(target)
  stage.value.focus({ preventScroll: true })
  await nextTick()
  revealCitation()
}

function pageReady(number: number, content: string, marked: boolean, hidden: number) {
  texts.set(number, { original: content, folded: hidden })
  if (props.expectedDigest && props.citation && number === props.initialPage) {
    const first = located.value === undefined
    located.value = marked
    if (first && marked) void nextTick(revealCitation)
  }
  // A virtualized sheet or a new zoom level may have rebuilt the entire text
  // layer. Keep the exact occurrence in view unless the reader moved away.
  if (current.value?.page === number && page.value === number &&
      stage.value && atJump(stage.value) && !selection.value) targetMatch = number
  if (number === targetMatch) scrollMatch()
}
function resetSearch() {
  searchId++
  matches.value = []
  current.value = undefined
  scanned.value = skipped.value = 0
  targetMatch = undefined
  activeKey.value = ''
}
function closeTool(focusStage = false) {
  const trigger = tool.value === 'find' ? findButton : pageButton
  tool.value = undefined
  resetSearch()
  void nextTick(() => (focusStage ? stage.value : trigger.value)?.focus())
}
function openTool(name: 'find' | 'jump') {
  if (tool.value !== name) resetSearch()
  tool.value = name
  if (name === 'jump') {
    requestedPage.value = String(page.value)
    invalidPage.value = false
  }
  void nextTick(() => {
    const box = name === 'find' ? findBox.value : pageBox.value
    box?.focus()
    box?.select()
  })
}
function goToPage() {
  const number = pageNumber(requestedPage.value, total.value)
  if (!number) {
    invalidPage.value = true
    pageBox.value?.focus()
    pageBox.value?.select()
    return
  }
  scrollToPage(number)
  closeTool(true)
}
function readerKeys(event: KeyboardEvent) {
  const root = reader.value
  if (!root || !total.value || !usableKey(event) || root.closest('[inert]') || rawDialog.value?.open) return
  const modal = root.closest('dialog')
  const target = event.target instanceof Node ? event.target : null
  // A report preview may itself be above a citation drawer. Only its own
  // controls may act, never a covered reader or an unrelated modal.
  if (modal ? !modal.open || !modal.contains(target) : document.querySelector('dialog[open]')) return
  if (isFindKey(event) && !editingElsewhere(target, findBox.value)) {
    event.preventDefault()
    openTool('find')
  } else if (tool.value && event.key === 'Escape' && (modal || root.contains(target)) &&
      !event.altKey && !event.metaKey && !event.ctrlKey && !event.shiftKey) {
    event.preventDefault()
    closeTool()
  }
}
function findEnter(event: KeyboardEvent) {
  if (!usableKey(event) || event.metaKey || event.ctrlKey || event.altKey) return
  event.preventDefault()
  if (event.shiftKey && matches.value.length) nextMatch(-1)
  else void find()
}
function showMatch(hit: MatchPage, local: number) {
  current.value = { ...hit, local }
  targetMatch = hit.page
  if (hit.page !== page.value) scrollToPage(hit.page)
  void nextTick(scrollMatch)
}
function nextMatch(direction: 1 | -1, byPage = false) {
  const hits = matches.value
  if (!hits.length) return
  const here = current.value
  if (!byPage && here?.page === page.value) {
    const local = here.local + direction
    if (local >= 0 && local < here.count) return showMatch(here, local)
  }
  const target = direction > 0
    ? hits.find(hit => hit.page > page.value) ?? hits[0]
    : [...hits].reverse().find(hit => hit.page < page.value) ?? hits[hits.length - 1]
  showMatch(target, direction > 0 || byPage ? 0 : target.count - 1)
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
      const contents = await source.getTextContent()
      if (id !== searchId) return
      const count = countPageMatches(lookupRuns(contents).runs, key)
      if (count) {
        const hit = { page: number, before: hitCount.value, count }
        matches.value.push(hit)
        if (matches.value.length === 1 && !dialog.value?.open && !rawDialog.value?.open) showMatch(hit, 0)
      }
    } catch {
      if (id !== searchId) return
      skipped.value++
    }
    scanned.value = number
  }
}

function showOriginal() {
  capture()
  if (folded.value && !selection.value && !blockedSelection.value && window.getSelection()?.isCollapsed !== false) {
    rawDialog.value?.showModal()
  }
}
const dialog = ref<HTMLDialogElement>()
const fragment = ref('')
const fragmentPage = ref(1)
const truncated = ref(false)
const question = ref('')
const { attempt, send, dismiss, close, addToNotes } = usePdfExplanation(props.paperId, props.libraryDigest)
const explainLabel = computed(() => {
  switch (attempt.value?.state) {
    case 'pending': return '查看解读进度'
    case 'done': return '查看解读结果'
    case 'uncertain': return '核对上次解读'
    case 'rejected': return '查看解读提示'
    default: return '解读' + scope.value
  }
})
function extract() {
  const source = currentPassage()
  if (source) props.appendNote?.('第 ' + source.page + ' 页 · 原文摘录\n' + source.text)
}
function showExplain() {
  const previous = attempt.value
  const source = previous ?? currentPassage()
  if (!source) return
  fragmentPage.value = source.page
  fragment.value = previous?.text ?? passage(source.text)
  truncated.value = previous?.truncated ?? (fragment.value.length < source.text.length)
  question.value = previous?.question ?? '请解释这段文字的核心观点、依据与局限。'
  dialog.value?.showModal()
}
function explain() {
  if (blockedSelection.value || !connectionLoaded.value || attempt.value || !question.value.trim()) return
  void send({
    page: fragmentPage.value, text: fragment.value, question: question.value.trim(), truncated: truncated.value,
  }, props.paperTitle)
}
function closeExplain() {
  close()
  dialog.value?.close()
}
function noteExplanation() {
  if (props.appendNote && addToNotes(props.appendNote)) dialog.value?.close()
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
  window.addEventListener('keydown', readerKeys)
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
  window.removeEventListener('keydown', readerKeys)
  document.removeEventListener('selectionchange', capture)
  void loading?.destroy()
})
</script>

<template>
  <section ref="reader" class="pdf-reader card" :class="{ expanded, standalone: !expectedDigest }" aria-label="PDF 阅读器" data-testid="pdf-reader">
    <div class="reader-tools">
      <div class="tools navigation-tools">
        <button v-if="!expectedDigest && !expanded" class="icon-button" aria-label="页面导航" title="显示或隐藏页面导航"
          :aria-pressed="navigation" @click="navigation = !navigation"><PanelLeft /></button>
        <button ref="pageButton" class="fit page-number" type="button" :disabled="!total"
          :aria-expanded="tool === 'jump'" :aria-label="'跳至指定页，当前第 ' + page + ' 页，共 ' + (total || '…') + ' 页'"
          title="跳至指定页" @click="tool === 'jump' ? closeTool() : openTool('jump')">
          <span aria-label="阅读页码" aria-live="polite" aria-atomic="true">第 {{ page }} / {{ total || '…' }} 页</span>
          <ChevronDown :size="13" />
        </button>
      </div>
      <div class="tools">
        <button class="icon-button" aria-label="缩小" title="缩小" :disabled="zoom <= 50" @click="magnify(zoom - 25)"><Minus /></button>
        <button class="fit" aria-label="适合宽度" title="适合宽度" @click="magnify(100)">{{ zoom === 100 ? '适宽' : zoom + '%' }}</button>
        <button class="icon-button" aria-label="放大" title="放大" :disabled="zoom >= 300" @click="magnify(zoom + 25)"><Plus /></button>
      </div>
      <div v-if="!expectedDigest" class="extract">
        <div class="tools">
          <button class="text-button" :disabled="!excerpt" @mousedown.prevent @click="extract"><NotebookPen />摘录{{ scope }}</button>
          <button class="text-button" :disabled="!attempt && (!excerpt || !libraryDigest || !connectionLoaded)" @mousedown.prevent @click="showExplain"><BookOpen />{{ explainLabel }}</button>
        </div>
      </div>
      <div class="tools">
        <button ref="findButton" class="icon-button" aria-label="搜索全文" title="搜索全文（⌘F / Ctrl+F）"
          aria-keyshortcuts="Meta+f Control+f" :aria-expanded="tool === 'find'" :disabled="!total"
          @click="tool === 'find' ? closeTool() : openTool('find')"><Search /></button>
        <button class="icon-button" :aria-label="expanded ? '收起阅读' : '展开阅读'" :title="expanded ? '收起阅读' : '展开阅读'" @click="expanded = !expanded"><Minimize2 v-if="expanded" /><Maximize2 v-else /></button>
      </div>
    </div>
    <form v-if="tool === 'jump'" class="find" aria-label="按 PDF 页码跳转" @submit.prevent="goToPage">
      <input ref="pageBox" v-model="requestedPage" aria-label="目标页码" type="text" inputmode="numeric"
        :aria-invalid="invalidPage" :placeholder="'1 至 ' + total" maxlength="7" @input="invalidPage = false">
      <button class="text-button">跳转</button>
      <button type="button" class="icon-button" aria-label="取消跳转" @click="closeTool()"><X /></button>
      <p v-if="invalidPage" class="muted" role="alert">请填写 1 至 {{ total }} 之间的整数页码。</p>
    </form>
    <form v-else-if="tool === 'find'" class="find" role="search" aria-label="在当前 PDF 中查找" @submit.prevent="find">
      <input ref="findBox" v-model="keyword" aria-label="搜索关键词" type="search" maxlength="200" placeholder="在全文中查找"
        @input="resetSearch" @keydown.enter="findEnter">
      <button class="text-button" :disabled="!keyword.trim()">查找</button>
      <div class="tools">
        <button type="button" class="icon-button" aria-label="上一处匹配" title="上一处匹配（⇧Enter）"
          :disabled="!matches.length" @click="nextMatch(-1)"><ChevronLeft /></button>
        <button type="button" class="icon-button" aria-label="下一处匹配" title="下一处匹配（Enter）"
          :disabled="!matches.length" @click="nextMatch(1)"><ChevronRight /></button>
        <button type="button" class="icon-button" aria-label="上一个匹配页" title="上一个匹配页"
          :disabled="!matches.length" @click="nextMatch(-1, true)"><ChevronsLeft /></button>
        <button type="button" class="icon-button" aria-label="下一个匹配页" title="下一个匹配页"
          :disabled="!matches.length" @click="nextMatch(1, true)"><ChevronsRight /></button>
        <button type="button" class="icon-button" aria-label="关闭搜索" title="关闭搜索（Esc）" @click="closeTool()"><X /></button>
      </div>
      <p v-if="scanned" class="muted" role="status" :aria-live="scanned === total ? 'polite' : 'off'">
        <span v-if="hitCount" class="hit-count">{{ current ? current.before + current.local + 1 : '–' }} / {{ hitCount }} 处 · {{ matches.length }} 页匹配</span>
        <span v-else>{{ scanned === total ? '无匹配页' : '查找中…' }}</span>
        <span v-if="scanned < total"> · 已查 {{ scanned }} / {{ total }} 页</span>
        <span v-if="skipped"> · {{ skipped }} 页读取失败</span>
        <span v-if="hitCount > 1"> · Enter 下一处 · ⇧Enter 上一处</span>
      </p>
    </form>
    <div v-if="!expectedDigest && (blockedSelection || rendering || selection || !text && !error)" class="extract">
      <template v-if="blockedSelection">
        <span class="muted" role="status">请在同一页内选择文字。跨页、越界或空白选区无法摘录或解读。</span>
        <button class="text-button" @click="clearSelection">清除选区</button>
      </template>
      <span v-else-if="rendering" class="muted" role="status">正在读取第 {{ page }} 页…</span>
      <span v-else-if="selection" class="muted">已选 {{ selection.text.length }} 字</span>
      <span v-else-if="!error" class="muted">本页无可提取文字</span>
    </div>
    <div v-else-if="citation && !error" class="extract muted" role="status">
      <span v-if="located">蓝色标出第 {{ initialPage }} 页引文所在行，可能包含相邻文字。</span>
      <span v-else-if="located === false">第 {{ initialPage }} 页未能唯一定位完整引文，请展开原文片段核对。</span>
      <span v-else>正在定位第 {{ initialPage }} 页引文…</span>
      <button v-if="expectedDigest && total" class="text-button" type="button"
        :disabled="!!selection || blockedSelection" @mousedown.prevent @click="returnToCitation">
        {{ selection || blockedSelection ? '取消选区后返回' : located ? '回到引文' : '回到原页' }}
      </button>
    </div>
    <div v-if="folded" class="extract muted">
      <span>查找时跳过本页 {{ folded }} 段 LaTeXiT 公式编码。</span>
      <button type="button" class="text-button" aria-haspopup="dialog" :disabled="!!selection || blockedSelection"
        :title="selection || blockedSelection ? '请先取消文字选择' : undefined"
        @mousedown.prevent @click="showOriginal">查看原始文本</button>
      <dialog ref="rawDialog" class="explain" aria-label="PDF 原始文本" @click.self="rawDialog?.close()">
        <h2>第 {{ page }} 页原始文本</h2>
        <p class="muted">包含嵌入的公式编码。公式与排版请核对原页。整页摘录和解读保留这些编码。</p>
        <pre tabindex="0">{{ text }}</pre>
        <button class="button secondary compact" type="button" autofocus @click="rawDialog?.close()">关闭原始文本</button>
      </dialog>
    </div>
    <div class="reader-body">
      <PdfNavigation v-if="!expectedDigest && pdf && navigation && !expanded" :pdf="pdf" :page="page"
        :ratio="defaultRatio" :annotation-mode="engine.AnnotationMode.DISABLE" @jump="goTo" />
      <div ref="stage" class="stage" tabindex="0" aria-label="连续阅读 PDF" :aria-busy="rendering"
        @scroll.passive="followScroll" @pointerdown="selection = null">
        <div v-if="error" class="empty-state" role="alert">
          <p>{{ error }}</p><button class="button secondary compact" @click="openPdf">重新加载</button>
        </div>
        <div v-else ref="stack" class="page-stack" :style="{ '--sheet-width': width + 'px' }">
          <div v-for="number in total" :key="number" class="sheet" :data-page="number"
            :style="{ aspectRatio: String(sizes.get(number) ?? defaultRatio) }">
            <PdfPage v-if="visible.has(number) && pdf" :engine="engine" :pdf="pdf" :number="number"
              :citation="expectedDigest && number === initialPage ? citation : undefined"
              :width="width" :render-width="renderWidth" :keyword="activeKey" :selected="selection?.page === number"
              :occurrence="current?.page === number ? current.local : undefined"
              @size="setSize" @ready="pageReady" />
          </div>
        </div>
      </div>
    </div>
    <dialog v-if="!expectedDigest" ref="dialog" class="explain" aria-labelledby="reader-explain-title"
      @cancel.prevent="closeExplain" @close="capture">
      <div class="controls-head">
        <h2 id="reader-explain-title">解读第 {{ fragmentPage }} 页</h2>
        <button class="icon-button" aria-label="关闭解读" @click="closeExplain"><X /></button>
      </div>
      <details>
        <summary>查看发送的原文 · {{ fragment.length }} 字{{ truncated ? '（已截取）' : '' }}</summary>
        <p>{{ fragment }}</p>
      </details>
      <template v-if="attempt?.state === 'done'">
        <p><strong>{{ attempt.question }}</strong></p>
        <p class="answer">{{ attempt.answer }}</p>
        <p class="muted">{{ attempt.model }} · {{ attempt.usage }} · 费用以服务商账单为准。请结合原文核对。</p>
        <p v-if="attempt.noteFailed" role="alert" class="notice">上次添加会使笔记超过 20000 字，笔记未改动。可直接复制回答，或先收起并缩短笔记，再从「查看解读结果」加入，无需重新请求模型。结果仅在本次会话中保留。</p>
        <p v-else class="muted">关闭后仍可在本窗口查看。要保留回答，请加入笔记并保存。想解读其他段落时，请先清除本次结果。</p>
        <div class="control-actions">
          <button class="text-button" @click="dismiss(); closeExplain()">清除解读结果</button>
          <template v-if="attempt.noteFailed">
            <button class="button secondary compact" @click="closeExplain(); emit('editNotes')">收起并编辑笔记</button>
          </template>
          <button v-else class="button secondary compact" :disabled="blockedSelection" @click="dismiss">就原段落重新提问</button>
          <button class="button primary compact" @click="noteExplanation">解读加入笔记</button>
        </div>
      </template>
      <form v-else @submit.prevent="explain">
        <textarea v-model="question" :readonly="!!attempt" aria-label="向模型提问" maxlength="2000" required rows="3"></textarea>
        <p id="explanation-cost" class="muted"><strong>每次解读最多 1 次模型请求，可能单独计费。</strong>仅向当前模型发送页码、上方原文和本次问题，不发送笔记或 PDF 文件。</p>
        <template v-if="attempt && attempt.state !== 'pending'">
          <p role="alert" class="notice danger">{{ attempt.error }}<template v-if="attempt.state === 'uncertain'"> 再次发送可能重复计费。</template></p>
          <button class="button secondary compact" type="button" @click="dismiss">
            {{ attempt.state === 'uncertain' ? '我已了解，重新准备' : '返回编辑' }}
          </button>
        </template>
        <template v-else>
          <p v-if="blockedSelection" class="muted" role="status">请先关闭解读，重新选择同一页中的文字。</p>
          <p v-if="attempt" class="muted" role="status">关闭窗口不会取消已发送的请求，可在本次会话中返回这篇论文查看结果。</p>
          <button class="button primary compact" :disabled="blockedSelection || !!attempt || !question.trim()" aria-describedby="explanation-cost"
            @click="$event.detail > 1 && $event.preventDefault()">{{ attempt ? '正在解读…' : '开始解读' }}</button>
        </template>
      </form>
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
.reader-tools [aria-expanded=true], .icon-button[aria-pressed=true] { background: var(--tint); color: var(--accent); }
.icon-button :deep(svg) { width: 17px; height: 17px; }
.fit { padding: 0 5px; min-width: 50px; height: 30px; border: 1px solid var(--edge); border-radius: 7px; background: var(--field); color: var(--text); font-size: 12px; }
.page-number { display: inline-flex; align-items: center; gap: 3px; white-space: nowrap; }
.find input { background: var(--field); color: var(--text); height: 30px; min-height: 30px; border: 1px solid var(--edge); border-radius: 7px; padding: 0 8px; }
.find input { min-width: 100px; flex: 1; font-size: 13px; }
.find p { width: 100%; }
.find .tools { margin-left: auto; }
.hit-count { font-variant-numeric: tabular-nums; color: var(--text); white-space: nowrap; }
.extract .tools { gap: 16px; }
.extract :deep(svg) { width: 15px; height: 15px; }
.stage { position: relative; overflow: auto; height: clamp(315px, 65dvh, 1000px); background: var(--paper-desk); scrollbar-gutter: stable; }
.expanded .stage { height: 80dvh; }
.page-stack { display: grid; justify-items: center; gap: 12px; width: max(100%, calc(var(--sheet-width) + 16px)); padding: 12px 8px; box-sizing: border-box; }
.sheet { width: var(--sheet-width); position: relative; overflow: hidden; background: white; box-shadow: 0 2px 8px #0a173325; }
.explain { width: min(580px, calc(100vw - 28px)); max-height: 85dvh; border: 1px solid var(--edge); color: var(--text); background: var(--surface); border-radius: 14px; padding: 18px; overflow-wrap: anywhere; }
.explain::backdrop { background: #10182880; }
.explain[open], .explain form { display: grid; gap: 14px; font-size: 14px; }
.explain textarea { min-height: 85px; }
.explain pre { max-height: 48dvh; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; background: var(--field); border-radius: 8px; padding: 10px; margin: 0; }
.explain summary { cursor: pointer; color: var(--muted); font-size: 13px; }
.explain details p, .answer { white-space: pre-wrap; }
.explain details p { max-height: 24dvh; overflow: auto; margin-top: 8px; padding: 10px; background: var(--field); border-radius: 8px; }
.explain .button { justify-self: end; }
.standalone { display: flex; flex-direction: column; height: 100%; border: 0; border-radius: 0; box-shadow: none; }
.standalone .reader-tools { flex: none; min-height: 46px; padding: 6px 10px; gap: 4px; }
.reader-tools .extract { padding: 0; border: none; }
.reader-tools .extract .tools { gap: 6px; }
.reader-tools .text-button { padding: 6px 8px; border-radius: 5px; font-weight: 500; font-size: 13px; }
.reader-tools .text-button:hover { text-decoration: none; background: var(--tint); }
.standalone .reader-body { position: relative; display: flex; flex: 1; min-height: 0; }
.standalone .stage { flex: 1; min-width: 0; height: 100%; overscroll-behavior: contain; }
.standalone .stage:focus-visible { outline-offset: -2px; outline-width: 2px; }
.standalone .fit { background: transparent; border-radius: 5px; }
.standalone .page-number { margin-left: 5px; }
.standalone > .extract { padding-block: 4px; }
@media (max-width: 760px) {
  .navigator { position: absolute; inset: 0 auto 0 0; z-index: 2; box-shadow: 5px 0 12px #15234814; width: 174px; }
  .standalone .reader-tools { padding-inline: 5px; }
  .reader-tools .extract { order: 1; width: 100%; justify-content: center; }
  .standalone .icon-button { width: 30px; }
  .standalone .fit { min-width: 36px; padding-inline: 3px; }
}
</style>
