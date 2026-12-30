<script setup lang="ts">
import { ArrowLeftRight, CircleStop, X } from 'lucide-vue-next'
import { computed, onUnmounted, ref, shallowRef, watch } from 'vue'
import { ApiError, post, type FullTextResult, type PdfLocation, type RetrievalMode } from '../api'
import { compareSearch, methodNames, type ComparedHit } from '../searchComparison'
import { displayTitle } from '../libraryIdentity'

const props = defineProps<{
  base: FullTextResult; method: RetrievalMode; modes: RetrievalMode[]; query: string
  versions: Record<string, string | null>; ids: string[]
}>()
const emit = defineEmits<{ preview: [hit: PdfLocation]; stale: [] }>()
const opened = ref(false)
const methods = computed(() => props.modes.filter(item => item !== props.method))
const available = computed(() => Boolean(props.base.ranking && methods.value.length &&
  props.modes.includes(props.method) && Object.values(props.versions).every(Boolean)))
const choose = () => methods.value.includes('rrf') ? 'rrf' : methods.value.includes('rerank') ? 'rerank' : methods.value[0]
const alternative = ref<RetrievalMode>(choose())
const pending = shallowRef<AbortController>()
const comparison = shallowRef<ReturnType<typeof compareSearch>>()
const error = ref('')
const filter = ref<'all' | 'entered' | 'left' | 'common'>('all')
const filtered = computed(() => (comparison.value?.rows || []).filter(r =>
  filter.value === 'all' || (filter.value === 'common' ? r.base && r.alternative : r.change === filter.value)))
const signature = computed(() => JSON.stringify([props.method, props.query, props.ids.map(id => [id, props.versions[id]])]))
function reset() {
  pending.value?.abort()
  pending.value = comparison.value = undefined
  error.value = ''
  filter.value = 'all'
}
function close() {
  reset()
  opened.value = false
}
watch([() => props.base, signature], close)
watch(available, value => { if (!value) close() })
watch(methods, current => {
  if (!current.includes(alternative.value)) {
    close()
    alternative.value = choose()
  }
})
watch(alternative, reset)
onUnmounted(reset)

async function run() {
  if (pending.value || !opened.value || !available.value || !methods.value.includes(alternative.value)) return
  reset()
  const controller = new AbortController()
  pending.value = controller
  const base = props.base
  const mode = alternative.value
  const selection = signature.value
  const active = () => controller === pending.value && selection === signature.value &&
    base === props.base && mode === alternative.value && methods.value.includes(mode)
  try {
    const other = await post<FullTextResult>('/api/library/search', {
      paper_ids: props.ids, pdf_versions: props.versions, query: props.query,
      retrieval: mode === 'baseline' ? undefined : mode, limit: base.ranking!.limit,
    }, controller.signal)
    if (!active()) return
    const result = compareSearch(base, other, props.method, mode, props.versions)
    if (!result) {
      emit('stale')
      return
    }
    comparison.value = result
  } catch (reason) {
    if (!active()) return
    if (!(reason instanceof ApiError) || [0, 404, 409].includes(reason.status)) emit('stale')
    else error.value = reason.message
  } finally {
    if (pending.value === controller) pending.value = undefined
  }
}
function position(row: ComparedHit) {
  if (row.change === 'entered') return '新增 · 第 ' + row.alternative
  if (row.change === 'left') return '移出 · 原第 ' + row.base
  if (row.change === 'stayed') return '仍在第 ' + row.base
  return '第 ' + row.base + ' → ' + row.alternative
}
</script>

