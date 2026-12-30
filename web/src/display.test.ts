import { describe, expect, it } from 'vitest'
import type { TraceEvent } from './api'
import { eventLabels, isActive, label, mergeEvents, opensReport, safeSourceUrl, significant } from './display'

const event = (event_id: number): TraceEvent => ({
  event_id, node: 'researcher', event_type: 'worker_merged',
  public_summary: 'completed', timestamp: '2026-12-19T00:00:00Z', details: {},
})

describe('display helpers', () => {
  it('opens a ready report by default only for finished research', () => {
    for (const status of ['completed', 'partial', 'insufficient_evidence'] as const) {
      expect(opensReport({ status, report_ready: true })).toBe(true)
      expect(opensReport({ status, report_ready: false })).toBe(false)
    }
    for (const status of ['awaiting_approval', 'incomplete', 'failed', 'queued', 'running'] as const) {
      expect(opensReport({ status, report_ready: true })).toBe(false)
    }
  })
  it('orders replayed events and keeps a single event per server id', () => {
    const result = mergeEvents(mergeEvents([event(2)], event(1)), event(2))
    expect(result.map(row => row.event_id)).toEqual([1, 2])
  })
  it('treats approval as its own settled state', () => {
    expect(isActive('awaiting_approval')).toBe(false)
    expect(isActive('queued')).toBe(true)
  })
  it('allows HTTPS sources and refuses fixture and script links', () => {
    expect(safeSourceUrl(null)).toBeUndefined()
    expect(safeSourceUrl('https://arxiv.org/abs/2210.03629')).toBe('https://arxiv.org/abs/2210.03629')
    expect(safeSourceUrl('https://fixtures.researchos.invalid/synthetic/D1')).toBeUndefined()
    expect(safeSourceUrl('javascript:alert(1)')).toBeUndefined()
  })
  it('explains PDF indexing and comparison coverage', () => {
    expect(significant.has('pdf_index_ready')).toBe(true)
    expect(label('incomplete_comparison')).toContain('跨论文对照')
  })
  it('explains budget and review stops separately and displays supplement events', () => {
    expect(label('model_budget')).toContain('模型额度')
    expect(label('review_failed')).toContain('审查')
    expect(label('writer_failed')).toContain('写作')
    expect(label('planner_unconfirmed')).toContain('规划请求结果未确认')
    expect(label('researcher_unconfirmed')).toContain('工具选择请求结果未确认')
    expect(significant.has('researcher_unconfirmed')).toBe(true)
    expect(label('blocked_by_unconfirmed')).toContain('未发送本次请求')
    expect(label('researcher_retry_blocked')).toContain('未发送后续重试')
    expect(label('critic_unconfirmed')).toContain('证据审查请求结果未确认')
    expect(label('replay_mismatch')).toContain('已阻止重复发送')
    expect(significant.has('critic_unconfirmed')).toBe(true)
    expect(significant.has('supplement_result')).toBe(true)
    expect(eventLabels.model_output_normalized).toContain('审查格式')
  })
})
