import type { CoverageHit, EvidenceCoverage, Report } from './api'
import { fileLabels, labeledTitle } from './libraryIdentity'

type Paper = EvidenceCoverage['papers'][number]

function matchesCitation(paper: Paper, hit: CoverageHit, reference: Report['references'][number]) {
  const { source, evidence, number } = reference
  const { page, section, start, end } = evidence.locator
  return hit.selected && hit.citation === number && source.library_id === paper.paper_id &&
    source.title === paper.title && source.content_hash === paper.sha256 &&
    evidence.exact_span === hit.excerpt && hit.page === page && hit.section === (section ?? null) &&
    hit.start === start && hit.end === end
}

function validHit(hit: CoverageHit) {
  return typeof hit.evidence_id === 'string' && !!hit.evidence_id &&
    Number.isSafeInteger(hit.page) && hit.page > 0 && typeof hit.selected === 'boolean' &&
    (hit.section === null || typeof hit.section === 'string') &&
    typeof hit.excerpt === 'string' && !!hit.excerpt.trim() &&
    Number.isSafeInteger(hit.start) && hit.start >= 0 && Number.isSafeInteger(hit.end) &&
    hit.end - hit.start === Array.from(hit.excerpt).length &&
    Array.isArray(hit.rounds) && hit.rounds.length > 0 &&
    hit.rounds.every((round, i) => Number.isSafeInteger(round) && round > (hit.rounds[i - 1] ?? 0))
}

// Keep zero-hit papers and duplicate titles. Bind each citation to its exact
// report reference, not a count, position in the response or display title.
export function coverageRows(data: EvidenceCoverage, digest: string, report: Report) {
  const titles = [...(report.library_titles ?? [])].sort()
  if (!titles.length || data.report_sha256 !== digest || !Array.isArray(data.papers) ||
      data.papers.length !== titles.length ||
      data.papers.map(paper => paper.title).sort().some((title, index) => title !== titles[index])) return
  const citations = new Map(report.references.map(item => [item.evidence.evidence_id, item]))
  if (citations.size !== report.references.length) return
  const papers = new Set<string>()
  const hits = new Set<string>()
  const rows = []
  for (const paper of data.papers) {
    if (!/^[a-f0-9]{32}$/.test(paper.paper_id) || !/^[a-f0-9]{64}$/.test(paper.sha256) ||
        !Array.isArray(paper.hits) || papers.has(paper.paper_id)) return
    papers.add(paper.paper_id)
    const unused: CoverageHit[] = []
    const cited: CoverageHit[] = []
    for (const hit of paper.hits) {
      if (!validHit(hit) || hits.has(hit.evidence_id)) return
      hits.add(hit.evidence_id)
      const reference = citations.get(hit.evidence_id)
      if (reference) {
        if (!matchesCitation(paper, hit, reference)) return
        citations.delete(hit.evidence_id)
        cited.push(hit)
      } else if (hit.citation === null) {
        unused.push(hit)
      } else return
    }
    // Surface potentially useful omissions first without changing the archive.
    unused.sort((a, b) => Number(b.selected) - Number(a.selected))
    rows.push({ paper, unused, cited, selected: paper.hits.filter(hit => hit.selected).length })
  }
  if (citations.size) return
  const labels = fileLabels(rows.map(({ paper }) => ({
    id: paper.paper_id, title: paper.title, has_pdf: true, pdf_sha256: paper.sha256,
  })))
  return rows.map(row => ({
    ...row, duplicateTitle: labels.has(row.paper.paper_id),
    displayTitle: labeledTitle(row.paper.title, labels.get(row.paper.paper_id)),
  }))
}
