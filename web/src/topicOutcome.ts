import type { Report, Run, TraceEvent } from './api'

const causes = new Map([
  ['timeout', '检索超时'], ['http_429', '来源限流（429）'], ['connection_error', '连接失败'],
  ['provider_disabled', '来源已停用'], ['unknown_operation', '请求结果未确认'],
  ['time_budget', '达到时限'], ['cancelled', '已取消'],
])

export function topicOutcome(run: Run | null | undefined, events: TraceEvent[], report?: Report) {
  if (!run?.topic_study || run.mode !== 'live' || !run.report_ready || run.status !== 'insufficient_evidence') return
  if (report && (report.mode !== run.mode || report.question !== run.question ||
      report.status !== run.status || report.references.length)) return

  // A report can be insufficient even after retrieving abstracts, e.g. when
  // citation checks failed. Limit these notices to actual retrieval outcomes.
  const tasks = Object.values(run.tasks)
  if (tasks.some(row => row.evidence_ids?.length || row.status === 'completed')) return
  const metadata = !!(report?.leads?.length || run.source_count || tasks.some(row => row.source_ids?.length))
  const failures = tasks.filter(row => row.status === 'failed')
  const empty = tasks.some(row => row.status === 'empty')
  if (!metadata && !empty && !failures.length) return
  const errors = new Set(failures.map(row => row.reason))
  const reasons = [...new Set([...errors].map(code => causes.get(code ?? '') ?? '检索异常'))]
  const failed = failures.length > 0
  let title = errors.has('unknown_operation') ? '论文检索结果未确认' : '论文检索未成功'
  if (empty) title = failed ? '部分检索失败，成功的查询未命中' : '当前检索条件下没有命中论文'
  if (metadata) title = '只取得题录，缺少可引用的摘要'
  const note = metadata ? '题录只能帮助定位论文，无法据此判断研究结论。'
    : empty ? '这次检索没有取得证据，仍可能有相关研究。'
    : '未取得有效结果，无法判断是否有相关论文。'
  let next = '检查网络和「设置」中的资料范围，再手动新建研究。'
  if (metadata) next = '可在报告中核对候选论文，按需准备指定论文全文研究。'
  else if (errors.has('unknown_operation')) next = '请先在研究进度中核对未确认的请求，再决定是否新建研究。'
  else if (run.stop_reason === 'cancelled') next = '如需继续，请手动新建研究。'
  else if (errors.has('http_429')) next = '请等待限流解除，核对「设置」中的资料范围后再新建研究。'
  else if (empty) next = '新建研究时可简化关键词，或在高级选项中放宽日期范围。'

  // Older topic runs may have paid for writing despite returning no evidence.
  // Only the local writer event or its structured report marker confirms a skip.
  const local = events.filter(item => item.run_id === run.run_id)
  const localDraft = local.some(item =>
    item.node === 'writer' && item.event_type === 'report_drafted' && item.details?.model_skipped === true)
  const localNote = report?.limitations.some(claim => claim.kind === 'limitation' && claim.claim_id === 'topic-retrieval')
  const skipped = (localDraft || localNote === true) &&
    !run.model_audit?.attempts.some(call => call.role === 'writer' || call.role === 'verify')
  const reviewSkipped = skipped && local.some(item =>
    item.node === 'critic' && item.event_type === 'route_selected' && item.details?.review_skipped === true) &&
    !local.some(item => item.event_type === 'evidence_reviewed') && !run.model_audit?.attempts.some(call => call.role === 'critic')
  return { title, note, next, failed, metadata, reasons, skipped, reviewSkipped }
}
