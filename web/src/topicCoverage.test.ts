import { describe, expect, it } from 'vitest'
import type { Card, Claim, Report, Run } from './api'
import { matchesCandidate, topicCoverage } from './topicCoverage'

const run: Run = {
  run_id: 'test', question: 'Comparison', topic_study: true, mode: 'live', status: 'partial',
  report_ready: true, cancel_requested: false, remaining: null, plans: [{
    version: 1, tasks: [{ id: 'first', objective: 'Check claims', search_intent: 'counterexample',
      query: { terms: ['limits'] }, depends_on: [] }],
  }],
  tasks: { first: { task_id: 'first', status: 'completed', source_ids: ['s1'], evidence_ids: ['e1'] } },
}
const source = {
  source_id: 's1', source_type: 'paper', title: 'Paper', content_hash: 'hash', canonical_url: null, retrieved_at: '',
}
const reference = {
  number: 1, source, evidence: { evidence_id: 'e1', source_id: 's1', snapshot_id: 'snap',
    scope: 'abstract', exact_span: 'excerpt', locator: { start: 0, end: 7 } },
}
const claim: Claim = { claim_id: 'c1', text: 'Claim', evidence_ids: ['e1'], kind: 'fact' }
const report: Report = {
  title: 'Report', mode: run.mode, question: run.question, status: run.status, stop_reason: 'round_limit',
  references: [reference], summary_claims: [], sections: [], limitations: [],
}

describe('open-topic task coverage', () => {
  it('requires a claim, not only a reference, and counts all three report sections', () => {
    expect(topicCoverage(run, report)?.rows[0].outcome).toBe('unused')
    for (const use of [{ summary_claims: [claim] }, { sections: [{ title: 'Body', claims: [claim] }] },
      { limitations: [claim] }]) {
      const coverage = topicCoverage(run, { ...report, ...use })
      expect(coverage?.rows[0]).toMatchObject({ outcome: 'cited', cited: [reference], unused: [] })
    }
    const mismatch = { ...report, summary_claims: [claim] }
    for (const references of [[], [reference, reference], [{ ...reference, source: { ...source, source_id: 'other' } }]]) {
      expect(topicCoverage(run, { ...mismatch, references })?.rows[0].outcome).toBe('incomplete')
    }
  })

  it('keeps partial hits visible across rounds without double counting shared candidates', () => {
    const second = { ...run.plans[0].tasks[0], id: 'second' }
    const coverage = topicCoverage({
      ...run, plans: [...run.plans, { version: 2, tasks: [second] }],
      tasks: {
        first: { ...run.tasks.first, evidence_ids: ['e1', 'e1', 'e2'] },
        second: { ...run.tasks.first, task_id: 'second', evidence_ids: ['e2'] },
      },
    }, { ...report, summary_claims: [claim] })
    expect(coverage).toMatchObject({ cited: 1, unused: 1 })
    expect(coverage?.rows[0]).toMatchObject({ round: 1, cited: [reference], unused: ['e2'] })
    expect(coverage?.rows[1]).toMatchObject({ round: 2, outcome: 'unused', unused: ['e2'] })
  })

  it('separates no hits, metadata, failures, unconfirmed requests and incomplete records', () => {
    const first = { task_id: 'first', status: 'empty', evidence_ids: [], source_ids: [] }
    function row(task: Run['tasks'][string]) {
      return topicCoverage({ ...run, tasks: { first: task } }, report, [source])?.rows[0]
    }
    expect(row(first)).toMatchObject({ outcome: 'empty', leads: [] })
    expect(row({ ...first, source_ids: ['s1'] })).toMatchObject({ outcome: 'metadata', leads: [source] })
    expect(row({ ...first, status: 'skipped' })?.outcome).toBe('skipped')
    expect(row({ ...first, status: 'failed' })?.outcome).toBe('failed')
    expect(row({ ...first, status: 'failed', reason: 'unknown_operation' })?.outcome).toBe('unknown')
    expect(row({ ...first, source_ids: undefined })?.outcome).toBe('incomplete')
    expect(row({ ...first, task_id: 'other' })?.outcome).toBe('incomplete')
    expect(topicCoverage({ ...run, tasks: {} }, report)?.rows[0].outcome).toBe('incomplete')
    const repeated = topicCoverage({ ...run, plans: [...run.plans, ...run.plans] }, report)
    expect(repeated?.rows.map(r => r.outcome)).toEqual(['incomplete', 'incomplete'])
  })

  it('does not merge unrelated runs or present a coverage score without a task plan', () => {
    for (const changes of [{ question: 'other' }, { topic_study: false }, { report_ready: false },
      { plans: [] }, { mode: 'offline' as const }, { status: 'completed' as const }]) {
      expect(topicCoverage({ ...run, ...changes }, report)).toBeUndefined()
    }
  })

  it('only shows an unused verified abstract matching the task and any archived reference', () => {
    const row = topicCoverage(run, report)!.rows[0]
    const card: Card = { ...reference, verified: true }
    expect(matchesCandidate(card, row, 'e1', report)).toBe(true)
    expect(matchesCandidate(card, row, 'e1', { ...report, references: [] })).toBe(true)
    for (const change of [
      { verified: false }, { source: { ...source, source_id: 'other' } },
      { evidence: { ...reference.evidence, scope: 'full_text' } },
      { evidence: { ...reference.evidence, exact_span: 'changed' } },
      { evidence: { ...reference.evidence, source_id: 'other' } },
      { evidence: { ...reference.evidence, evidence_id: 'other' } },
    ]) expect(matchesCandidate({ ...card, ...change }, row, 'e1', report)).toBe(false)
    expect(matchesCandidate(card, { ...row, unused: [] }, 'e1', report)).toBe(false)
  })
})
