import { describe, expect, it } from 'vitest'
import type { Usage } from './api'
import { eventLabels, label } from './display'
import { runUsage } from './runUsage'

const empty = {
  local_tool_calls: 0, external_tool_calls: 0, model_calls: 0,
  input_tokens: 0, output_tokens: 0, model_calls_without_usage: 0,
  pending_operations: 0, pending_model_calls: 0, unknown_operations: 0,
}
const live = (usage?: Usage | null) => runUsage({ mode: 'live', status: 'completed', usage })

describe('research accounting', () => {
  it('distinguishes measured zeros from missing records', () => {
    expect(live(empty)).toMatchObject({ tools: 0, models: 0, tokens: 0, warning: '' })
    for (const record of [undefined, null, {}, { local_tool_calls: 4 }]) {
      expect(live(record)).toMatchObject({ tools: null, models: null, tokens: null })
      expect(live(record).warning).toContain('不完整')
    }
  })
  it('requires both token directions and coverage of every request', () => {
    const usage = { ...empty, model_calls: 4, input_tokens: 40, output_tokens: 7 }
    expect(live(usage).tokens).toBe(47)
    for (const incomplete of [
      { output_tokens: undefined }, { input_tokens: null }, { model_calls_without_usage: 1 },
      { input_tokens: -1 }, { input_tokens: Number.MAX_SAFE_INTEGER },
    ]) {
      const result = live({ ...usage, ...incomplete })
      expect(result.tokens).toBeNull()
      expect(result.warning).toBeTruthy()
    }
  })
  it('counts reservations once and separates in-flight calls from missing receipts', () => {
    const usage = { ...empty, model_calls: 4, model_calls_without_usage: 2,
      pending_operations: 3, pending_model_calls: 2, input_tokens: null, output_tokens: null }
    const active = runUsage({ mode: 'live', status: 'running', usage })
    expect(active).toMatchObject({ models: 4, tokens: null, warning: '' })
    expect(active.waiting).toContain('模型 2 次、外部检索 1 次')
    const partial = runUsage({ mode: 'live', status: 'running', usage: {
      ...usage, model_calls_without_usage: 3, unknown_operations: 1,
    } })
    expect(partial.warning).toContain('1 次模型请求缺少')
    expect(partial.warning).toContain('结果未确认')
    expect(live(usage)).toMatchObject({ waiting: '', warning: expect.stringContaining('3 次请求未确认') })
  })
  it('preserves external tool uncertainty without inventing any model calls', () => {
    const usage = { ...empty, external_tool_calls: 1, pending_operations: 1 }
    const row = runUsage({ mode: 'papers', status: 'incomplete', usage })
    expect(row.warning).toContain('外部检索 1 次')
    expect(row.warning).not.toContain('模型')
    expect(row.waiting).toBe('')
  })
  it('keeps shared budget separate from new calls and identifies recovery events', () => {
    const usage = { ...empty, shared_model_calls: 2, shared_local_tool_calls: 3 }
    expect(live(usage)).toMatchObject({ tools: 0, models: 0, shared: '模型 2 次、本机检索 3 次' })
    expect(label('verify_unconfirmed')).toBe('核验请求结果未确认，已停止自动重写与重验')
    expect(label('unknown_operation')).toContain('未确认')
    expect(eventLabels.semantic_review_unavailable).toContain('未完成')
    expect(eventLabels.model_retry).toContain('重试')
  })
  it('keeps the ledger total when a completed report disagrees with its events', () => {
    const result = runUsage({ mode: 'live', status: 'completed', usage: { ...empty, model_calls: 2 },
      model_audit: { status: 'conflict', attempts: [] } })
    expect(result.models).toBe(2)
    expect(result.warning).toContain('模型请求账本与事件或导出用量不一致，合计以本机账本为准。')
  })
})
