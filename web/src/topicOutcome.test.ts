import { describe, expect, it } from 'vitest'
import type { Report, Run, TraceEvent } from './api'
import { topicOutcome } from './topicOutcome'

const run: Run = {
  run_id: 'topic', question: 'Agent memory', mode: 'live', status: 'insufficient_evidence',
  topic_study: true, report_ready: true, cancel_requested: false, plans: [], remaining: null,
  tasks: {
    first: { task_id: 'first', status: 'failed', reason: 'timeout' },
    second: { task_id: 'second', status: 'failed', reason: 'http_429' },
  },
}
const empty = { task_id: 'third', status: 'empty', evidence_ids: [] }
const report: Report = {
  question: run.question, mode: 'live', status: run.status, stop_reason: 'insufficient_evidence',
  title: 'Report', references: [], summary_claims: [], sections: [],
  limitations: [{ claim_id: 'topic-retrieval', kind: 'limitation', text: 'local', evidence_ids: [] }],
}
const writer: TraceEvent = {
  node: 'writer', run_id: run.run_id, event_id: 2, event_type: 'report_drafted',
  public_summary: '', timestamp: '', details: { model_skipped: true },
}
const route: TraceEvent = {
  ...writer, node: 'critic', event_id: 1, event_type: 'route_selected', details: { review_skipped: true },
}

describe('topic retrieval feedback', () => {
  it('separates failed searches from zero hits, without claiming that there is no research', () => {
    const failed = topicOutcome(run, [route, writer])
    expect(failed).toMatchObject({
      failed: true, skipped: true, reviewSkipped: true, metadata: false, reasons: ['检索超时', '来源限流（429）'],
    })
    expect(failed?.note).toContain('无法判断')
    expect(failed?.next).toContain('等待限流解除')
    const success = topicOutcome({ ...run, tasks: { third: empty } }, [], report)
    expect(success).toMatchObject({ failed: false, skipped: true, reasons: [] })
    expect(success?.title).toContain('当前检索条件')
    expect(success?.next).toContain('简化关键词')
  })

  it('keeps failures visible alongside successful empty searches and flags unconfirmed requests', () => {
    const failed = { task_id: 'one', status: 'failed', reason: 'unknown_operation' }
    const mixed = topicOutcome({ ...run, tasks: { one: failed, third: empty } }, [])
    expect(mixed?.title).toContain('成功的查询未命中')
    expect(mixed?.next).toContain('核对未确认的请求')
    expect(topicOutcome({ ...run, tasks: { one: failed } }, [])?.title).toContain('结果未确认')
  })

  it('retains metadata after a failed supplement and preserves the prior review', () => {
    const tasks = { ...run.tasks, third: { ...empty, source_ids: ['s1'] } }
    const prior = { ...route, node: 'critic', event_type: 'evidence_reviewed' }
    const result = topicOutcome({ ...run, tasks }, [prior, route, writer])
    expect(result).toMatchObject({ metadata: true, failed: true, skipped: true, reviewSkipped: false })
    expect(result?.next).toContain('核对候选论文')
  })

  it('never infers skipped writing from legacy status, unrelated events or contradicted local markers', () => {
    expect(topicOutcome(run, [{ ...writer, run_id: 'unrelated' }])?.skipped).toBe(false)
    expect(topicOutcome(run, [], { ...report, limitations: [] })?.skipped).toBe(false)
    expect(topicOutcome({ ...run, model_audit: { status: 'matched', attempts: [{
      role: 'writer', outcome: 'ok', duration_ms: 20, input_tokens: 10, output_tokens: 5, event_id: 1,
    }] } }, [writer], report)?.skipped).toBe(false)
  })

  it('ignores unfinished, ordinary, mismatched, incomplete or evidence-bearing runs', () => {
    expect(topicOutcome(null, [])).toBeUndefined()
    expect(topicOutcome(run, [], { ...report, question: 'Unrelated' })).toBeUndefined()
    const changes: Partial<Run>[] = [
      { mode: 'offline' }, { topic_study: false }, { status: 'awaiting_approval' }, { status: 'partial' },
      { report_ready: false }, { tasks: {} }, { tasks: { third: { ...empty, status: 'skipped' } } },
      { tasks: { third: { ...empty, evidence_ids: ['e1'] } } },
    ]
    for (const change of changes) expect(topicOutcome({ ...run, ...change }, [route, writer])).toBeUndefined()
  })
})
