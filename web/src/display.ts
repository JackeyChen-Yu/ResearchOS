import type { JobListItem, JobState, TraceEvent } from './api'

const labels: Record<string, string> = {
  queued: '排队中', running: '研究中', completed: '已完成', partial: '部分完成',
  insufficient_evidence: '证据不足', awaiting_approval: '等待审批', incomplete: '可恢复',
  failed: '执行失败', empty: '无命中', skipped: '已跳过', pending: '待执行',
  evidence_sufficient: '证据充分', no_new_strategy: '没有新的补检策略',
  model_budget: '剩余模型额度不足以继续研究', token_budget: '剩余 Token 预算不足',
  unresolved_requirements: '部分研究条件仍待核对',
  context_budget: '单次输入超过上下文预算',
  review_failed: '证据审查未能完成', supplement: '继续补检',
  writer_failed: '报告写作未能完成',
  replay_mismatch: '恢复时的请求与原记录不一致，已阻止重复发送',
  planner_unconfirmed: '规划请求结果未确认，已停止后续调用',
  researcher_unconfirmed: '检索工具选择请求结果未确认，已停止后续模型调用',
  blocked_by_unconfirmed: '其他任务的工具选择结果未确认，未发送本次请求',
  researcher_retry_blocked: '其他任务的工具选择结果未确认，未发送后续重试',
  critic_unconfirmed: '证据审查请求结果未确认，已停止后续调用',
  verify_unconfirmed: '核验请求结果未确认，已停止自动重写与重验',
  unknown_operation: '请求结果未确认', ok: '请求成功', connection_error: '连接失败',
  invalid_envelope: '响应格式异常', incomplete_output: '输出不完整', response_limit: '响应超限',
  approve: '已批准补检', deny: '已拒绝补检',
  incomplete_comparison: '缺少可核验的跨论文对照',
  round_limit: '达到轮次上限', tool_budget: '达到检索上限', time_budget: '达到时限',
  cancelled: '已取消', approval_denied: '已拒绝补检', supplement_disabled: '已关闭补检',
  dependency_incomplete: '依赖任务未完成', equivalent_query: '已执行等价查询',
}
export const eventLabels: Record<string, string> = {
  run_started: '运行开始', plan_created: '计划更新', worker_started: '任务开始',
  planner_unconfirmed: '规划请求未确认',
  researcher_unconfirmed: '检索工具选择请求未确认',
  critic_unconfirmed: '证据审查请求未确认',
  wave_dispatched: '派发任务', worker_merged: '任务结果', worker_finished: '任务结束',
  supplement_result: '补检结果', task_skipped: '跳过任务', repair_skipped: '未重写报告',
  tool_finished: '检索结果', evidence_reviewed: '证据审查', route_selected: '路线决定',
  approval_requested: '请求审批', approval_resolved: '审批结果', report_drafted: '形成草稿',
  citations_checked: '引用核验', artifacts_saved: '报告已保存', tool_fallback: '检索回退',
  tool_retry: '检索重试', run_resumed: '恢复运行', run_failed: '运行失败',
  model_output_rejected: '模型输出修复', semantic_reviewed: '语义复核',
  model_output_normalized: '已校正审查格式',
  model_retry: '模型重试', model_finished: '模型请求结果', semantic_review_unavailable: '语义核验未完成',
  pdf_index_ready: '全文索引就绪',
  pdf_context_selected: '筛选原文上下文',
  paper_study_started: '开始准备全文', paper_study_resolving: '确认论文标识',
  paper_study_matched: '匹配论文', paper_study_fetching: '获取原文',
  paper_study_local: '复用本机 PDF', paper_study_downloaded: '开放全文就绪',
  paper_study_duplicate: '合并重复论文', paper_study_missing: '缺少可用全文',
  paper_study_continued: '继续原研究',
  study_action_selected: '调整研究行动',
  study_revision_rejected: '保留已核验的上一版',
  study_coverage_checked: '核对研究问题覆盖',
  study_percent_gap: '核对百分数与百分点差值',
  study_row_condition_gap: '核对表格上级条件',
  study_dimensions_added: '补齐对比项',
}
export const significant = new Set(Object.keys(eventLabels))
export const label = (value: string): string => labels[value] ?? value
export function modeLabel(mode: string): string {
  return ({ live: '模型研究', papers: '论文检索', offline: '本地记录' } as Record<string, string>)[mode] ?? mode
}
// A recoverable, failed or pending job can still have an older report. Keep
// the action the user needs (resume, approve, stop or diagnose) in front.
export function opensReport(run: Pick<JobListItem, 'status' | 'report_ready'>) {
  return run.report_ready && ['completed', 'partial', 'insufficient_evidence'].includes(run.status)
}

export function isActive(status?: JobState): boolean {
  return status === 'queued' || status === 'running'
}
export function mergeEvents(existing: TraceEvent[], incoming: TraceEvent): TraceEvent[] {
  if (existing.some(item => item.event_id === incoming.event_id)) return existing
  return [...existing, incoming].sort((left, right) => left.event_id - right.event_id)
}
export function safeSourceUrl(value: string | null): string | undefined {
  if (!value) return
  try {
    const url = new URL(value)
    if (url.protocol === 'https:' && !url.username && !url.password &&
        url.hostname !== 'fixtures.researchos.invalid') return url.href
  } catch { /* URLs are displayed as text when they are unusable. */ }
}