<template>
  <button v-if="available && !opened" type="button" class="text-button opener" @click="opened = true">
    <ArrowLeftRight :size="15" />对照另一种检索方式
  </button>
  <section v-if="available && opened" aria-label="本机检索对照" class="compare">
    <header><h3>本机检索对照</h3><button type="button" class="icon-button" aria-label="关闭对照" @click="close"><X :size="16" /></button></header>
    <div class="controls">
      <strong>{{ methodNames[method] }}</strong>
      <span class="muted">对比</span>
      <select v-model="alternative" aria-label="对照方式">
        <option v-for="m in methods" :value="m" :key="m">{{ methodNames[m] }}</option>
      </select>
      <button v-if="pending" type="button" class="button secondary" @click="reset"><CircleStop :size="14" />取消对照</button>
      <button v-else-if="!comparison" type="button" class="button secondary" @click="run">对照查找</button>
    </div>
    <p v-if="pending" role="status" class="muted">正在同一组 PDF 中查找…</p>
    <p v-else-if="error" class="danger" role="alert">{{ error }}</p>
    <template v-else-if="comparison">
      <p role="status">共同 {{ comparison.shared }} 段<span v-if="comparison.moved">，其中 {{ comparison.moved }} 段名次变化</span>。新增 {{ comparison.entered }} 段<span v-if="comparison.entered">，涉及 {{ comparison.newPages }} 个此前未展示的页面</span>。移出 {{ comparison.left }} 段。</p>
      <p class="muted">仅比较两次实际返回的片段，名次按展示顺序计算。片段变化不能直接说明证据是否更充分。</p>
      <div v-if="comparison.rows.length" role="group" aria-label="筛选对照片段" class="pills">
        <button v-for="item in (['all','entered','left','common'] as const)" :key="item" type="button" :aria-pressed="filter === item" @click="filter = item">
          {{ { all: '全部', entered: '新增', left: '移出', common: '共同' }[item] }}
        </button>
      </div>
      <p v-if="!comparison.rows.length" class="muted">两种方式均未返回片段。</p>
      <p v-else-if="!filtered.length" class="muted">这组没有片段。</p>
      <button v-for="row in filtered" :key="row.key" class="passage" type="button" @click="emit('preview', row.hit)">
        <span class="head"><strong>{{ displayTitle(row.hit.title) }} · 第 {{ row.hit.page }} 页</strong>
          <span class="position" :class="row.change">{{ position(row) }}</span></span>
        <span class="excerpt">{{ row.hit.excerpt }}</span>
      </button>
    </template>
    <p v-else class="muted">保留本次结果，只追加一次本机查找。不会改变全文研究设置，关闭后清除对照。</p>
  </section>
  <slot v-if="!comparison" />
</template>

<style scoped>
.opener { display: inline-flex; align-items: center; gap: 6px; justify-self: start; font-size: 13px; }
.compare { padding: 14px; border: 1px solid var(--line); border-radius: 14px; display: grid; grid-template-columns: minmax(0, 1fr); gap: 10px; font-size: 13px; }
h3 { margin: 0; font-size: 14px; }
header, .head, .controls, .pills { display: flex; align-items: center; flex-wrap: wrap; gap: 7px; }
header, .head { justify-content: space-between; }
.controls select { max-width: 100%; width: auto; min-height: 32px; font-size: 13px; }
.controls .button { min-height: 32px; font-size: 13px; }
p { line-height: 1.6; overflow-wrap: anywhere; }
.pills { gap: 4px; }
.pills button { padding: 6px 10px; border: 1px solid transparent; background: var(--field); font-size: 12px; border-radius: 8px; }
.pills button[aria-pressed=true] { color: var(--accent); background: var(--tint); border-color: currentColor; }
.passage { background: transparent; border: 0; border-top: 1px solid var(--line); text-align: left; padding: 11px 0 0; font-size: 13px; overflow-wrap: anywhere; }
.head strong { color: var(--accent); min-width: 0; flex: 1 1 130px; }
.passage:hover strong { text-decoration: underline; }
.position { font-variant-numeric: tabular-nums; font-size: 12px; background: var(--field); color: var(--muted); border-radius: 6px; padding: 3px 6px; }
.position.entered, .position.moved { background: var(--tint); color: var(--accent); }
.excerpt { margin-top: 5px; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; line-height: 1.6; overflow: hidden; }
</style>
