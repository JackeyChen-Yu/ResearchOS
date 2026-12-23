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

export function passage(text: string): string {
  // Keep a complete Unicode character at the API boundary.
  return text.trim().slice(0, 12000).replace(/[\uD800-\uDBFF]$/, '')
}
