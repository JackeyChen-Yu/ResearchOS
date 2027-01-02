<script setup lang="ts">
import { computed } from 'vue'
import { attemptRows, type ModelAudit } from '../modelAudit'

const props = defineProps<{ audit?: ModelAudit | null }>()
const rows = computed(() => attemptRows(props.audit?.attempts ?? []))
</script>

<template>
  <details v-if="audit && (rows.length || audit.status === 'conflict')" class="attempts">
    <summary>模型请求明细
      <span :class="audit.status">{{ audit.status === 'matched' ? '本机记录一致' :
        audit.status === 'conflict' ? '记录有冲突' : '记录不完整' }}</span>
    </summary>
    <p v-if="audit.status === 'conflict'" class="caution" role="status">
      请求账本与事件或导出用量不一致。下方按账本列出，请核对服务商账单。
    </p>
    <p class="muted">按事件顺序列出新增请求。缺少对应事件的记录列在末尾。单次耗时可能重叠。</p>
    <div v-if="rows.length" class="legend"><i />输入 Token<i />输出 Token</div>
    <ol aria-label="逐次模型请求">
      <li v-for="(row, index) of rows" :key="index">
        <div class="role"><strong>{{ row.role }}</strong>
          <span v-if="row.event != null">事件 {{ row.event }}</span>
        </div>
        <div>
          <div v-if="row.total != null" class="scale" aria-hidden="true">
            <i :style="{ width: row.inputWidth + '%' }" /><i :style="{ width: row.outputWidth + '%' }" />
          </div>
          <span v-if="row.total == null">Token 未知</span>
          <span v-else>输入 {{ row.input }} · 输出 {{ row.output }}</span>
        </div>
        <div class="outcome"><span :class="{ caution: row.warning }">{{ row.outcome }}</span>
          <span>{{ row.time }}</span>
        </div>
      </li>
    </ol>
  </details>
</template>

<style scoped>
.attempts {
  padding: 10px 12px; background: var(--field); border-radius: 9px;
  font-variant-numeric: tabular-nums; container-type: inline-size;
}
summary { cursor: pointer; font-weight: 620; font-size: 13px; }
summary span { display: inline-block; font-size: 11px; font-weight: 500; margin-left: 7px; color: var(--muted); }
.matched { color: var(--success); }
.conflict, .caution { color: var(--warning); }
p { margin-top: 8px; }
.legend { display: flex; align-items: center; gap: 5px; margin: 10px 0 3px; color: var(--muted); }
.legend i { width: 8px; height: 8px; border-radius: 3px; }
.legend i + i { margin-left: 10px; }
ol { list-style: none; padding: 0; margin: 0; color: var(--muted); }
li { display: grid; gap: 10px; align-items: center; padding: 9px 0; grid-template-columns: 64px minmax(0, 1fr) 76px; }
li + li { border-top: 1px solid var(--edge); }
.role, .outcome { display: grid; gap: 2px; }
strong { color: var(--text); }
.outcome { text-align: right; }
.scale { background: var(--edge); display: flex; height: 6px; border-radius: 4px; overflow: hidden; margin-bottom: 5px; }
i { background: var(--accent); }
i + i { background: #7eabfa; }
@container (max-width: 330px) {
  li { grid-template-columns: 1fr auto; gap: 7px; }
  .role, .outcome { display: flex; gap: 6px; flex-wrap: wrap; }
  li > :nth-child(2) { grid-area: 2 / 1 / 3 / -1; }
}
</style>
