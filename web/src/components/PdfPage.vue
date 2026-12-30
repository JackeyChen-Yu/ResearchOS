<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { PDFDocumentProxy, PDFPageProxy, RenderTask, TextLayer } from 'pdfjs-dist/legacy/build/pdf.mjs'
import { citationRuns, pageHighlights, plainPageText } from '../pdfText'
import { lookupRuns } from '../formulaMetadata'

const props = defineProps<{
  engine: typeof import('pdfjs-dist/legacy/build/pdf.mjs')
  pdf: PDFDocumentProxy
  number: number
  width: number
  renderWidth: number
  selected: boolean
  keyword: string
  occurrence?: number
  citation?: string
}>()
const emit = defineEmits<{ size: [number, number]; ready: [number, string, boolean, number] }>()
const frame = ref<HTMLDivElement>()
const paintedWidth = ref(0)
const failed = ref(false)
let version = 0
let source: PDFPageProxy | undefined
let painting: RenderTask | undefined
let layer: TextLayer | undefined
let lookup: ReturnType<typeof lookupRuns> | undefined

function highlight() {
  const host = frame.value
  if (!host || !layer) return
  host.querySelectorAll('.current-match').forEach(tag => tag.remove())
  const { textDivs } = layer
  const { marked, parts } = pageHighlights(lookup?.runs ?? layer.textContentItemsStr, props.keyword, props.occurrence)
  textDivs.forEach((span, i) => span.classList.toggle('match', marked[i]))
  if (!parts.length || !paintedWidth.value) return
  // Never split text nodes or change the browser's selection. The page frame
  // can be temporarily CSS-scaled while its replacement canvas is rendering.
  const box = host.getBoundingClientRect()
  const ratio = box.width / paintedWidth.value
  if (!ratio) return
  const markers = document.createDocumentFragment()
  for (const { run, from, to } of parts) {
    const node = textDivs[run]?.firstChild
    if (!(node instanceof Text) || !node.isConnected || to > node.length) continue
    const range = document.createRange()
    range.setStart(node, from)
    range.setEnd(node, to)
    for (const rect of range.getClientRects()) {
      if (!rect.width || !rect.height) continue
      const tag = document.createElement('i')
      tag.className = 'current-match'
      tag.setAttribute('aria-hidden', 'true')
      Object.assign(tag.style, {
        left: (rect.left - box.left) / ratio + 'px', top: (rect.top - box.top) / ratio + 'px',
        width: rect.width / ratio + 'px', height: rect.height / ratio + 'px',
      })
      markers.append(tag)
    }
  }
  host.append(markers)
}

function markCitation(content: Awaited<ReturnType<PDFPageProxy['getTextContent']>> | null) {
  if (!props.citation || !content || !layer || !lookup) return false
  const { textDivs, textContentItemsStr } = layer
  // A truncated PDF.js text layer cannot establish uniqueness across the page.
  if (textDivs.length !== content.items.filter(item => 'str' in item).length) return false
  const marked = citationRuns(textContentItemsStr, props.citation)
  if (!marked) return false
  // Verify the original text verbatim before deciding which lines are visible.
  const lines = marked.map((hit, i) => hit && lookup?.runs[i] === textContentItemsStr[i])
  textDivs.forEach((span, index) => span.classList.toggle('citation-line', lines[index]))
  return lines.some(Boolean)
}

function hasSelection() {
  if (!frame.value || !paintedWidth.value) return false
  if (props.selected) return true
  // A paint can finish before the browser dispatches selectionchange to the reader.
  // Check the actual range synchronously before removing its nodes.
  const selection = window.getSelection()
  return !!selection && !selection.isCollapsed && selection.containsNode(frame.value, true)
}

