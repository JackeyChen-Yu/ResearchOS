import type { Card } from './api'

type Reference = Pick<Card, 'source' | 'evidence'>

// The ledger's verified flag checks its own snapshot, not the separate report archive.
// Older cards without surrounding context can still identify the exact same citation.
export function matchesReference(value: Reference, expected: Reference) {
  const { source, evidence } = value
  const { page, start, end, section } = evidence.locator
  const locator = expected.evidence.locator
  if (source.library_id && (source.source_type !== 'paper' || evidence.scope !== 'full_text' ||
    !source.content_hash || !page || page < 1)) return false
  return source.source_type === expected.source.source_type &&
    source.source_id === expected.source.source_id && source.title === expected.source.title &&
    (source.library_id ?? null) === (expected.source.library_id ?? null) &&
    source.content_hash === expected.source.content_hash &&
    (evidence.source_id ?? source.source_id) === source.source_id &&
    (expected.evidence.source_id ?? source.source_id) === source.source_id &&
    evidence.evidence_id === expected.evidence.evidence_id &&
    evidence.scope === expected.evidence.scope &&
    evidence.snapshot_id === expected.evidence.snapshot_id &&
    evidence.exact_span === expected.evidence.exact_span &&
    (page ?? null) === (locator.page ?? null) && (section ?? null) === (locator.section ?? null) &&
    start === locator.start && end === locator.end
}
