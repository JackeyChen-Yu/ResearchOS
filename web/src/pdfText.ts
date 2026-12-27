import type { PDFPageProxy } from 'pdfjs-dist/legacy/build/pdf.mjs'

export function plainPageText(content: Awaited<ReturnType<PDFPageProxy['getTextContent']>>): string {
  return content.items.map(item => 'str' in item ? item.str + (item.hasEOL ? '\n' : '') : '').join('').trim()
}

// PDF text runs can split a word across several spans, including in CJK documents.
export function searchKey(text: string): string {
  return text.normalize('NFKC').toLowerCase().replace(/[\s\u00ad]+/gu, '')
}

export function matchingRuns(runs: string[], key: string): boolean[] {
  const pieces = runs.map(searchKey)
  const text = pieces.join('')
  let found = key ? text.indexOf(key) : -1
  let offset = 0
  return pieces.map(piece => {
    while (found >= 0 && found + key.length <= offset) found = text.indexOf(key, found + 1)
    offset += piece.length
    return !!piece && found >= 0 && found < offset
  })
}

// PDF.js and the server can disagree on line breaks and spaces. Keep every
// other character, including case and punctuation, and reject overlapping repeats.
export function citationRuns(runs: string[], excerpt: string): boolean[] | null {
  const compact = (text: string) => text.replace(/\s+/gu, '')
  const key = compact(excerpt)
  if (!key) return null
  const pieces = runs.map(compact)
  const page = pieces.join('')
  const start = page.indexOf(key)
  if (start < 0 || page.indexOf(key, start + 1) >= 0) return null
  const end = start + key.length
  let offset = 0
  return pieces.map(piece => {
    const left = offset
    offset += piece.length
    return !!piece && left < end && offset > start
  })
}

export function passage(text: string): string {
  // Keep a complete Unicode character at the API boundary.
  return text.trim().slice(0, 12000).replace(/[\uD800-\uDBFF]$/, '')
}
