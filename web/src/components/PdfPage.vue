<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { PDFDocumentProxy, PDFPageProxy, RenderTask, TextLayer } from 'pdfjs-dist/legacy/build/pdf.mjs'
import { citationRuns, matchingRuns, plainPageText } from '../pdfText'

const props = defineProps<{
  engine: typeof import('pdfjs-dist/legacy/build/pdf.mjs')
  pdf: PDFDocumentProxy
  number: number
  width: number
  renderWidth: number
  selected: boolean
  keyword: string
  citation?: string
}>()
const emit = defineEmits<{ size: [number, number]; ready: [number, string, boolean] }>()
const frame = ref<HTMLDivElement>()
const paintedWidth = ref(0)
const failed = ref(false)
let version = 0
let source: PDFPageProxy | undefined
let painting: RenderTask | undefined
let layer: TextLayer | undefined

function highlight() {
  if (!layer) return
  const runs = matchingRuns(layer.textContentItemsStr, props.keyword)
  layer.textDivs.forEach((span, index) => span.classList.toggle('match', runs[index]))
}

function markCitation(content: Awaited<ReturnType<PDFPageProxy['getTextContent']>> | null) {
  if (!props.citation || !content || !layer) return false
  const { textDivs, textContentItemsStr } = layer
  // A truncated PDF.js text layer cannot establish uniqueness across the page.
  if (textDivs.length !== content.items.filter(item => 'str' in item).length) return false
  const marked = citationRuns(textContentItemsStr, props.citation)
  if (!marked) return false
  textDivs.forEach((span, index) => span.classList.toggle('citation-line', marked[index]))
  return true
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
    if (content) {
      layer = new props.engine.TextLayer({ textContentSource: content, container: overlay, viewport })
      await layer.render()
    } else {
      layer = undefined
    }
    if (version === request) {
      highlight()
      emit('ready', props.number, content ? plainPageText(content) : '', markCitation(content))
    }
  } catch {
    if (version === request) {
      failed.value = true
      emit('ready', props.number, '', false)
    }
  }
}

watch(() => props.renderWidth, draw)
watch(() => props.selected, selected => {
  if (!selected && paintedWidth.value !== props.renderWidth) void draw()
})
watch(() => props.keyword, highlight)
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
.page-frame :deep(span::selection) { background: #498eff66; }
</style>
