<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { BarChart3, Database, RotateCw } from 'lucide-vue-next'
import { api, type Archive, type Evaluation } from '../api'
import { fmtNumber } from '../display'

const archives = ref<Archive[]>([])
const current = ref<Evaluation | null>(null)
const selected = ref('')
const error = ref('')
const loading = ref(false)
let order = 0
const titles: Record<string, string> = { frozen: '冻结候选集', dev: '开发集', memory: '记忆专项', smoke: '机制验收', connectivity: '联网探测' }
const candidates = computed(() => {
  const names = new Set(['Task Success Rate', 'Memory Policy Compliance', 'Mechanism Pass Rate'])
  return (current.value?.metrics ?? []).filter(row => names.has(row.name))
})
const failures = computed(() => (current.value?.records ?? []).filter(row =>
  row.success === false || row.passed === false || row.status === 'failed',
))
const title = (item: string) => titles[item] ?? item
const barWidth = (value: string) => value === 'N/A' ? '0%' : `${Math.min(100, Number(value) * 100)}%`

async function load(id: string) {
  if (!id) return
  const ticket = ++order
  loading.value = true
  error.value = ''
  try {
    const data = await api<Evaluation>(`/api/evaluations/${encodeURIComponent(id)}`)
    if (ticket === order) current.value = data
  } catch (reason) {
    if (ticket === order) error.value = (reason as Error).message
  } finally {
    if (ticket === order) loading.value = false
  }
}
async function refresh() {
  error.value = ''
  try {
    archives.value = await api<Archive[]>('/api/evaluations')
    if (!archives.value.some(item => item.id === selected.value)) {
      selected.value = (archives.value.find(item => item.suite === 'frozen') ?? archives.value[0])?.id ?? ''
    }
    await load(selected.value)
  } catch (reason) { error.value = (reason as Error).message }
}
onMounted(refresh)
</script>

<template>
  <section class="card evaluations" aria-label="评测归档">
    <div class="card-header">
      <div class="card-icon"><BarChart3 :size="19" /></div>
      <div class="heading-content"><h2>评测归档</h2><p>查看实际运行的对照、失败案例和用量</p></div>
      <button class="icon-button" aria-label="刷新评测" @click="refresh"><RotateCw :size="18" /></button>
    </div>
    <p v-if="error" class="notice danger" role="alert">{{ error }}</p>
    <div class="archive-selection" v-if="archives.length">
      <label for="archive-select">选择归档</label>
      <select id="archive-select" v-model="selected" @change="load(selected)">
        <option v-for="item in archives" :key="item.id" :value="item.id">{{ title(item.suite) }} · {{ item.bundled ? '随应用附带' : item.id }}</option>
      </select>
    </div>
    <div v-if="current" class="evaluation-content" :aria-busy="loading">
      <div class="tag-row">
        <span class="tag">{{ current.manifest.mode }}</span>
        <span v-if="current.manifest.dataset" class="tag">{{ current.manifest.dataset.version }}</span>
        <span v-if="current.manifest.label_statuses?.includes('draft')" class="tag amber">合成语料 · 草案评分</span>
      </div>
      <dl class="stat-grid">
        <div><dt>题目组</dt><dd>{{ current.manifest.tasks ?? current.manifest.cases ?? 'N/A' }}</dd></div>
        <div><dt>实际尝试</dt><dd>{{ current.manifest.attempts ?? current.manifest.cases ?? 'N/A' }}</dd></div>
        <div><dt>人工复核</dt><dd>{{ current.manifest.human_reviews ?? 'N/A' }}</dd></div>
      </dl>
      <div v-if="candidates.length" class="bar-chart" aria-label="方案成功率">
        <div v-for="row in candidates" :key="row.strategy" class="bar-row">
          <b>{{ row.strategy }}</b>
          <div class="bar-track"><div class="bar-fill" :style="{ width: barWidth(row.value) }"></div></div>
          <span>{{ fmtNumber(row.value, true) }}</span>
          <small v-if="row.denominator !== 'N/A'">{{ row.numerator }}/{{ row.denominator }}</small>
        </div>
      </div>
      <h3>实际延迟与费用</h3>
      <div class="table-wrap">
        <table>
          <thead><tr><th>方案</th><th>指标</th><th>值</th></tr></thead>
          <tbody>
            <tr v-for="row in current.metrics.filter(row => ['P50 Seconds', 'P95 Seconds', 'Known Cost', 'Model Requests', 'Missing Abstracts'].includes(row.name))" :key="row.strategy + row.name">
              <td>{{ row.strategy }}</td><td>{{ row.name }}</td><td>{{ fmtNumber(row.value) }}</td>
            </tr>
          </tbody>
        </table>
      </div>
      <h3>失败案例 <span class="tag">{{ failures.length }}</span></h3>
      <p v-if="!failures.length" class="muted">本次归档没有失败案例。</p>
      <ul v-else class="failure-list">
        <li v-for="(item, index) in failures.slice(0, 15)" :key="index">
          <strong>{{ item.task_id || item.id || item.case }}</strong>
          <span class="tag">{{ item.strategy ?? '机制' }}</span>
          <span>{{ item.failures?.join('、') || item.status }}</span>
        </li>
      </ul>
    </div>
    <div v-else-if="!loading && !archives.length" class="empty-state">
      <Database :size="25" /><p>没有找到已归档的评测。</p>
    </div>
  </section>
</template>
