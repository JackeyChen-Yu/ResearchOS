import type { Run } from './api'
import { isActive } from './display'

export function count(value?: number | null): number | null {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : null
}

function total(first?: number | null, second?: number | null) {
  const a = count(first), b = count(second)
  return a == null || b == null ? null : count(a + b)
}

export function runUsage(run: Pick<Run, 'usage' | 'mode' | 'status' | 'model_audit'>) {
  const usage = run.usage ?? {}
  const tools = total(usage.local_tool_calls, usage.external_tool_calls)
  const models = count(usage.model_calls)
  const active = isActive(run.status)
  const live = run.mode === 'live'
  const pending = count(usage.pending_operations)
  const pendingModels = count(usage.pending_model_calls)
  const uncertain = count(usage.unknown_operations)
  const missing = count(usage.model_calls_without_usage)
  const tokens = missing || pendingModels ? null : total(usage.input_tokens, usage.output_tokens)
  const alerts: string[] = []
  let waiting = ''
  if (pending) {
    const breakdown = pendingModels != null && pendingModels <= pending
      ? [pendingModels && '模型 ' + pendingModels + ' 次',
          pending > pendingModels && '外部检索 ' + (pending - pendingModels) + ' 次'].filter(Boolean).join('、')
      : '模型或外部检索'
    if (active) waiting = '暂未完成 ' + pending + ' 次请求（' + breakdown + '），用量仍在更新。'
    else alerts.push('有 ' + pending + ' 次请求未确认（' + breakdown + '）。')
  }
  if (uncertain) alerts.push((alerts.length ? '另有 ' : '有 ') + uncertain + ' 次模型或外部检索请求的结果未确认。')

  // Reservations already count toward requests and missing usage. Never count
  // them a second time as completed requests lacking provider receipts.
  const unreported = missing != null && pendingModels != null
    ? Math.max(0, missing - pendingModels) : missing
  if (live && unreported) alerts.push(unreported + ' 次模型请求缺少完整的 Token 记录。')
  const incomplete = tools == null || uncertain == null || pending == null ||
    (live && (models == null || missing == null || pendingModels == null || (tokens == null && !pendingModels)))
  if (run.mode !== 'offline' && incomplete && !alerts.length) alerts.push('用量记录不完整。')
  if (run.model_audit?.status === 'conflict') {
    alerts.push('模型请求账本与事件或导出用量不一致，合计以本机账本为准。')
  } else if (!active && run.model_audit?.status === 'incomplete' && !alerts.length) {
    alerts.push('模型请求明细不完整。')
  }

  const shared = []
  if (count(usage.shared_model_calls)) shared.push('模型 ' + usage.shared_model_calls + ' 次')
  if (count(usage.shared_local_tool_calls)) shared.push('本机检索 ' + usage.shared_local_tool_calls + ' 次')
  return { tools, models, tokens, waiting, warning: alerts.join(''), shared: shared.join('、') }
}
