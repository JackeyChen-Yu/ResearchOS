import { describe, expect, it } from 'vitest'
import type { TraceEvent } from './api'
import { eventLabels, isActive, label, mergeEvents, safeSourceUrl, significant } from './display'

const event = (event_id: number): TraceEvent => ({
  event_id, node: 'researcher', event_type: 'worker_merged',
  public_summary: 'completed', timestamp: '2026-12-19T00:00:00Z', details: {},
})

describe('display helpers', () => {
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
    expect(significant.has('supplement_result')).toBe(true)
    expect(eventLabels.model_output_normalized).toContain('审查格式')
  })
})
