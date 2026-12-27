import { describe, expect, it } from 'vitest'
import type { SearchHit, SearchRanking, SearchRanks } from './api'
import { coverageNote, rankExplanation, visibleHits } from './searchRanks'

const ranking: SearchRanking = {
  method: 'rerank', pool: 10, limit: 5, bm25_pool: 4, embedding_pool: 8, shared_pool: 2,
  rrf_k: 60, rerank_ms: 3.1, coverage: true,
}
const ranks: SearchRanks = { display: 2, relevance: 7, bm25: null, embedding: 4, before_rerank: 3 }

describe('full text search ranks', () => {
  it('separates channel inclusion from reranking and coverage', () => {
    expect(rankExplanation(ranking, ranks)).toEqual([
      '未入关键词候选', '向量第 4', '重排前展示第 3', '重排相关性第 7', '展示第 2',
    ])
    expect(coverageNote(ranking, ranks)).toBe('跨论文覆盖前移')
    expect(coverageNote(ranking, { ...ranks, relevance: 1 })).toBe('跨论文覆盖后移')
    expect(coverageNote(ranking, { ...ranks, relevance: 2 })).toBe('')
    expect(coverageNote({ ...ranking, coverage: false }, ranks)).toBe('')
  })

  it('only explains enabled channels and avoids double counting BM25', () => {
    const bm: SearchRanking = { ...ranking, method: 'pdf_bm25', embedding_pool: null, shared_pool: null, rerank_ms: null, rrf_k: null }
    expect(rankExplanation(bm, { ...ranks, bm25: 7, embedding: null, before_rerank: null })).toEqual([
      'BM25 相关性第 7', '展示第 2',
    ])
    expect(rankExplanation({ ...ranking, method: 'rrf' }, { ...ranks, bm25: 3, embedding: null })).toEqual([
      'BM25 第 3', '未入向量候选', '融合相关性第 7', '展示第 2',
    ])
  })

  it('keeps original positions when filtering the same page number in two papers', () => {
    const hit: SearchHit = { title: 'T', page: 2, excerpt: 'text', paper_id: 'a', sha256: 'e'.repeat(64),
      start: 0, end: 4, matched_terms: [], ranks }
    const hits = [{ ...hit, paper_id: 'b', ranks: undefined }, hit]
    expect(visibleHits(hits, 'a')).toEqual([hit])
    expect(visibleHits(hits, 'a')[0].ranks?.display).toBe(2)
    expect(visibleHits(hits, 'c')).toEqual([])
    expect(visibleHits(hits, '')).toBe(hits)
  })
})
