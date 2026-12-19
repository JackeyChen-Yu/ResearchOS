import { describe, expect, it } from 'vitest'
import type { TraceEvent } from './api'
import { fmtNumber, isActive, mergeEvents, safeSourceUrl } from './display'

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
    expect(safeSourceUrl('https://arxiv.org/abs/2210.03629')).toBe('https://arxiv.org/abs/2210.03629')
    expect(safeSourceUrl('https://fixtures.researchos.invalid/synthetic/D1')).toBeUndefined()
    expect(safeSourceUrl('javascript:alert(1)')).toBeUndefined()
  })
  it('preserves unknown cost and converts ratios', () => {
    expect(fmtNumber('N/A')).toBe('N/A')
    expect(fmtNumber('0.25', true)).toBe('25%')
  })
})
