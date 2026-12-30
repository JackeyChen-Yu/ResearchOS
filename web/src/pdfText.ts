import type { PDFPageProxy } from 'pdfjs-dist/legacy/build/pdf.mjs'

export function plainPageText(content: Awaited<ReturnType<PDFPageProxy['getTextContent']>>): string {
  return content.items.map(item => 'str' in item ? item.str + (item.hasEOL ? '\n' : '') : '').join('').trim()
}

// PDF text runs can split a word across several spans, including in CJK documents.
export function searchKey(text: string): string {
  return text.normalize('NFKC').toLowerCase().replace(/[\s\u00ad]+/gu, '')
}

// Scan and render the same normalized PDF.js items. Count overlaps (e.g. aa in aaa)
// without keeping every position from every page alive while reading.
function occurrences(text: string, key: string, wanted?: number) {
  let count = 0
  let start = -1
  for (let i = key ? text.indexOf(key) : -1; i >= 0; i = text.indexOf(key, i + 1)) {
    if (count === wanted) start = i
    count++
  }
  return { count, start }
}

export function countPageMatches(runs: string[], key: string): number {
  return occurrences(runs.map(searchKey).join(''), key).count
}

type MatchPart = { run: number; from: number; to: number }
const graphemes = new Intl.Segmenter(undefined, { granularity: 'grapheme' })

// Map normalized UTF-16 offsets back to a DOM Range. A match inside a ligature,
// surrogate pair or composed accent should mark the whole printed character.
function originalPart(run: number, text: string, left: number, right: number): MatchPart | null {
  let offset = 0
  let from = -1
  for (const { segment, index } of graphemes.segment(text)) {
    const length = searchKey(segment).length
    if (!length) continue
    offset += length
    if (from < 0 && offset > left) from = index
    if (from >= 0 && offset >= right) return { run, from, to: index + segment.length }
  }
  return null
}

export function pageHighlights(runs: string[], key: string, current?: number) {
  const pieces = runs.map(searchKey)
  const text = pieces.join('')
  const start = current === undefined ? -1 : occurrences(text, key, current).start
  const end = start + key.length
  const parts: MatchPart[] = []
  let found = key ? text.indexOf(key) : -1
  let offset = 0
  const marked = pieces.map((piece, run) => {
    while (found >= 0 && found + key.length <= offset) found = text.indexOf(key, found + 1)
    const next = offset + piece.length
    if (piece && start >= 0 && offset < end && next > start) {
      const part = originalPart(run, runs[run], Math.max(0, start - offset), Math.min(end, next) - offset)
      if (part) parts.push(part)
    }
    offset = next
    return !!piece && found >= 0 && found < next
  })
  return { marked, parts }
}

export function matchingRuns(runs: string[], key: string): boolean[] {
  return pageHighlights(runs, key).marked
}

// PDF.js can expand Latin printing ligatures preserved by the snapshot.
// Never use full NFKC here: it can also change exponents, units and numbers.
const ligatures = ['ff', 'fi', 'fl', 'ffi', 'ffl', 'st', 'st']
function letters(glyph: string) {
  return ligatures[glyph.charCodeAt(0) - 0xfb00] ?? glyph
}

export function citationRuns(runs: string[], excerpt: string): boolean[] | null {
  const compact = (text: string) => text.replace(/\s+/gu, '')
  const expand = (text: string) => text.replace(/[\uFB00-\uFB06]/gu, letters)
  const key = expand(compact(excerpt))
  if (!key) return null
  const pieces = runs.map(compact)
  const page = expand(pieces.join(''))
  const start = page.indexOf(key)
  if (start < 0 || page.indexOf(key, start + 1) >= 0) return null
  const end = start + key.length
  // Search offsets are in expanded UTF-16 text. Walk original code points
  // to map them back to the text layer, never matching part of a ligature.
  const marks: boolean[] = []
  let offset = 0
  for (const piece of pieces) {
    let marked = false
    for (const glyph of piece) {
      const next = offset + letters(glyph).length
      if (offset < end && next > start) {
        if (offset < start || next > end) return null
        marked = true
      }
      offset = next
    }
    marks.push(marked)
  }
  return marks
}

export function passage(text: string): string {
  // Keep a complete Unicode character at the API boundary.
  return text.trim().slice(0, 12000).replace(/[\uD800-\uDBFF]$/, '')
}
