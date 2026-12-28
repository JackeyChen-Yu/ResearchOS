<script setup lang="ts">
import { computed } from 'vue'
import { TriangleAlert } from 'lucide-vue-next'
import type { Run } from '../api'
import { count, runUsage } from '../runUsage'
import ModelAttempts from './ModelAttempts.vue'

const props = defineProps<{ run: Run; report?: boolean }>()
const usage = computed(() => runUsage(props.run))
</script>

<template>
  <div v-if="!report || run.mode === 'live' || usage.warning" class="usage" :class="{ 'report-usage': report }">
    <div v-if="report && run.mode === 'live'" class="run-budget" role="group" aria-label="本次实际用量">
      <span>模型请求 <strong>{{ usage.models ?? '未知' }}</strong></span>
      <span>检索与获取 <strong>{{ usage.tools ?? '未知' }}</strong></span>
      <span>Token 合计 <strong>{{ usage.tokens ?? '未知' }}</strong></span>
    </div>
    <div v-if="!report" class="run-budget" role="group" aria-label="研究用量">
      <span v-if="run.remaining">轮次 <strong>{{ run.plans.length }} / {{ run.remaining.rounds }}</strong></span>
      <span v-if="run.mode !== 'offline' && run.source_count">已找到 <strong>{{ run.source_count }}</strong> 条来源</span>
      <span>已用检索 <strong>{{ usage.tools ?? '未知' }}</strong></span>
      <span>剩余检索 <strong>{{ count(run.remaining?.tools) ?? '未知' }}</strong></span>
      <template v-if="run.mode === 'live'">
        <span>模型请求 <strong>{{ usage.models ?? '未知' }}</strong></span>
        <span>剩余模型请求 <strong>{{ count(run.remaining?.models) ?? '未知' }}</strong></span>
        <span>Token 合计 <strong>{{ usage.tokens ?? '未知' }}</strong></span>
        <span>费用未知</span>
      </template>
    </div>
    <template v-if="!report">
      <p v-if="run.mode === 'live'" class="muted">模型请求数包含重试、暂未完成和结果未确认的请求。实际费用以服务商账单为准。</p>
      <p v-if="usage.shared" class="muted">共享抵扣 · {{ usage.shared }}，已占用额度，不产生新增费用。</p>
      <p v-if="usage.waiting" class="waiting" role="status">{{ usage.waiting }}</p>
    </template>
    <div v-if="usage.warning" class="usage-warning" role="status">
      <TriangleAlert :size="15" aria-hidden="true" />
      <p>{{ usage.warning }}<template v-if="run.mode === 'live'">可能已计费，请核对服务商账单。</template></p>
    </div>
    <ModelAttempts v-if="!report && run.mode === 'live'" :audit="run.model_audit" />
  </div>
</template>

<style scoped>
.usage { padding: 12px 20px; display: grid; gap: 6px; overflow-wrap: anywhere; font-size: 12px; }
.report-usage { padding: 0; }
.run-budget { padding: 0; font-variant-numeric: tabular-nums; }
.run-budget span { white-space: nowrap; }
.waiting { color: var(--accent); }
.usage-warning { display: flex; gap: 7px; padding: 9px 11px; border-radius: 8px; color: var(--warning); background: var(--warning-bg); }
.usage-warning svg { flex: none; margin-top: 2px; }
@media (max-width: 700px) {
  .usage:not(.report-usage) { padding-inline: 15px; }
}
</style>
