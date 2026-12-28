<script setup lang="ts">
import { computed } from 'vue'
import { Activity, GitBranch, Layers3, Workflow } from 'lucide-vue-next'
import type { Run, TraceEvent } from '../api'
import { eventLabels, isActive, label, significant } from '../display'
import RunUsage from './RunUsage.vue'

const props = defineProps<{ run: Run | null; events: TraceEvent[]; connected: boolean }>()
const timeline = computed(() => props.events.filter(item => significant.has(item.event_type)).slice(-24).reverse())
const stage = computed(() => {
  if (props.run?.report_ready) return 4
  if (!props.events.length) return 0
  for (let index = props.events.length - 1; index >= 0; index--) {
    const node = props.events[index].node
    if (node === 'writer' || node === 'verify' || node === 'publish') return 3
    if (node === 'critic' || node === 'approval') return 2
    if (node === 'researcher' || node === 'scheduler' || node === 'merge') return 1
    if (node === 'planner') return 0
  }
  return 0
})
const plan = computed(() => props.run?.plans.at(-1))
const searchScope = computed(() => {
  const run = props.run
  if (run?.library_count) return `本机全文 · ${run.library_count} 篇 PDF`
  if (!run?.paper_sources?.length) return ''
  const pieces: string[] = run.paper_sources.map(source => source === 'search_arxiv' ? 'arXiv' : 'OpenAlex')
  if (run.publication_dates) pieces.push(run.publication_dates.join(' 至 '))
  else if (run.publication_years) pieces.push(run.publication_years.join('–') + ' 年')
  if (run.research_date) pieces.push('基准日 ' + run.research_date)
  if (run.paper_sort === 'citations') pieces.push('OpenAlex 引用次数排序')
  if (run.paper_sort === 'recent') pieces.push('按发表日期排序')
  return pieces.join(' · ')
})
const clock = (time: string) => new Date(time).toLocaleTimeString('zh-CN', {
  hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit',
})
const paperTitles = (ids?: string[]) => ids?.flatMap(id => props.run?.study_source_titles?.[id] ?? []).join(' · ')
</script>

<template>
  <section class="card monitor" aria-label="研究进度">
    <div class="card-header">
      <div class="card-icon"><Activity :size="19" /></div>
      <div class="heading-content"><h2>研究进度</h2><p v-if="run?.model">{{ run.model }}</p></div>
      <span v-if="run" class="status" :class="`status-${run.status}`"><i></i>{{ label(run.status) }}</span>
    </div>
    <ol v-if="run" class="stage-flow" aria-label="流程阶段">
      <li v-for="(name, index) in ['规划', '检索', '审查', '报告']" :key="name" :class="{ reached: index <= stage, current: stage === index }">
        <span>{{ index + 1 }}</span>{{ name }}
      </li>
    </ol>
    <RunUsage v-if="run" :run="run" />
    <div v-if="searchScope" class="stop-note">{{ searchScope }}</div>
    <div v-if="run?.stop_reason" class="stop-note">停止原因 · {{ label(run.stop_reason) }}</div>
    <details v-if="run?.gap" class="gap-note"><summary><GitBranch :size="17" /> 证据缺口</summary><p>{{ run.gap.description }}</p></details>
    <slot />
    <details v-if="plan" class="plan-region">
      <summary><Layers3 :size="16" /> 第 {{ plan.version }} 轮检索计划</summary>
      <ul>
        <li v-for="task in plan.tasks" :key="task.id">
          <div><strong>{{ task.objective }}</strong><small v-if="task.depends_on.length">依赖 {{ task.depends_on.join('、') }}</small></div>
          <span class="tag">{{ label(run?.tasks[task.id]?.status ?? 'pending') }}</span>
        </li>
      </ul>
    </details>
    <div class="timeline-content">
      <div v-if="timeline.length" class="timeline-title">
        <h3>事件记录</h3><span v-if="isActive(run?.status)" class="muted">{{ connected ? '事件流已连接' : '连接中' }}</span>
      </div>
      <ol v-if="timeline.length" class="timeline" aria-label="事件记录">
        <li v-for="event in timeline" :key="event.event_id">
          <span class="event-dot"></span>
          <div class="event-body">
            <div><strong>{{ eventLabels[event.event_type] }}</strong><time :datetime="event.timestamp">{{ clock(event.timestamp) }}</time></div>
            <p>{{ label(event.public_summary) }}</p>
            <small v-if="paperTitles(event.details?.library_ids)">{{ paperTitles(event.details?.library_ids) }}</small>
            <small v-if="event.details?.task_ids?.length">{{ event.details.task_ids.join(' · ') }}</small>
          </div>
        </li>
      </ol>
      <div v-else class="empty-state">
        <Workflow :size="27" />
        <p>{{ !run ? '正在读取研究进度…' : isActive(run.status) ? '正在等待首个运行事件…' : '暂无可显示的事件记录。' }}</p>
      </div>
    </div>
  </section>
</template>
