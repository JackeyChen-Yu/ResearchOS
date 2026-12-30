import { ApiError, type FullTextResult, type LibraryPaper } from './api'

type Version = Pick<LibraryPaper, 'id' | 'pdf_sha256' | 'has_pdf'>

// A source saved from a catalog has no expected PDF. For a selected PDF in
// a report, null means the old report lacks a verifiable version.
export interface LibraryTarget { id: string; expectedPdf?: string | null }

export function targetIssue(target: LibraryTarget, available: Version[]) {
  const entry = available.find(item => item.id === target.id)
  if (!entry) return '报告对应的论文已不在本机论文库。'
  if (target.expectedPdf === undefined) return ''
  if (!target.expectedPdf || !/^[a-f0-9]{64}$/.test(target.expectedPdf)) return '无法核对报告所用的 PDF 版本。'
  if (!entry.has_pdf || entry.pdf_sha256 !== target.expectedPdf) return '报告所用的 PDF 已被更换或移除。'
  return ''
}

// A local lookup has its own scope. Never silently adopt a new PDF at the same
// library ID after a refresh, or draw on a different scope from a paid draft.
export function retainedSelection(before: Version[], available: Version[]) {
  const versions = new Map(available.filter(item => item.has_pdf).map(item => [item.id, item.pdf_sha256]))
  return before.filter(item => item.pdf_sha256 && versions.get(item.id) === item.pdf_sha256).map(item => item.id)
}

// The automatic route can return either ranked passages or literal pages.
// Both must point to selected, unchanged PDFs, including after a page retry.
export function matchesLookupScope(
  page: FullTextResult, versions: Record<string, string | null>, previous?: FullTextResult,
) {
  return !!page && Number.isSafeInteger(page.total_pages) && Number.isSafeInteger(page.pages) &&
    page.total_pages >= page.pages && page.pages >= 0 && Array.isArray(page.hits) &&
    (!previous || previous.pages === page.pages && previous.total_pages === page.total_pages) &&
    page.hits.every(hit => !!hit && !!versions[hit.paper_id] && hit.sha256 === versions[hit.paper_id] &&
      Number.isSafeInteger(hit.page) && hit.page > 0 && hit.page <= page.total_pages)
}

// A disconnected read, busy engine or temporary server failure may be retried
// explicitly. Invalid responses and version conflicts invalidate the old batch.
export function retryableLookup(reason: unknown) {
  return reason instanceof ApiError
    ? [408, 429, 502, 503, 504].includes(reason.status)
    : reason instanceof TypeError
}
