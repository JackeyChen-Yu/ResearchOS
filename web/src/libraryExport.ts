import type { LibraryPaper } from './api'

// Match the server's catalog snapshot, including pages omitted from editor revisions.
// Never put a title, a note or the list of paper IDs in a download URL.
export async function exportRevision(papers: Pick<LibraryPaper, 'revision' | 'page'>[]) {
  if (!papers.length) throw new Error('论文库暂无可导出的内容。')
  const rows = papers.map(({ revision, page }) => {
    if (!revision || !/^[a-f0-9]{64}$/.test(revision) || !Number.isSafeInteger(page) || page < 1) {
      throw new Error('无法核对论文版本，请刷新论文库后再试。')
    }
    return revision + ':' + page
  })
  const bytes = new TextEncoder().encode(rows.sort().join('\n'))
  const hash = await crypto.subtle.digest('SHA-256', bytes)
  return Array.from(new Uint8Array(hash), byte => byte.toString(16).padStart(2, '0')).join('')
}
