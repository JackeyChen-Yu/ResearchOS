import { expect, it } from 'vitest'
import { ApiError, type FullTextResult } from './api'
import { matchesLookupScope, retainedSelection, retryableLookup, targetIssue } from './localLookup'

const first = { id: 'a', has_pdf: true, pdf_sha256: '1'.repeat(64) }
const second = { id: 'b', has_pdf: true, pdf_sha256: '2'.repeat(64) }
const versions = { a: first.pdf_sha256, b: second.pdf_sha256 }
const hit = { paper_id: 'a', sha256: first.pdf_sha256, title: 'Paper', page: 2, excerpt: 'Result',
  start: 0, end: 6, matched_terms: ['Result'] }
const page: FullTextResult = { pages: 3, total_pages: 4, hits: [hit] }

it('pins a report jump to the exact entry and PDF but still permits opening saved metadata', () => {
  const expected = { id: first.id, expectedPdf: first.pdf_sha256 }
  expect(targetIssue(expected, [second, first])).toBe('')
  expect(targetIssue(expected, [{ ...first, id: second.id }])).toContain('不在')
  expect(targetIssue(expected, [{ ...first, pdf_sha256: second.pdf_sha256 }])).toContain('更换')
  expect(targetIssue(expected, [{ ...first, has_pdf: false }])).toContain('移除')
  for (const expectedPdf of ['', null, 'malformed']) {
    expect(targetIssue({ id: first.id, expectedPdf }, [first])).toContain('无法核对')
  }
  expect(targetIssue({ id: first.id }, [{ ...first, has_pdf: false, pdf_sha256: null }])).toBe('')
})

it('retains only selected, unchanged PDF files even if the catalog reordered or added papers', () => {
  const selection = [first, second]
  expect(retainedSelection(selection, [second, first])).toEqual(['a', 'b'])
  expect(retainedSelection([second], [second, first])).toEqual(['b'])
  for (const replacement of [{ ...first, pdf_sha256: second.pdf_sha256 },
    { ...first, pdf_sha256: null }, { ...first, has_pdf: false }]) {
    expect(retainedSelection(selection, [replacement, second])).toEqual(['b'])
  }
  expect(retainedSelection(selection, [])).toEqual([])
  expect(retainedSelection([], [first, second])).toEqual([])
})

it('checks selected PDF identity even for ranked results that have no literal pagination', () => {
  expect(matchesLookupScope(page, versions)).toBe(true)
  expect(matchesLookupScope({ ...page, hits: [] }, versions)).toBe(true)
  for (const mismatch of [{ paper_id: 'unknown' }, { paper_id: 'b' }, { sha256: second.pdf_sha256 },
    { page: 0 }, { page: 5 }]) {
    expect(matchesLookupScope({ ...page, hits: [hit, { ...hit, ...mismatch }] }, versions)).toBe(false)
  }
  expect(matchesLookupScope(page, { a: null })).toBe(false)
  expect(matchesLookupScope(page, versions, { ...page, pages: 2 })).toBe(false)
  expect(matchesLookupScope(page, versions, { ...page, total_pages: 5 })).toBe(false)
})

it('only offers same-page retries for transport failures, not version or ranking conflicts', () => {
  for (const status of [408, 429, 502, 503, 504]) expect(retryableLookup(new ApiError(status, 'busy'))).toBe(true)
  for (const status of [0, 403, 404, 409, 422, 499, 500]) expect(retryableLookup(new ApiError(status, 'bad'))).toBe(false)
  expect(retryableLookup(new TypeError('network'))).toBe(true)
  expect(retryableLookup(new Error('snapshot mismatch'))).toBe(false)
})
