<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { LayoutGrid, ListTree } from 'lucide-vue-next'
import type { PDFDocumentProxy, RenderTask } from 'pdfjs-dist/legacy/build/pdf.mjs'

const props = defineProps<{ pdf: PDFDocumentProxy; page: number; ratio: number; annotationMode: number }>()
const emit = defineEmits<{ jump: [page: number] }>()
const tab = ref<'pages' | 'outline'>('pages')
const thumbnails = ref<HTMLElement>()
const painting = new Map<HTMLCanvasElement, RenderTask>()
let observer: IntersectionObserver | undefined
let closed = false

// Keep only the visible thumbnails and a small buffer. The main page renderer
// shares the PDF.js page, so this pane must never call page.cleanup().
async function paint(canvas: HTMLCanvasElement) {
  const number = Number(canvas.dataset.thumb)
  let task: RenderTask | undefined
  try {
    const page = await props.pdf.getPage(number)
    if (closed || !canvas.isConnected || !canvas.dataset.visible || painting.has(canvas)) return
    const base = page.getViewport({ scale: 1 })
    const viewport = page.getViewport({ scale: Math.min(232 / base.width, 330 / base.height) })
    canvas.width = Math.max(1, Math.ceil(viewport.width))
    canvas.height = Math.max(1, Math.ceil(viewport.height))
    task = page.render({ canvas, viewport, annotationMode: props.annotationMode })
    painting.set(canvas, task)
    await task.promise
  } catch {
    // The numbered button still navigates if the thumbnail cannot render.
  } finally {
    if (painting.get(canvas) === task) painting.delete(canvas)
  }
}
function followPage() {
  const panel = thumbnails.value
  const button = panel?.children[props.page - 1] as HTMLElement | undefined
  if (!panel || !button || tab.value !== 'pages') return
  if (button.offsetTop < panel.scrollTop || button.offsetTop + button.offsetHeight > panel.scrollTop + panel.clientHeight) {
    panel.scrollTop = button.offsetTop - (panel.clientHeight - button.offsetHeight) / 2
  }
}
watch(() => props.page, followPage, { flush: 'post' })
onMounted(() => {
  const panel = thumbnails.value!
  observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      const canvas = entry.target as HTMLCanvasElement
      if (entry.isIntersecting) {
        canvas.dataset.visible = '1'
        void paint(canvas)
      } else {
        delete canvas.dataset.visible
        painting.get(canvas)?.cancel()
        painting.delete(canvas)
        canvas.width = canvas.height = 1
      }
    }
  }, { root: panel, rootMargin: '200px 0px' })
  followPage()
  panel.querySelectorAll('canvas').forEach(canvas => observer?.observe(canvas))
})
onBeforeUnmount(() => {
  closed = true
  observer?.disconnect()
  painting.forEach(task => task.cancel())
})

type Entry = Awaited<ReturnType<PDFDocumentProxy['getOutline']>>[number]
const outline = shallowRef<{ item: Entry; depth: number }[]>()
const issue = ref('')
let request = 0
async function showOutline() {
  if (tab.value === 'outline') return
  tab.value = 'outline'
  if (outline.value) return
  try {
    const pending = (await props.pdf.getOutline() ?? []).map(item => ({ item, depth: 0 })).reverse()
    const rows = []
    while (pending.length) {
      const row = pending.pop()!
      rows.push(row)
      for (const child of [...row.item.items].reverse()) pending.push({ item: child, depth: row.depth + 1 })
    }
    outline.value = rows
  } catch { issue.value = '目录加载失败' }
}
async function navigate(item: Entry) {
  const id = ++request
  issue.value = ''
  try {
    const dest = typeof item.dest === 'string' ? await props.pdf.getDestination(item.dest) : item.dest
    const target = dest?.[0]
    const index = typeof target === 'number' ? target : await props.pdf.getPageIndex(target)
    if (!Number.isInteger(index) || index < 0 || index >= props.pdf.numPages) throw new Error()
    if (!closed && id === request && tab.value === 'outline') emit('jump', index + 1)
  } catch { if (id === request) issue.value = '无法定位该章节' }
}
function showPages() {
  request++
  tab.value = 'pages'
  void nextTick(followPage)
}
</script>

<template>
  <aside class="navigator" aria-label="PDF 导航">
    <div class="tabs">
      <button aria-label="页缩略图" title="页缩略图" :aria-pressed="tab === 'pages'" @click="showPages"><LayoutGrid :size="17" /></button>
      <button aria-label="目录" title="目录" :aria-pressed="tab === 'outline'" @click="showOutline"><ListTree :size="18" /></button>
    </div>
    <div v-show="tab === 'pages'" ref="thumbnails" class="thumbnails">
      <button v-for="number in pdf.numPages" :key="number" :aria-label="'转到第 ' + number + ' 页'"
        :aria-current="number === page ? 'page' : undefined" @click="emit('jump', number)">
        <canvas :data-thumb="number" aria-hidden="true" :style="{aspectRatio: String(ratio)}"></canvas>
        {{ number }}
      </button>
    </div>
    <div v-if="tab === 'outline'" class="outline">
      <p v-if="issue || !outline?.length" class="muted" role="status">{{ issue || (outline ? '此 PDF 没有目录' : '正在加载…') }}</p>
      <button v-for="({ item, depth }, index) in outline" :key="index"
        :style="{ paddingLeft: 9 + Math.min(4, depth) * 11 + 'px' }"
        :disabled="!item.dest" @click="navigate(item)">{{ item.title }}</button>
    </div>
  </aside>
</template>

<style scoped>
.navigator { background: var(--field); border-right: 1px solid var(--edge); width: clamp(154px, 14vw, 202px); display: flex; flex-direction: column; min-height: 0; flex: none; }
.tabs { display: flex; padding: 5px; gap: 4px; border-bottom: 1px solid var(--edge); background: var(--surface); }
button { background: none; padding: 0; border: none; border-radius: 5px; color: var(--muted); }
button:hover { background: var(--sidebar-hover); color: var(--text); }
.tabs button { flex: 1; display: grid; place-items: center; height: 30px; }
.tabs [aria-pressed=true] { background: var(--tint); color: var(--accent); }
.thumbnails, .outline { overflow-y: auto; overscroll-behavior: contain; padding: 8px; position: relative; }
.thumbnails button { display: grid; justify-items: center; gap: 8px; font-size: 12px; padding: 11px 8px 8px; width: 100%; font-variant-numeric: tabular-nums; }
.thumbnails button[aria-current] { color: var(--accent); font-weight: 650; background: var(--tint); }
canvas { width: min(100%, 112px); height: auto; max-height: 174px; object-fit: contain; background: white; box-shadow: 0 1px 4px #17254d30; border: 1px solid #d6dce6; }
[aria-current] canvas { outline: 2px solid var(--primary); }
.outline button { display: block; width: 100%; font-size: 13px; padding: 7px; text-align: left; line-height: 1.5; overflow-wrap: anywhere; color: var(--text); }
.outline p { text-align: center; padding-block: 12px; }
</style>
