import type { Card, Report } from './api'
import { displayTitle, labeledTitle } from './libraryIdentity'

type Sections = Report['sections']

// Index rendered positions, not model-provided IDs, titles or comparison cells.
export function citationLocations(sections: Sections, evidenceId: string) {
  return sections.flatMap((section, sectionIndex) => section.claims.flatMap((claim, claimIndex) =>
    claim.evidence_ids.includes(evidenceId)
      ? [{ position: sectionIndex + '/' + claimIndex, title: displayTitle(section.title), text: claim.text }]
      : []))
}

// The drawer has already matched this card to the report. Export the exact span
// only, never its expanded context, editable notes or the claim's paraphrase.
export function citationText(card: Card, fileLabel?: string) {
  const { evidence, source } = card
  const { start, end, page } = evidence.locator
  if (card.verified !== true || source.source_type !== 'paper' || !source.title.trim() ||
      (evidence.source_id != null && evidence.source_id !== source.source_id) ||
      !Number.isSafeInteger(start) || !Number.isSafeInteger(end) || start < 0 ||
      !evidence.exact_span.trim() || [...evidence.exact_span].length !== end - start) return
  // Python offsets count Unicode code points in a snapshot, not JS UTF-16 units.
  let location: string
  if (source.library_id && evidence.scope === 'full_text' && page && Number.isSafeInteger(page) &&
      page > 0 && /^[a-f0-9]{64}$/.test(source.content_hash)) {
    location = 'PDF 第 ' + page + ' 页'
  } else if (!source.library_id && evidence.scope === 'abstract' && page == null) {
    location = '论文摘要'
  } else return
  return labeledTitle(source.title, fileLabel) + ' · ' + location + ' · 快照字符区间 [' + start + ', ' + end + ')\n' + evidence.exact_span
}
