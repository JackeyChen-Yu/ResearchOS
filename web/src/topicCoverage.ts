import type { Card, Report, Run, Source } from './api'
import { matchesReference } from './reportEvidence'

type Reference = Report['references'][number]
type Task = Run['plans'][number]['tasks'][number]
type Outcome = 'cited' | 'unused' | 'metadata' | 'empty' | 'failed' | 'unknown' | 'skipped' | 'incomplete'
export interface TopicRow {
  task: Task
  round: number
  outcome: Outcome
  cited: Reference[]
  unused: string[]
  sources: string[]
  leads: Source[]
}

// A task hit, a reference and a claim in the body must agree. Searching for
// counterexamples does not establish the stance of the paper or of its author.
export function topicCoverage(run: Run, report: Report, visibleLeads: Source[] = []) {
  if (!run.topic_study || !run.report_ready || run.mode !== 'live' || run.mode !== report.mode ||
      !['completed', 'partial', 'insufficient_evidence'].includes(run.status) ||
      report.status !== run.status || report.question !== run.question || !run.plans?.length) return

  const claims = [...report.summary_claims, ...report.sections.flatMap(section => section.claims), ...report.limitations]
  const body = new Set(claims.flatMap(claim => claim.evidence_ids))
  const references = new Map<string, Reference | null>()
  for (const item of report.references) {
    const id = item.evidence.evidence_id
    references.set(id, references.has(id) ? null : item)
  }
  const tasks = run.plans.flatMap(plan => plan.tasks.map(task => ({ task, round: plan.version })))
  const keys = new Set<string>()
  const repeated = new Set<string>()
  for (const { task } of tasks) {
    if (keys.has(task.id)) repeated.add(task.id)
    keys.add(task.id)
  }
  const rows = tasks.map(({ task, round }): TopicRow => {
    const result = run.tasks?.[task.id]
    const row: TopicRow = { task, round, outcome: 'incomplete', cited: [], unused: [], sources: [], leads: [] }
    if (!result || result.task_id !== task.id || repeated.has(task.id)) return row
    if (result.status === 'failed') {
      row.outcome = result.reason === 'unknown_operation' ? 'unknown' : 'failed'
      return row
    }
    if (result.status === 'skipped') return { ...row, outcome: 'skipped' }
    // Old exports can omit lists. Missing data is neither a failed search nor a zero.
    if (!Array.isArray(result.source_ids) || !Array.isArray(result.evidence_ids)) return row
    row.sources = [...new Set(result.source_ids)]
    row.leads = visibleLeads.filter(source => row.sources.includes(source.source_id))
    if (result.status === 'empty' && !result.evidence_ids.length) {
      return { ...row, outcome: row.sources.length ? 'metadata' : 'empty' }
    }
    if (result.status !== 'completed' || !row.sources.length || !result.evidence_ids.length) return row
    for (const id of new Set(result.evidence_ids)) {
      const ref = references.get(id)
      if (!id || ref === null || (body.has(id) && !ref) || (ref && (
        ref.source.source_type !== 'paper' || ref.evidence.scope !== 'abstract' ||
        !row.sources.includes(ref.source.source_id) ||
        (ref.evidence.source_id != null && ref.evidence.source_id !== ref.source.source_id)
      ))) return { ...row, cited: [], unused: [] }
      if (ref && body.has(id)) row.cited.push(ref)
      else row.unused.push(id)
    }
    row.outcome = row.cited.length ? 'cited' : 'unused'
    return row
  })
  if (!rows.length) return
  return {
    rows, cited: rows.filter(row => row.cited.length).length,
    unused: new Set(rows.flatMap(row => row.unused)).size,
  }
}

// These snippets may be absent from report.references. Never relax the
// report's citation checks or show unrelated ledger entries as candidates.
export function matchesCandidate(card: Card, row: TopicRow, id: string, report: Report) {
  const { source, evidence } = card
  return card.verified === true && row.unused.includes(id) && evidence.evidence_id === id &&
    source.source_type === 'paper' && !source.library_id && evidence.scope === 'abstract' &&
    evidence.source_id === source.source_id && row.sources.includes(source.source_id) &&
    report.references.every(ref => ref.evidence.evidence_id !== id || matchesReference(card, ref))
}
