import { afterEach, expect, it, vi } from 'vitest'
import { readEvidenceCoverage, readReport, type CoverageHit, type EvidenceCoverage, type Report } from './api'
import { coverageRows } from './evidenceCoverage'

const digest = 'd'.repeat(64)
const hit: CoverageHit = { evidence_id: 'quoted', selected: true, citation: 1, start: 2, end: 4, page: 3,
  section: null, rounds: [1, 2], excerpt: '文𠮷' }
const paper = {
  paper_id: 'a'.repeat(32), title: 'Atlas', sha256: 'b'.repeat(64),
  hits: [hit, { ...hit, evidence_id: 'returned', citation: null, selected: false },
    { ...hit, evidence_id: 'selected', citation: null }],
}
const empty = { ...paper, paper_id: 'f'.repeat(32), sha256: 'e'.repeat(64), hits: [] }
const data: EvidenceCoverage = { report_sha256: digest, papers: [paper, empty] }
const source = { source_id: 'source', library_id: paper.paper_id, source_type: 'paper', title: paper.title,
  content_hash: paper.sha256, canonical_url: null, retrieved_at: '' }
const report: Report = {
  title: 'Review', mode: 'live', question: 'Compare', status: 'partial', stop_reason: 'round_limit',
  library_titles: [paper.title, empty.title], sections: [], limitations: [],
  summary_claims: [{ text: 'Claim', kind: 'fact', claim_id: 'one', evidence_ids: [hit.evidence_id] }],
  references: [{ number: 1, source, evidence: { evidence_id: hit.evidence_id, snapshot_id: 'snap',
    locator: { start: 2, end: 4, page: 3 }, exact_span: hit.excerpt, scope: 'full_text' } }],
}

afterEach(() => vi.unstubAllGlobals())

it('offers uncited excerpts only for a live PDF report with explicit interactive access and a valid digest', async () => {
  for (const [access, hash, mode, titles, citations] of [
    ['interactive', digest, 'live', ['Atlas'], 'checked'],
    ['interactive', digest, 'live', ['Atlas'], 'unverified-standalone'],
    ['interactive', digest.toUpperCase(), 'live', ['Atlas'], 'checked'],
    ['interactive', digest.slice(1), 'live', ['Atlas'], 'checked'],
    ['interactive', '', 'live', ['Atlas'], 'checked'],
    ['interactive', digest, 'offline', ['Atlas'], 'checked'],
    ['interactive', digest, 'papers', ['Atlas'], 'checked'],
    ['interactive', digest, 'live', [], 'checked'],
    ['read-only', digest, 'live', ['Atlas'], 'checked'],
    ['', digest, 'live', ['Atlas'], 'checked'],
  ] as const) {
    const headers = new Headers({ 'X-ResearchOS-Citations': citations })
    if (access) headers.set('X-ResearchOS-Report-Access', access)
    if (hash) headers.set('X-ResearchOS-Report-Digest', hash)
    const send = vi.fn(async () => Response.json({ ...report, mode, library_titles: titles }, { headers }))
    vi.stubGlobal('fetch', send)
    const result = await readReport('test')
    const eligible = access === 'interactive' && hash === digest && mode === 'live' && titles.length && citations === 'checked'
    expect(result.coverageDigest).toBe(eligible ? digest : undefined)
    expect(send).toHaveBeenCalledOnce()
  }
})

it('binds the coverage read to the displayed digest and supports cancellation', async () => {
  const send = vi.fn(async (_path: string, init: RequestInit) => {
    await Promise.resolve()
    init.signal?.throwIfAborted()
    return Response.json(data)
  })
  vi.stubGlobal('fetch', send)
  const controller = new AbortController()
  const pending = readEvidenceCoverage('A/B', digest, controller.signal)
  controller.abort()
  await expect(pending).rejects.toMatchObject({ name: 'AbortError' })
  expect(send).toHaveBeenCalledWith('/api/runs/A%2FB/evidence-coverage?report_sha256=' + digest,
    expect.objectContaining({ cache: 'no-store' }))
})

it('keeps identically titled papers separate, including zero hits, and prioritizes uncited preselection', () => {
  const rows = coverageRows(data, digest, report)!
  expect(rows).toHaveLength(2)
  expect(rows[0]).toMatchObject({ duplicateTitle: true, selected: 2, cited: [hit] })
  expect(rows[0].unused.map(item => item.evidence_id)).toEqual(['selected', 'returned'])
  expect(rows[1]).toMatchObject({ duplicateTitle: true, selected: 0, cited: [], unused: [] })
  expect(paper.hits[1].evidence_id).toBe('returned')
})

it('never merges mismatched archives, missing papers, duplicate evidence or inconsistent citations', () => {
  expect(coverageRows(data, 'f'.repeat(64), report)).toBeUndefined()
  for (const papers of [[paper], [paper, paper], [paper, { ...empty, title: 'Wrong' }],
    [paper, { ...empty, paper_id: '../file' }], [paper, { ...empty, hits: [paper.hits[1]] }],
    [{ ...paper, sha256: empty.sha256 }, empty], [{ ...paper, hits: [] }, empty]]) {
    expect(coverageRows({ ...data, papers }, digest, report)).toBeUndefined()
  }
  for (const change of [{ page: 4 }, { citation: 2 }, { citation: null }, { selected: false },
    { evidence_id: 'different' }, { excerpt: '替换' }, { start: 1, end: 3 }, { section: 'Appendix' },
    { rounds: [2, 2] }, { rounds: [] }]) {
    const modified = { ...paper, hits: [{ ...hit, ...change }] }
    expect(coverageRows({ ...data, papers: [modified, empty] }, digest, report)).toBeUndefined()
  }
})
