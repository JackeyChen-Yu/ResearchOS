import { count } from './runUsage'

export interface ModelAttempt {
  role: 'planner' | 'researcher' | 'critic' | 'writer' | 'verify' | 'agent' | 'grader' | 'other'
  outcome: 'ok' | 'failed' | 'unknown' | 'pending' | 'unrecorded'
  input_tokens: number | null
  output_tokens: number | null
  duration_ms: number | null
  event_id: number | null
}

export interface ModelAudit {
  status: 'matched' | 'incomplete' | 'conflict'
  attempts: ModelAttempt[]
}

const roles = {
  planner: '规划', researcher: '研究', critic: '审查', writer: '写作',
  verify: '核验', agent: '综合', grader: '评判', other: '未记录',
}
const outcomes = {
  ok: '已响应', failed: '请求失败', unknown: '结果未确认', pending: '未结算', unrecorded: '缺少事件',
}

export function attemptRows(attempts: ModelAttempt[]) {
  // Unmatched reservations have no event order. Don't invent an event number or
  // let unreported usage draw an empty bar that looks like a measured zero.
  const rows = attempts.map(call => {
    const input = count(call.input_tokens), output = count(call.output_tokens)
    const total = input == null || output == null ? null : count(input + output)
    const time = call.duration_ms
    return {
      input, output, total, role: roles[call.role] ?? roles.other,
      outcome: outcomes[call.outcome] ?? outcomes.unrecorded,
      warning: call.outcome !== 'ok', event: count(call.event_id),
      time: time == null || !Number.isFinite(time) || time < 0 ? '未知'
        : time < 1000 ? Math.round(time) + ' ms' : (time / 1000).toFixed(2) + ' s',
    }
  })
  const maximum = Math.max(1, ...rows.map(row => row.total ?? 0))
  return rows.map(row => ({
    ...row, inputWidth: row.total == null ? 0 : 100 * row.input! / maximum,
    outputWidth: row.total == null ? 0 : 100 * row.output! / maximum,
  }))
}
