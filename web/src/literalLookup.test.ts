import { describe, expect, it } from 'vitest'
import type { FullTextResult, SearchHit } from './api'
import { literalParts, validLiteralPage } from './literalLookup'

const versions = { a: '1'.repeat(64), b: '2'.repeat(64) }
const sample = '🧪ﬁ 195.3% 95.3% 九'
const hit: SearchHit = {
  paper_id: 'a', sha256: versions.a, page: 1, title: 'A', excerpt: sample, matched_terms: ['95.3%'],
  start: 101, end: 101 + Array.from(sample).length,
  literal_match: { start: 111, end: 116, occurrences: 1 },
}
function page(offset: number): FullTextResult {
  return {
    literal: 'number', pages: 20, total_pages: 22,
    literal_page: { limit: 2, offset, pages: 5, occurrences: 7 },
    hits: Array.from({ length: Math.min(5 - offset, 2) }, (_, i) => ({ ...hit, page: offset + i + 1 })),
  }
}

describe('snapshot-bound literal previews', () => {
  it('marks only the designated code point interval, even after a surrogate pair and a ligature', () => {
    expect(literalParts(hit)).toEqual({ before: '🧪ﬁ 195.3% ', text: '95.3%', after: ' 九' })
    const excerpt = '🧪 classiﬁcation\nDATA'
    expect(literalParts({
      ...hit, start: 0, end: Array.from(excerpt).length, excerpt, matched_terms: ['classiﬁcation\nDATA'],
      literal_match: { start: 2, end: Array.from(excerpt).length, occurrences: 1 },
    })).toEqual({ before: '🧪 ', text: 'classiﬁcation\nDATA', after: '' })
  })
  it('never guesses a substring for older, missing or inconsistent coordinates', () => {
    for (const change of [
      { literal_match: undefined }, { start: 104 }, { end: hit.end + 1 }, { matched_terms: [] },
      { matched_terms: ['5.3%'] }, { literal_match: { start: 111, end: 102, occurrences: 2 } },
    ]) expect(literalParts({ ...hit, ...change })).toBeNull()
  })

  it('accepts consecutive pages in either direction and old single-page responses', () => {
    expect(validLiteralPage(page(0), 0, versions)).toBe(true)
    expect(validLiteralPage(page(2), 2, versions, page(0))).toBe(true)
    expect(validLiteralPage(page(4), 4, versions, page(2))).toBe(true)
    expect(validLiteralPage(page(2), 2, versions, page(4))).toBe(true)
    const old = { ...page(0), literal_page: undefined }
    expect(validLiteralPage(old, 0, versions)).toBe(true)
    expect(validLiteralPage(old, 0, versions, page(2))).toBe(false)
  })

  it('rejects wrong files, duplicates, pages from different searches and shifted totals', () => {
    expect(validLiteralPage(page(0), 0, { a: versions.b })).toBe(false)
    expect(validLiteralPage({ ...page(0), hits: [hit, hit] }, 0, versions)).toBe(false)
    expect(validLiteralPage({ ...page(2), hits: page(0).hits }, 2, versions, page(0))).toBe(false)
    expect(validLiteralPage({ ...page(2), literal: 'phrase' }, 2, versions, page(0))).toBe(false)
    expect(validLiteralPage(page(2), 0, versions)).toBe(false)
    const changed = page(2)
    changed.literal_page!.occurrences++
    expect(validLiteralPage(changed, 2, versions, page(0))).toBe(false)
  })
})
