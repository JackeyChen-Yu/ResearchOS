import type { FullTextResult, SearchHit } from './api'

const count = (value: number | undefined): value is number =>
  typeof value === 'number' && Number.isSafeInteger(value) && value >= 0

// The same substring can occur earlier inside a word or number. Use only the
// verified interval from the original snapshot, never excerpt.indexOf(term).
export function literalParts(hit: Partial<SearchHit>) {
  const { excerpt, start, end, literal_match: mark, matched_terms: terms } = hit
  if (!excerpt || !mark || !count(start) || !count(end) || !count(mark.start) || !count(mark.end)
      || !count(mark.occurrences) || !mark.occurrences || start > mark.start || mark.start >= mark.end
      || mark.end > end || !Array.isArray(terms) || terms.length !== 1) return null
  const chars = Array.from(excerpt)
  if (chars.length !== end - start) return null
  const from = mark.start - start
  const until = mark.end - start
  const text = chars.slice(from, until).join('')
  if (terms[0] !== text) return null
  return { before: chars.slice(0, from).join(''), text, after: chars.slice(until).join('') }
}

export function validLiteralPage(
  result: FullTextResult, offset: number, versions: Record<string, string | null>, prior?: FullTextResult,
) {
  const meta = result.literal_page
  // Legacy and ranked searches have no pagination. Never fall back to those
  // results when a user is paging through an existing literal search.
  if (!meta) return !prior && offset === 0
  if (!result.literal || !count(meta.limit) || !meta.limit || meta.limit > 10
      || !count(meta.offset) || meta.offset !== offset || !count(meta.pages) || meta.pages > result.pages
      || !count(meta.occurrences) || meta.occurrences < meta.pages || (offset > 0 && offset >= meta.pages)
      || result.hits.length !== Math.min(meta.limit, meta.pages - offset)) return false
  if (prior) {
    const base = prior.literal_page
    if (!base || prior.literal !== result.literal || base.limit !== meta.limit
        || base.pages !== meta.pages || base.occurrences !== meta.occurrences
        || Math.abs(base.offset - offset) !== meta.limit) return false
  }
  const key = (hit: SearchHit) => hit.paper_id + ':' + hit.page
  const seen = new Set(prior?.hits.map(key))
  return result.hits.every(hit => {
    if (!versions[hit.paper_id] || versions[hit.paper_id] !== hit.sha256 ||
        !count(hit.page) || !hit.page || seen.has(key(hit)) || !literalParts(hit)) return false
    seen.add(key(hit))
    return true
  })
}
