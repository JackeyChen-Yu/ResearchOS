import type { FullTextResult, RetrievalMode, SearchHit } from './api'

export const methodNames: Record<RetrievalMode, string> = {
  baseline: 'BM25', embedding: 'E5 向量', rrf: 'RRF 融合', rerank: '交叉编码器重排',
}

export interface ComparedHit {
  key: string
  hit: SearchHit
  base: number | null
  alternative: number | null
  change: 'entered' | 'left' | 'moved' | 'stayed'
}

export function spanKey(hit: SearchHit) {
  return JSON.stringify([hit.paper_id, hit.sha256, hit.page, hit.start, hit.end])
}

function index(result: FullTextResult, mode: RetrievalMode, versions: Record<string, string | null>) {
  const info = result.ranking
  const expected = mode === 'baseline' ? 'pdf_bm25' : mode
  if (!info || info.method !== expected || !Number.isInteger(info.limit) || info.limit < 1 ||
    !Number.isInteger(info.pool) || info.pool < 0 || result.hits.length !== Math.min(info.limit, info.pool)) return
  const positions = new Map<string, number>()
  for (const [i, hit] of result.hits.entries()) {
    const id = spanKey(hit)
    if (positions.has(id) || !hit.sha256 || versions[hit.paper_id] !== hit.sha256 ||
      hit.ranks?.display !== i + 1 || !Number.isInteger(hit.start) || !Number.isInteger(hit.end) ||
      !Number.isInteger(hit.page) || hit.page < 1 || hit.start < 0 || hit.end <= hit.start) return
    positions.set(id, i + 1)
  }
  return positions
}

/** Compare displayed windows only. Neither candidate recall nor relevance is inferred. */
export function compareSearch(
  original: FullTextResult, current: FullTextResult,
  originalMode: RetrievalMode, currentMode: RetrievalMode,
  versions: Record<string, string | null>,
) {
  const first = index(original, originalMode, versions)
  const second = index(current, currentMode, versions)
  if (!first || !second || originalMode === currentMode || original.ranking?.limit !== current.ranking?.limit ||
    original.total_pages !== current.total_pages || original.pages !== current.pages ||
    original.ranking?.coverage !== current.ranking?.coverage) return
  const rows: ComparedHit[] = []
  for (const hit of current.hits) {
    const key = spanKey(hit)
    const base = first.get(key) ?? null
    const alternative = second.get(key)!
    if (base && original.hits[base - 1].excerpt !== hit.excerpt) return
    rows.push({ key, hit, base, alternative, change: !base ? 'entered' : base === alternative ? 'stayed' : 'moved' })
  }
  for (const hit of original.hits) {
    const key = spanKey(hit)
    if (!second.has(key)) rows.push({ key, hit, base: first.get(key)!, alternative: null, change: 'left' })
  }
  const page = (hit: SearchHit) => JSON.stringify([hit.paper_id, hit.sha256, hit.page])
  const before = new Set(original.hits.map(page))
  const after = new Set(current.hits.map(page))
  const newPages = [...after].filter(p => !before.has(p)).length
  const shared = first.size + second.size - rows.length
  return { rows, shared, newPages, entered: second.size - shared, left: first.size - shared,
    moved: rows.filter(r => r.change === 'moved').length }
}