async function draw() {
  if (hasSelection()) return
  const request = ++version
  painting?.cancel()
  if (paintedWidth.value === props.renderWidth && !failed.value) return
  layer?.cancel()
  failed.value = false
  try {
    source = await props.pdf.getPage(props.number)
    if (version !== request) return
    const base = source.getViewport({ scale: 1 })
    emit('size', props.number, base.width / base.height)
    const width = Math.max(1, props.renderWidth)
    const scale = width / base.width
    const viewport = source.getViewport({ scale })
    const height = viewport.height
    if (!Number.isFinite(height) || height < 1 || height > 100000) throw new Error('Invalid page size')
    const ratio = Math.min(
      window.devicePixelRatio || 1, 2, 8192 / Math.max(width, height), Math.sqrt(8000000 / (width * height)),
    )
    const canvas = document.createElement('canvas')
    canvas.width = Math.ceil(width * ratio)
    canvas.height = Math.ceil(height * ratio)
    canvas.setAttribute('aria-hidden', 'true')
    const overlay = document.createElement('div')
    overlay.className = 'textLayer'
    overlay.style.setProperty('--total-scale-factor', String(scale * source.userUnit))
    painting = source.render({
      canvas, viewport, transform: [ratio, 0, 0, ratio, 0, 0],
      annotationMode: props.engine.AnnotationMode.DISABLE,
    })
    const [content] = await Promise.all([source.getTextContent().catch(() => null), painting.promise])
    if (version !== request || !frame.value || hasSelection()) return
    frame.value.style.height = height + 'px'
    frame.value.replaceChildren(canvas, overlay)
    paintedWidth.value = width
    lookup = undefined
    if (content) {
      layer = new props.engine.TextLayer({ textContentSource: content, container: overlay, viewport })
      await layer.render()
      if (version !== request || !layer) return
      const items = content.items.filter(item => 'str' in item)
      // A truncated or reordered text layer cannot safely address these runs.
      if (items.length === layer.textContentItemsStr.length &&
          items.every((item, index) => item.str === layer?.textContentItemsStr[index])) {
        lookup = lookupRuns(content)
        // The original nodes stay selectable and attached. Screen readers can
        // inspect the complete text via the page's explicit original-text action.
        if (lookup.folded) layer.textDivs.forEach((span, i) => {
          if (lookup?.runs[i] !== items[i].str) span.setAttribute('aria-hidden', 'true')
        })
      }
    } else {
      layer = undefined
    }
    if (version === request) {
      highlight()
      emit('ready', props.number, content ? plainPageText(content) : '', markCitation(content), lookup?.folded ?? 0)
    }
  } catch {
    if (version === request) {
      failed.value = true
      emit('ready', props.number, '', false, 0)
    }
  }
}

watch(() => props.renderWidth, draw)
watch(() => props.selected, selected => {
  if (!selected && paintedWidth.value !== props.renderWidth) void draw()
})
watch([() => props.keyword, () => props.occurrence], highlight, { flush: 'post' })
onMounted(() => void draw())
onBeforeUnmount(() => {
  version++
  painting?.cancel()
  layer?.cancel()
  source?.cleanup()
})
</script>

<template>
  <div ref="frame" class="page-frame" :style="{
    width: paintedWidth + 'px',
    transform: paintedWidth ? 'scale(' + width / paintedWidth + ')' : undefined,
  }"></div>
  <div v-if="failed" class="page-error" role="alert">
    <p>第 {{ number }} 页加载失败。</p>
    <button class="button secondary compact" type="button" @click="draw">重试</button>
  </div>
</template>

<style scoped>
.page-frame { position: absolute; inset: 0 auto auto 0; transform-origin: left top; }
.page-frame :deep(canvas) { width: 100%; height: 100%; display: block; }
.page-error { position: absolute; inset: 0; display: grid; place-content: center; gap: 8px; color: #24324a; }
.page-frame :deep(.textLayer) {
  position: absolute; inset: 0; overflow: hidden; color-scheme: only light; line-height: 1;
  transform-origin: 0 0; -webkit-text-size-adjust: none; text-size-adjust: none; forced-color-adjust: none;
  --scale-round-x: 1px; --scale-round-y: 1px; --min-font-size: 1;
}
.page-frame :deep([data-main-rotation="90"]) { transform: rotate(90deg) translateY(-100%); }
.page-frame :deep([data-main-rotation="180"]) { transform: rotate(180deg) translate(-100%, -100%); }
.page-frame :deep([data-main-rotation="270"]) { transform: rotate(270deg) translateX(-100%); }
.page-frame :deep(.textLayer :is(span, br)) {
  color: transparent; position: absolute; white-space: pre; cursor: text;
  -webkit-user-select: text; user-select: text; transform-origin: 0 0;
  font-size: calc(var(--total-scale-factor) * var(--min-font-size) * var(--font-height, 0px));
  transform: rotate(var(--rotate, 0deg)) scaleX(var(--scale-x, 1)) scale(calc(1 / var(--min-font-size)));
}
.page-frame :deep(.citation-line) { background: #61b8ff59; box-shadow: inset 0 -1px #1779c9; }
.page-frame :deep(.match) { background: #ffcb2990; }
.page-frame :deep(.current-match) {
  position: absolute; pointer-events: none; user-select: none; border-radius: 2px;
  background: #ff8a0059; outline: 1.5px solid #ad5000;
}
.page-frame :deep(span::selection) { background: #498eff66; }
</style>
