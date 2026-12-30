<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { api, ApiError } from '../api'
import { usableKey } from '../findKeys'

interface TableSummary {
  index: number
  pages: number[]
  caption: string
  rows: number
  columns: number
}
interface Status {
  available: boolean
  result: {
    pages: number
    pages_without_text: number[]
    table_count: number
    tables: TableSummary[]
  } | null
}
interface Cell {
  text: string
  start_row_offset_idx: number
  end_row_offset_idx: number
  start_col_offset_idx: number
  end_col_offset_idx: number
  column_header: boolean
  row_header: boolean
}
interface TableData { num_rows: number; num_cols: number; table_cells: Cell[] }
interface TableDetail { data: TableData; native_text: { page_no: number; text: string }[] }
interface DisplayCell { text: string; spanRows: number; spanCols: number; header: boolean }

const props = defineProps<{ path: string; digest: string }>()
const emit = defineEmits<{ openPage: [page: number] }>()
const base = `${props.path}/structure`
const version = `sha256=${encodeURIComponent(props.digest)}`
const status = ref<Status>()
const pending = ref<'read' | 'parse' | 'table'>()
const error = ref('')
const query = ref('')
const selected = ref<{ item: TableSummary } & TableDetail>()
const field = ref<HTMLInputElement>()
const summary = ref<HTMLElement>()
const matchedQuery = ref<string>()
const current = computed(() => matchedQuery.value === query.value.trim())
const retry = ref<TableSummary | 'read'>()
let activeRead: AbortController | undefined

// Only GETs are interruptible. Local parsing can still finish after navigation.
function cancelRead() {
  activeRead?.abort()
  activeRead = undefined
  if (pending.value !== 'parse') pending.value = undefined
}
function stop(event?: KeyboardEvent) {
  if (!activeRead || (event && !usableKey(event))) return
  event?.preventDefault()
  cancelRead()
  const target = field.value ?? summary.value
  target?.focus()
}
function invalidate() {
  cancelRead()
  selected.value = undefined
  retry.value = undefined
  error.value = ''
}
function changeQuery() {
  invalidate()
  matchedQuery.value = undefined
}
watch(query, changeQuery, { flush: 'sync' })
onBeforeUnmount(cancelRead)

const displayRows = computed(() => {
  const data = selected.value?.data
  if (!data || data.num_rows * data.num_cols > 3000) return null
  const starts = new Map(data.table_cells.map(cell => [
    `${cell.start_row_offset_idx}:${cell.start_col_offset_idx}`, cell,
  ]))
  const covered = new Set<string>()
  const rows: DisplayCell[][] = []
  for (let row = 0; row < data.num_rows; row++) {
    const output: DisplayCell[] = []
    for (let col = 0; col < data.num_cols; col++) {
      const key = `${row}:${col}`
      if (covered.has(key)) continue
      const cell = starts.get(key)
      const lastRow = Math.max(row + 1, Math.min(cell?.end_row_offset_idx ?? row + 1, data.num_rows))
      const lastCol = Math.max(col + 1, Math.min(cell?.end_col_offset_idx ?? col + 1, data.num_cols))
      for (let r = row; r < lastRow; r++) {
        for (let c = col; c < lastCol; c++) covered.add(`${r}:${c}`)
      }
      output.push({ text: cell?.text ?? '', spanRows: lastRow - row, spanCols: lastCol - col,
        header: !!(cell?.column_header || cell?.row_header) })
    }
    rows.push(output)
  }
  return rows
})

async function load(action: 'read' | 'parse' | TableSummary) {
  if (pending.value) return
  if (typeof action === 'object' && !current.value) return
  invalidate()
  pending.value = typeof action === 'object' ? 'table' : action
  const search = action === 'parse' ? '' : query.value.trim()
  const controller = action === 'parse' ? undefined : new AbortController()
  activeRead = controller
  const options = { signal: controller?.signal, cache: 'no-store' } as const
  try {
    if (typeof action === 'object') {
      const detail = await api<TableDetail>(`${base}/table/${action.index}?${version}`, options)
      if (!controller?.signal.aborted) selected.value = { item: action, ...detail }
    } else {
      matchedQuery.value = undefined
      const result = action === 'parse'
        ? await api<Status>(`${base}?${version}`, { method: 'POST' })
        : await api<Status>(`${base}?${version}&query=${encodeURIComponent(search)}`, options)
      if (controller?.signal.aborted) return
      status.value = result
      matchedQuery.value = search
    }
  } catch (reason) {
    if (controller?.signal.aborted) return
    if (reason instanceof ApiError && [404, 409].includes(reason.status)) status.value = undefined
    error.value = reason instanceof ApiError ? reason.message : '暂时无法连接本机服务。'
    if (action !== 'parse') retry.value = status.value ? action : 'read'
  } finally {
    if (!controller?.signal.aborted) {
      activeRead = undefined
      pending.value = undefined
    }
  }
}

