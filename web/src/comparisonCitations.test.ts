import { expect, it } from 'vitest'
import type { ComparisonPaper, Report } from './api'
import { dimensions, hasUnlisted, paperCitations } from './comparisonCitations'

const pair: ComparisonPaper[] = ['a', 'b'].map(key => ({
  library_id: key.repeat(32), title: 'Same', sha256: key.repeat(64), cells: {},
}))

function reference(number: number, owner = 0, page = 2): Report['references'][number] {
  const paper = pair[owner]
  return {
    number, source: {
      source_id: 'src-' + owner, source_type: 'paper', library_id: paper.library_id,
      title: paper.title, content_hash: paper.sha256, canonical_url: null, retrieved_at: '',
    },
    evidence: {
      evidence_id: 'ev-' + number, source_id: 'src-' + owner, snapshot_id: 'snap-' + number,
      exact_span: '文𠮷', scope: 'full_text', locator: { start: 5, end: 7, page },
    },
  }
}

it('keeps reference numbers and page order for an exact original even with identical titles', () => {
  const refs = [reference(1, 1), reference(2, 0, 7), reference(3), reference(4)]
  delete refs[1].evidence.source_id
  const links = paperCitations(pair, refs)
  expect(links.get(pair[0].library_id)).toEqual([
    { id: 'ev-2', number: 2, page: 7 }, { id: 'ev-3', number: 3, page: 2 },
    { id: 'ev-4', number: 4, page: 2 },
  ])
  expect(links.get(pair[1].library_id)).toEqual([{ id: 'ev-1', number: 1, page: 2 }])
  expect(pair[0].cells).toEqual({})
  expect(paperCitations(pair, [])).toEqual(new Map())
})

it('omits mismatched versions, ambiguous identities, absent pages and inconsistent citations', () => {
  const ref = reference(1)
  for (const change of [
    { content_hash: pair[1].sha256 }, { library_id: pair[1].library_id }, { title: 'Other' },
    { content_hash: '' }, { source_id: 'different' }, { source_type: 'web' },
  ]) {
    expect(paperCitations(pair, [{ ...ref, source: { ...ref.source, ...change } }]).size).toBe(0)
  }
  for (const change of [
    { snapshot_id: '' }, { evidence_id: '' }, { source_id: 'different' }, { scope: 'abstract' },
    { exact_span: 'different' },
    ...[0, -1, 1.5, null, undefined].map(page => ({ locator: { page, start: 5, end: 7 } })),
  ]) {
    expect(paperCitations(pair, [{ ...ref, evidence: { ...ref.evidence, ...change } }]).size).toBe(0)
  }
  for (const change of [{ library_id: pair[0].library_id }, { sha256: pair[0].sha256 }]) {
    expect(paperCitations([pair[0], { ...pair[1], ...change }], [ref]).size).toBe(0)
  }
  const other = reference(2, 1)
  expect(paperCitations(pair, [ref, { ...other, number: 1 }]).size).toBe(0)
  other.evidence.evidence_id = ref.evidence.evidence_id
  expect(paperCitations(pair, [ref, other]).size).toBe(0)
})

it('shows the explanation only if a dimension or the shared conditions are unlisted', () => {
  const claim = { claim_id: 'f1', kind: 'fact', text: 'Claim', evidence_ids: ['ev-1'] }
  const cells = Object.fromEntries(Object.keys(dimensions).map(key => [key, claim]))
  const full = pair.map(paper => ({ ...paper, cells }))
  expect(hasUnlisted({ papers: full, conditions: claim })).toBe(false)
  expect(hasUnlisted({ papers: full, conditions: null })).toBe(true)
  expect(hasUnlisted({ papers: [full[0], pair[1]], conditions: claim })).toBe(true)
})
