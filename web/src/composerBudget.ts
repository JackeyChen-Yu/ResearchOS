import type { Config } from './api'

type Draft = { tools: number; rounds: number; models: number; from?: string; until?: string }
type Limits = Pick<Config, 'max_tools' | 'round_limit' | 'max_model_calls'>
type Issue = { field: keyof Draft | 'service'; message: string }

// A saved topic can have larger limits than this installation. Explain the
// first conflict without silently changing the user's budget or date range.
export function composerIssue(config: Limits | null, draft: Draft): Issue | null {
  if (!config) return null
  if (config.max_model_calls < 4) return {
    field: 'service',
    message: `当前服务最多允许 ${config.max_model_calls} 次模型请求，发起研究至少需要 4 次。仍可在论文库本机查找。`,
  }
  const bounds = [
    ['tools', '检索上限', 1, config.max_tools ?? 18],
    ['rounds', '总轮次', 1, config.round_limit ?? 6],
    ['models', '模型请求上限', 4, config.max_model_calls ?? 24],
  ] as const
  for (const [field, name, min, max] of bounds) {
    const value = draft[field]
    if (!Number.isInteger(value) || value < min || value > max) {
      const range = min === max ? String(min) : `${min} 到 ${max} 之间的整数`
      return { field, message: `请将${name}设为 ${range}。` }
    }
  }
  const { from, until } = draft
  if (!from && !until) return null
  if (!from || !until) return { field: from ? 'until' : 'from', message: '请同时填写起始日期和结束日期。' }
  for (const field of ['from', 'until'] as const) {
    const date = draft[field]!
    if (date.length !== 10 || date < '1800-01-01' || date > '2100-12-31') {
      return { field, message: '发表日期应在 1800 年至 2100 年之间。' }
    }
  }
  return from > until ? { field: 'until', message: '结束日期不能早于起始日期。' } : null
}
