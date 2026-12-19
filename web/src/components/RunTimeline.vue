<script setup lang="ts">
import { computed } from 'vue'
import { Activity, GitBranch, Layers3, Workflow } from 'lucide-vue-next'
import type { Run, TraceEvent } from '../api'
import { eventLabels, isActive, label, significant } from '../display'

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
const clock = (time: string) => new Date(time).toLocaleTimeString('zh-CN', {
  hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit',
})
</script>

<template>
  <section class="card monitor" aria-label="研究进度">
    <div class="card-header">
      <div class="card-icon"><Activity :size="19" /></div>
      <div class="heading-content"><h2>研究进度</h2><p>{{ run ? '任务、决策与可追溯事件' : '查看任务派发和补检决策' }}</p></div>
      <span v-if="run" class="status" :class="`status-${run.status}`"><i></i>{{ label(run.status) }}</span>
    </div>
    <ol v-if="run" class="stage-flow" aria-label="流程阶段">
      <li v-for="(name, index) in ['规划', '检索', '审查', '报告']" :key="name" :class="{ reached: index <= stage, current: stage === index }">
        <span>{{ index + 1 }}</span>{{ name }}
      </li>
    </ol>
    <div v-if="run?.remaining" class="run-budget">
      <span>已用检索 <strong>{{ run.usage.local_tool_calls + run.usage.external_tool_calls }}</strong></span>
      <span>剩余检索 <strong>{{ run.remaining.tools }}</strong></span>
      <span v-if="run.mode === 'live'">剩余模型 <strong>{{ run.remaining.models }}</strong></span>
    </div>
    <div v-if="run?.stop_reason" class="stop-note">停止原因 · {{ label(run.stop_reason) }}</div>
    <div v-if="run?.gap" class="gap-note"><GitBranch :size="17" /><div><b>证据缺口</b><p>{{ run.gap.description }}</p></div></div>
    <div v-if="plan" class="plan-region">
      <h3><Layers3 :size="16" /> 计划 {{ plan.version }}</h3>
      <ul>
        <li v-for="task in plan.tasks" :key="task.id">
          <div><strong>{{ task.objective }}</strong><small v-if="task.depends_on.length">依赖 {{ task.depends_on.join('、') }}</small></div>
          <span class="tag">{{ label(run?.tasks[task.id]?.status ?? 'pending') }}</span>
        </li>
      </ul>
    </div>
    <div class="timeline-content">
      <div v-if="timeline.length" class="timeline-title">
        <h3>事件记录</h3><span v-if="isActive(run?.status)" class="muted">{{ connected ? '事件流已连接' : '连接中' }}</span>
      </div>
      <ol v-if="timeline.length" class="timeline" aria-label="事件记录">
        <li v-for="event in timeline" :key="event.event_id">
          <span class="event-dot"></span>
          <div class="event-body">
            <div><strong>{{ eventLabels[event.event_type] }}</strong><time :datetime="event.timestamp">{{ clock(event.timestamp) }}</time></div>
            <p>{{ event.public_summary }}</p>
            <small v-if="event.details.task_ids?.length">{{ event.details.task_ids.join(' · ') }}</small>
          </div>
        </li>
      </ol>
      <div v-else class="empty-state">
        <Workflow :size="27" />
        <p>{{ run ? '正在等待首个运行事件…' : '发起研究后，事件会显示在这里。' }}</p>
      </div>
    </div>
  </section>
</template>
