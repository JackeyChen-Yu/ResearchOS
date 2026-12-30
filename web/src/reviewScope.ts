import type { Report, TraceEvent } from './api'
import { count } from './runUsage'

export interface ReviewScope { sent: number; total: number; before?: number }

// Match evidence.report.cited_claims_digest, including claim order and UTF-8 text.
// An identical reference count alone cannot identify the published draft.
async function matchesPublishedClaims(report: Report, digest: string, sent: number) {
  const claims = [...report.summary_claims, ...report.sections.flatMap(section => section.claims), ...report.limitations]
    .filter(claim => claim.evidence_ids.length)
    .map(claim => [claim.claim_id, claim.kind, claim.text, claim.evidence_ids])
  if (!claims.length || claims.length > sent || !/^[0-9a-f]{64}$/.test(digest)) return false
  const bytes = new TextEncoder().encode(JSON.stringify(claims))
  const hash = await crypto.subtle.digest('SHA-256', bytes)
  return Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('') === digest
}

// Only a complete final pass for one stand-alone draft is unambiguous. For an
// interrupted retry, rejected revision or merged amendment, show no numbers.
const terminalPass = [
  'writer.report_drafted', 'verify.pdf_context_selected', 'verify.model_finished',
  'verify.semantic_reviewed', 'verify.citations_checked', 'publish.report_validated', 'publish.artifacts_saved',
]

export async function reviewScope(runId: string, events: TraceEvent[], report: Report, revision = 0):
  Promise<ReviewScope | undefined> {
  if (!runId || report.mode !== 'live' || !report.library_titles?.length ||
      !['completed', 'partial'].includes(report.status)) return
  const local = events.filter(event => event.run_id === runId)
  const tail = local.slice(-terminalPass.length)
  if (tail.length !== terminalPass.length || tail.some((event, index) =>
    event.node + '.' + event.event_type !== terminalPass[index] || !event.details ||
    !count(event.event_id) || event.event_id !== tail[0].event_id + index)) return
  const continued = local.filter(event => event.event_type === 'paper_study_continued').at(-1)
  if ((continued ? count(continued.details?.revision) : 0) !== revision) return

  const [writer, selected, finished, , checked, published] = tail
  const draft = checked.details.draft
  const repairs = count(writer.details.repairs)
  const total = count(selected.details.candidate_count)
  const sent = count(selected.details.claim_count)
  const dropped = count(published.details.dropped_claims)
  const { not_sent_count: omitted, indexed_pdf: indexed, original_fit: fit } = selected.details
  if (!total || !sent || sent > total || (omitted !== undefined && omitted !== total - sent) ||
      finished.public_summary !== 'ok' || writer.details.error_code || repairs == null ||
      !draft || draft.attempt !== repairs + 1 || draft.writer_error || draft.verify_error ||
      published.details.references !== report.references.length || dropped == null || dropped < total - sent ||
      ('dropped_claims' in report && report.dropped_claims !== dropped)) return

  const before = count(fit)
  if (indexed !== undefined && typeof indexed !== 'boolean') return
  if (indexed ? before == null || before >= sent || sent !== total : fit !== undefined) return
  try {
    if (await matchesPublishedClaims(report, checked.details.cited_claims_sha256 ?? '', sent)) {
      return { total, sent, ...(indexed && before != null ? { before } : {}) }
    }
  } catch {
    // Legacy webviews without Web Crypto can still display the report.
  }
}
