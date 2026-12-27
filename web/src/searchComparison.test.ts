import { describe, it, expect } from 'vitest'
import { compareSearch } from './searchComparison'
import type { FullTextResult, SearchHit } from './api'

const versions = { one: 'a'.repeat(64), two: 'b'.repeat(64) }

function fragment(start: number, paper: keyof typeof versions = 'one'): SearchHit {
  return { paper_id: paper, sha256: versions[paper], title: 'same', page: 1, excerpt: 'same',
    matched_terms: [], start, end: start + 4 }
}

function data(hits: SearchHit[], method: 'pdf_bm25' | 'rrf' = 'pdf_bm25'): FullTextResult {
  return { total_pages: 2, pages: 2, ranking: { method, limit: 8, pool: hits.length, coverage: true,
    bm25_pool: hits.length, embedding_pool: null, shared_pool: null, rrf_k: null, rerank_ms: null },
    hits: hits.map((hit, i) => ({ ...hit, ranks: { display: i + 1, relevance: i + 1, bm25: null, embedding: null, before_rerank: null } })) }
}

const compare = (a: FullTextResult, b: FullTextResult) => compareSearch(a, b, 'baseline', 'rrf', versions)

describe('comparing two local lists', () => {
  it('matches by version and exact intervals, preserving the second order followed by exits', () => {
    const a = data([fragment(0), fragment(5), fragment(10), fragment(0, 'two')])
    const b = data([fragment(0, 'two'), fragment(5), fragment(11)], 'rrf')
    const result = compare(a, b)!
    expect(result).toMatchObject({ shared: 2, left: 2, entered: 1, moved: 1, newPages: 0 })
    expect(result.rows.map(r => [r.change, r.base, r.alternative])).toEqual([
      ['moved', 4, 1], ['stayed', 2, 2], ['entered', null, 3], ['left', 1, null], ['left', 3, null],
    ])
    expect(a.hits.map(h => h.start)).toEqual([0, 5, 10, 0])
  })

  it('counts empty results separately from an invalid comparison', () => {
    const a = data([])
    const b = data([fragment(3)], 'rrf')
    expect(compare(a, b)).toMatchObject({ entered: 1, shared: 0, left: 0, newPages: 1 })
    expect(compare(a, data([], 'rrf'))?.rows).toEqual([])
    expect(compare(data([fragment(3)]), data([], 'rrf'))?.left).toBe(1)
  })

  it('rejects stale, ambiguous, incomplete and misaligned lists', () => {
    const first = data([fragment(1)])
    const second = data([fragment(1)], 'rrf')
    for (const changed of [
      { sha256: 'x' }, { paper_id: 'outside' }, { excerpt: 'different' }, { page: 0 }, { end: 0 },
    ]) expect(compare(first, data([{ ...fragment(1), ...changed }], 'rrf'))).toBeUndefined()
    expect(compare(first, data([fragment(1), fragment(1)], 'rrf'))).toBeUndefined()
    expect(compare(first, { ...second, ranking: undefined })).toBeUndefined()
    expect(compare(first, { ...second, pages: 1 })).toBeUndefined()
    expect(compare(first, { ...second, hits: [] })).toBeUndefined()
    expect(compare(first, first)).toBeUndefined()
    second.hits[0].ranks!.display = 7
    expect(compare(first, second)).toBeUndefined()
  })
})
