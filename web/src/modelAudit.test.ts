import { describe, expect, it } from 'vitest'
import { attemptRows, type ModelAttempt } from './modelAudit'

const writer: ModelAttempt = {
  role: 'writer', outcome: 'ok', input_tokens: 20, output_tokens: 5,
  event_id: 44, duration_ms: 1080,
}

describe('local model audit', () => {
  it('scales inputs and outputs against the largest call, retaining ledger order and event IDs', () => {
    const rows = attemptRows([writer, { ...writer, event_id: 47, duration_ms: 230, input_tokens: 5 }])
    expect(rows.map(x => [x.event, x.inputWidth, x.outputWidth, x.time])).toEqual([
      [44, 80, 20, '1.08 s'], [47, 20, 20, '230 ms'],
    ])
  })

  it('does not attribute a time or event to an unfinished reservation', () => {
    const [pending, zero] = attemptRows([
      { ...writer, event_id: null, outcome: 'pending', duration_ms: null, output_tokens: null },
      { ...writer, input_tokens: 0, output_tokens: 0 },
    ])
    expect(pending).toMatchObject({ total: null, event: null, warning: true, time: '未知', inputWidth: 0 })
    expect(zero).toMatchObject({ total: 0, warning: false, inputWidth: 0, outputWidth: 0 })
    expect(attemptRows([])).toEqual([])
  })

  it('does not render invalid totals or display unknown metadata as a role or status', () => {
    const [row] = attemptRows([{
      ...writer, duration_ms: Infinity, output_tokens: -3,
      role: 'private', outcome: 'private',
    } as unknown as ModelAttempt])
    expect(row).toMatchObject({ role: '未记录', outcome: '缺少事件', total: null, time: '未知' })
  })
})
