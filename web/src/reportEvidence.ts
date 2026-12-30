import type { Card, Claim, Report } from './api'
import { citationText } from './citationActions'

type Reference = Pick<Card, 'source' | 'evidence'>

export type WarningCard = Card & {
  table_warnings?: { report_sha256: string; items: { claim_id: string; message: string }[] }
}

// Only a request hint. The server checks the report receipts, PDF snapshot and row.
function mentionsTable(claim: Claim, id: string) {
  return claim.kind === 'fact' && claim.evidence_ids.length === 1 && claim.evidence_ids[0] === id &&
    /(?:表|tab(?:le)?\.?)\s*[1-9]/i.test(claim.text)
}

export function tableCheckHeaders(sections: Report['sections'], id: string, digest?: string) {
  if (!digest || !/^[a-f0-9]{64}$/.test(digest) ||
      !sections.some(section => section.claims.some(claim => mentionsTable(claim, id)))) return
  return { 'X-ResearchOS-Report-Digest': digest }
}

export function tableNotes(card: WarningCard, sections: Report['sections'], digest?: string) {
  const payload = card.table_warnings
  if (!digest || !/^[a-f0-9]{64}$/.test(digest) || payload?.report_sha256 !== digest ||
      !Array.isArray(payload.items) || !payload.items.length ||
      !card.source.library_id || !citationText(card)) return []
  const messages = new Map<string, string>()
  for (const item of payload.items) {
    if (!item || typeof item.claim_id !== 'string' || !item.claim_id.trim() ||
        typeof item.message !== 'string' || !item.message.trim() || item.message.length > 200 ||
        messages.has(item.claim_id)) return []
    messages.set(item.claim_id, item.message)
  }
  // Use the same rendered positions as the drawer's existing citation links.
  const notes = []
  const seen = new Set<string>()
  for (const [i, section] of sections.entries()) {
    for (const [j, claim] of section.claims.entries()) {
      if (seen.has(claim.claim_id)) return []
      seen.add(claim.claim_id)
      const message = messages.get(claim.claim_id)
      if (!message) continue
      if (!mentionsTable(claim, card.evidence.evidence_id)) return []
      notes.push({ position: i + '/' + j, title: section.title, index: j + 1, message })
    }
  }
  return notes.length === messages.size ? notes : []
}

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
