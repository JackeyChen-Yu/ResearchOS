import type { SearchHit, SearchRanking, SearchRanks } from './api'

export function rankExplanation(r: SearchRanking, ranks: SearchRanks): string[] {
  const fields: string[] = []
  if (r.bm25_pool !== null && r.method !== 'pdf_bm25') {
    fields.push(ranks.bm25 === null ? '未入关键词候选' : 'BM25 第 ' + ranks.bm25)
  }
  if (r.embedding_pool !== null) {
    fields.push(ranks.embedding === null ? '未入向量候选' : '向量第 ' + ranks.embedding)
  }
  if (r.method === 'rerank' && ranks.before_rerank !== null) {
    fields.push('重排前展示第 ' + ranks.before_rerank)
  }
  const name = { pdf_bm25: 'BM25 相关性', bm25: '相关性', embedding: '相关性', rrf: '融合相关性', rerank: '重排相关性' }[r.method]
  fields.push(name + '第 ' + ranks.relevance)
  fields.push('展示第 ' + ranks.display)
  return fields
}

export function coverageNote(r: SearchRanking, ranks: SearchRanks) {
  if (!r.coverage || ranks.relevance === ranks.display) return ''
  return ranks.relevance > ranks.display ? '跨论文覆盖前移' : '跨论文覆盖后移'
}

export function visibleHits(hits: SearchHit[], paper: string) {
  return paper ? hits.filter(hit => hit.paper_id === paper) : hits
}
