import type { ReadingHistory, ReadingSuggestion, ReadingSuggestions } from './api'
import { displayTitle } from './libraryIdentity'

export interface ReadingRow extends ReadingSuggestion {
  selected: boolean
  draft: string
  additional?: boolean
  previous?: boolean
}

// Do not reuse a different report's candidates, or infer a version from list order.
export function readingRows(data: ReadingSuggestions, runId: string, question: string): ReadingRow[] {
  if (data?.run_id !== runId || data.question !== question || !Array.isArray(data.suggestions) ||
      (data.other_candidates !== undefined && !Array.isArray(data.other_candidates))) {
    throw new Error('选读建议与当前报告不匹配')
  }
  const all = [...data.suggestions, ...(data.other_candidates ?? [])]
  if (new Set(all.map(row => row.work_id)).size !== all.length) throw new Error('候选论文标识重复')
  return all.map((row, index) => {
    const prefill = row.can_prefill === true && (row.version_status === 'pinned' || row.version_status === 'doi')
    return { ...row, additional: index >= data.suggestions.length, selected: false, draft: prefill ? row.identifier ?? '' : '' }
  })
}

export type ReadingFilter = 'all' | 'uncited' | 'metadata' | 'version' | 'conflict' | 'original' | 'counterexample' | 'previous'

export function matchingPapers(rows: ReadingRow[], query: string, filter: ReadingFilter) {
  const parts = query.trim().normalize('NFKC').toLowerCase().split(/\s+/)
  return rows.filter(row => {
    if (filter === 'previous' && !row.previous) return false
    if (filter === 'uncited' && !(row.cited === false && row.material !== 'metadata')) return false
    if (filter === 'metadata' && row.material !== 'metadata') return false
    if (filter === 'version' && row.can_prefill) return false
    if (filter === 'conflict' && !row.conflict) return false
    if ((filter === 'counterexample' || filter === 'original') && !row.search_intents?.includes(filter)) return false
    const corpus = [displayTitle(row.title), ...row.identifiers].join(' ').normalize('NFKC').toLowerCase()
    return parts.every(part => corpus.includes(part))
  })
}

// Compare versionless identities before drafting. The server checks all identifiers again on submission.
function identity(raw: string) {
  if (raw.length > 512 || /[\r\n]/.test(raw)) return
  let id = raw.trim().toLowerCase().replace(/^doi:\s*/, '')
  try { id = decodeURIComponent(id).toLowerCase() } catch { return }
  const alias = /^(?:10\.48550\/arxiv\.|arxiv:\s*)/
  const arxivOnly = alias.test(id)
  id = id.replace(alias, '')
  const match = /^(\d{4}\.\d{4,5}|[a-z][a-z.-]*\/\d{7})(v[1-9]\d{0,5})?$/.exec(id)
  if (match && match[1].length <= 80) return { key: match[1], needsVersion: !match[2] }
  if (!arxivOnly && id.length <= 496 && /^10\.\d{4,9}\/[^\s,|\\]+$/.test(id)) return { key: id, needsVersion: false }
}

// Bind a local history lookup to the inventory still visible in this workbench.
// Existing edits and selected rows are intentionally outside the digest.
export async function historyRows(data: ReadingHistory, current: ReadingRow[], runId: string, question: string) {
  const invalid = new Error('选读历史与当前报告不匹配')
  if (data?.run_id !== runId || !Array.isArray(data.suggestions) || !Array.isArray(data.warnings)) throw invalid
  if (!data.previous_policy && data.suggestions.length === 0) return []
  const inventory = current.map(row => [row.work_id, row.title, row.identifiers])
  const input = new TextEncoder().encode(JSON.stringify([runId, question, inventory]))
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', input))
  if (Array.from(digest, b => b.toString(16).padStart(2, '0')).join('') !== data.context ||
      !data.fingerprint || !/^[0-9a-f]{64}$/.test(data.fingerprint) ||
      !data.previous_finished_at || !Number.isFinite(Date.parse(data.previous_finished_at)) ||
      !data.previous_policy || !/^topic-search-v[1-9]\d{0,3}$/.test(data.previous_policy) ||
      !/^topic-search-v[1-9]\d{0,3}$/.test(data.current_policy)) throw invalid
  const works = new Set(current.map(row => row.work_id))
  const aliases = new Set(current.flatMap(row => row.identifiers.map(id => identity(id)?.key)))
  return data.suggestions.map(row => {
    const id = row.identifier
    if (!id || !id.startsWith('arxiv:') || identity(id)?.needsVersion !== false ||
        !row.can_prefill || row.version_status !== 'pinned' || row.pinned || !row.cited ||
        works.has(row.work_id) || !row.identifiers.includes(id)) throw invalid
    works.add(row.work_id)
    for (const alias of row.identifiers) {
      const key = identity(alias)?.key
      if (!key || aliases.has(key)) throw invalid
      aliases.add(key)
    }
    return { ...row, previous: true, additional: true, selected: false, draft: id }
  })
}

export function selectionProblem(selected: ReadingRow[]) {
  if (selected.length > 3) return '每次最多选 3 篇论文。'
  const seen = new Set<string>()
  for (const row of selected) {
    if (row.previous && row.draft !== row.identifier) return '上次引用的版本已变化，请重新核对。'
    const paper = identity(row.draft)
    if (!paper) return '请为每篇所选论文填写有效的 arXiv ID 或 DOI。'
    if (paper.needsVersion && row.version_status === 'multiple') return '有多个候选版本，请在 arXiv ID 末尾写明版本号。'
    const aliases = new Set([paper.key])
    if (row.previous) for (const alias of row.identifiers) {
      const key = identity(alias)?.key
      if (key) aliases.add(key)
    }
    for (const key of aliases) {
      if (seen.has(key)) return '所选标识指向同一篇论文，请只保留一个版本。'
      seen.add(key)
    }
  }
  return ''
}
