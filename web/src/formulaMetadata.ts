import type { PDFPageProxy } from 'pdfjs-dist/legacy/build/pdf.mjs'
import type { PdfLocation } from './api'
import { literalParts } from './literalLookup'

// Only complete long LaTeXiT records. Never parse markup or try to decode a
// payload. A cropped tag, arbitrary math, or an ordinary base64 string stays.
const record = /<latexit[ \t\r\n]+sha1_base64="[a-zA-Z0-9+/]{27}=">([a-zA-Z0-9+/]{256,}={0,2})<\/latexit>/g

function records(text: string) {
  if (!text.includes('<latexit')) return []
  return Array.from(text.matchAll(record)).filter(match => match[1].length % 4 === 0)
}

// Work on either side of the exact mark independently. When the mark itself
// touches a record the remaining slices are incomplete, so it stays intact.
export function excerptDisplay(location: PdfLocation, original = false) {
  const parts = literalParts(location)
  let folded = 0
  function display(text: string) {
    if (original) return text
    let start = 0
    let result = ''
    const matches = records(text)
    for (let i = 0; i < matches.length; i++) {
      const match = matches[i]
      result += text.slice(start, match.index)
      start = match.index + match[0].length
      let count = 1
      while (matches[i + 1]?.index === start) {
        start += matches[++i][0].length
        count++
      }
      result += count === 1 ? '〔公式编码〕' : '〔公式编码 × ' + count + '〕'
      folded += count
    }
    return result + text.slice(start)
  }
  const before = display(parts?.before ?? location.excerpt)
  const after = display(parts?.after ?? '')
  return { before, match: parts?.text, after, folded }
}

type TextContent = Awaited<ReturnType<PDFPageProxy['getTextContent']>>

// PDF.js splits the tag, whitespace and payload into separate text nodes.
// Mask only complete, isolated records whose visible glyphs are microscopic.
// Keep one entry per text item and a hard boundary where each record was,
// so searches cannot join two unrelated words or shift DOM Range offsets.
export function lookupRuns(content: Pick<TextContent, 'items'>) {
  const items = content.items.filter(item => 'str' in item)
  const runs = items.map(item => item.str)
  const matches = records(runs.join(''))
  let folded = 0
  let index = 0
  let offset = 0
  for (const match of matches) {
    while (index < items.length && offset < match.index) offset += items[index++].str.length
    if (offset !== match.index) continue
    const end = match.index + match[0].length
    const first = index
    let tiny = true
    while (index < items.length && offset < end) {
      const item = items[index++]
      if (item.str.trim() && !(item.height >= 0 && item.height < 0.01 && Math.abs(item.width) < 0.1)) tiny = false
      offset += item.str.length
    }
    if (tiny && offset === end) {
      runs.fill('', first, index)
      runs[first] = '\u0000'
      folded++
    }
  }
  return { runs, folded }
}