function toggle(event: Event) {
  if (!(event.currentTarget as HTMLDetailsElement).open) cancelRead()
  else if (!status.value) void load('read')
}
</script>

<template>
  <details class="pdf-structure" @toggle="toggle" @keydown.esc="stop">
    <summary ref="summary">结构化解析</summary>
    <div class="structure-content">
      <p v-if="error" class="notice danger" role="alert">{{ error }}
        <button v-if="retry" type="button" class="text-button" @click="load(retry)">重试</button>
      </p>
      <p v-if="pending" class="muted" role="status">
        {{ pending === 'parse' ? '正在本机读取文字、版面和表格…' : '正在读取结构化结果…' }}
        <button v-if="pending !== 'parse'" type="button" class="text-button" aria-keyshortcuts="Escape" @click="stop()">取消读取</button>
      </p>
      <template v-if="status?.result">
        <div class="control-actions">
          <a class="button compact secondary" :href="`${base}/export?${version}&format=md`">导出 Markdown</a>
          <a class="button compact secondary" :href="`${base}/export?${version}&format=json`">导出 JSON</a>
        </div>
        <p class="muted">{{ status.result.pages }} 页 · {{ status.result.table_count }} 张表格</p>
        <p v-if="status.result.pages_without_text.length" class="notice">
          以下页面未提取到文字，请查看原页核对是否需要 OCR。{{ status.result.pages_without_text.join('、') }}
        </p>
        <template v-if="status.result.table_count">
          <form class="structure-search" @submit.prevent="load('read')">
            <input ref="field" v-model="query" type="search" aria-label="查找表格内容" @compositionstart="changeQuery"
              placeholder="输入表题、指标或数值" maxlength="100">
            <button class="button compact secondary" :disabled="!!pending">查找表格</button>
          </form>
          <p v-if="!current && !pending && !error" class="muted" role="status">按回车键查找，留空可查看全部表格。</p>
          <p v-else-if="current && !status.result.tables.length" class="muted" role="status">没有匹配的表格。</p>
          <ul v-else-if="current" class="structure-tables" aria-label="解析出的表格">
            <li v-for="item in status.result.tables" :key="item.index">
              <button class="text-button table-title" :disabled="!!pending" @click="load(item)">
                {{ item.caption || `表格 ${item.index}` }}
              </button>
              <button v-for="page in item.pages" :key="page" class="button compact secondary"
                @click="emit('openPage', page)">原文第 {{ page }} 页</button>
            </li>
          </ul>
        </template>
        <section v-if="selected" class="table-preview" aria-label="表格预览">
          <p class="notice">解析可能合并相邻行。引用数值前请打开原页核对行列和表头。</p>
          <details v-if="selected.native_text.length" :key="selected.item.index">
            <summary>原生文字对照</summary>
            <div v-for="(part, i) in selected.native_text" :key="i" class="native-lines">
              <strong>第 {{ part.page_no }} 页</strong>
              <pre>{{ part.text }}</pre>
            </div>
          </details>
          <div v-if="displayRows" class="table-scroll" tabindex="0" aria-label="表格内容">
            <table>
              <caption>{{ selected.item.caption || `表格 ${selected.item.index}` }}</caption>
              <tbody>
                <tr v-for="(row, i) in displayRows" :key="i">
                  <component :is="cell.header ? 'th' : 'td'" v-for="(cell, j) in row" :key="j"
                    :rowspan="cell.spanRows" :colspan="cell.spanCols">{{ cell.text }}</component>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-else class="muted">表格过大，可在导出的 JSON 中查看全部单元格。</p>
          <div class="control-actions">
            <button v-for="page in selected.item.pages" :key="page" class="button compact secondary"
              @click="emit('openPage', page)">原文第 {{ page }} 页</button>
          </div>
        </section>
      </template>
      <template v-else-if="status?.available">
        <button class="button compact secondary parse-button" :disabled="!!pending" @click="load('parse')">在本机解析</button>
      </template>
      <p v-else-if="status" class="muted">本机尚未配置 Docling 和模型权重。</p>
      <button v-else-if="!pending && !error" type="button" class="text-button" @click="load('read')">读取结构化结果</button>
    </div>
  </details>
</template>

<style scoped>
.pdf-structure summary { cursor: pointer; }
.structure-content, .structure-tables, .table-preview { display: grid; gap: 8px; }
.structure-content { padding-top: 10px; }
.parse-button { justify-self: start; }
.structure-search { display: flex; gap: 8px; }
.structure-search input { min-width: 0; flex: 1; }
.structure-tables { padding: 0; max-height: 15rem; overflow: auto; list-style: none; }
.structure-tables li { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 6px 0; }
.table-title { text-align: left; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
.table-scroll { max-height: 24rem; overflow: auto; }
.native-lines pre { overflow: auto; max-height: 16rem; white-space: pre; margin: 6px 0; }
table { border-collapse: collapse; width: 100%; }
caption { text-align: left; margin-bottom: 6px; }
th, td { border: 1px solid var(--line); padding: 5px 8px; }
th { background: var(--tint); }
</style>
