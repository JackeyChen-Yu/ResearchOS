import type { JobState, Mode, TraceEvent } from './api'

export const example = '比较方法甲和方法乙。请检查实验条件是否一致，并说明有依据的结论。'
export const modes: { id: Mode; title: string; hint: string }[] = [
  { id: 'offline', title: '离线语料', hint: '使用本地合成材料与规则，适合演示和复现。' },
  { id: 'papers', title: '论文检索', hint: '查询 OpenAlex 或 arXiv，返回论文和可定位摘要。' },
  { id: 'live', title: '模型研究', hint: '使用配置的模型规划、补检和写作，可能产生费用。' },
]
export const labels: Record<string, string> = {
  queued: '排队中', running: '研究中', completed: '已完成', partial: '部分完成',
  insufficient_evidence: '证据不足', awaiting_approval: '等待审批', incomplete: '可恢复',
  failed: '执行失败', empty: '无命中', skipped: '已跳过', pending: '待执行',
  evidence_sufficient: '证据充分', no_new_strategy: '没有新的补检策略',
  round_limit: '达到轮次上限', tool_budget: '达到检索上限', time_budget: '达到时限',
  cancelled: '已取消', approval_denied: '已拒绝补检', supplement_disabled: '已关闭补检',
  dependency_incomplete: '依赖任务未完成', equivalent_query: '已执行等价查询',
}
export const eventLabels: Record<string, string> = {
  run_started: '运行开始', plan_created: '计划更新', worker_started: '任务开始',
  wave_dispatched: '派发任务', worker_merged: '任务结果', worker_finished: '任务结束',
  tool_finished: '检索结果', evidence_reviewed: '证据审查', route_selected: '路线决定',
  approval_requested: '请求审批', approval_resolved: '审批结果', report_drafted: '形成草稿',
  citations_checked: '引用核验', artifacts_saved: '报告已保存', tool_fallback: '检索回退',
  tool_retry: '检索重试', run_resumed: '恢复运行', run_failed: '运行失败',
  model_output_rejected: '模型输出修复', semantic_reviewed: '语义复核',
}
export const significant = new Set(Object.keys(eventLabels))
export const label = (value: string): string => labels[value] ?? value
export function modeLabel(mode: string): string {
  return modes.find(item => item.id === mode)?.title ?? mode
}
export function isActive(status?: JobState): boolean {
  return status === 'queued' || status === 'running'
}
export function mergeEvents(existing: TraceEvent[], incoming: TraceEvent): TraceEvent[] {
  if (existing.some(item => item.event_id === incoming.event_id)) return existing
  return [...existing, incoming].sort((left, right) => left.event_id - right.event_id)
}
export function safeSourceUrl(value: string): string | undefined {
  try {
    const url = new URL(value)
    if (url.protocol === 'https:' && !url.username && !url.password &&
        url.hostname !== 'fixtures.researchos.invalid') return url.href
  } catch { /* URLs are displayed as text when they are unusable. */ }
}
export function fmtNumber(value: string | number | null | undefined, percentage = false): string {
  if (value == null || value === 'N/A' || !Number.isFinite(Number(value))) return 'N/A'
  const number = Number(value)
  return percentage ? `${(number * 100).toLocaleString('zh-CN', { maximumFractionDigits: 1 })}%`
    : number.toLocaleString('zh-CN', { maximumFractionDigits: 4 })
}
