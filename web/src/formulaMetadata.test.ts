import { expect, it } from 'vitest'
import { excerptDisplay, lookupRuns } from './formulaMetadata'
import { countPageMatches, pageHighlights } from './pdfText'
import type { SearchHit } from './api'

const tag = '<latexit sha1_base64="' + 'A'.repeat(27) + '=">' + 'abcd'.repeat(112) + '</latexit>'
const tiny = (str: string) => ({ str, width: 0.00002, height: 0.0000002, hasEOL: false,
  dir: 'ltr', transform: [1, 0, 0, 1, 0, 0], fontName: 'tiny' })
const visible = (str: string) => ({ ...tiny(str), width: 12, height: 8 })
const location = { paper_id: 'p', sha256: 'a'.repeat(64), title: 'Paper', page: 1 }

it('ignores only complete, long formula records and preserves a boundary between surrounding text', () => {
  const strings = ['Before', '<latexit', ' ', tag.slice(9), tag, 'After ﬁ', 'rst', 'abcd']
  const items = strings.map((str, i) => i >= 1 && i <= 4 ? tiny(str) : visible(str))
  const { runs, folded } = lookupRuns({ items })
  expect(folded).toBe(2)
  expect(countPageMatches(runs, 'latexit')).toBe(0)
  expect(countPageMatches(runs, 'beforeafter')).toBe(0)
  expect(countPageMatches(runs, 'abcd')).toBe(1)
  expect(pageHighlights(runs, 'first', 0).parts).toEqual([
    { run: 5, from: 6, to: 7 }, { run: 6, from: 0, to: 3 },
  ])
  expect(items.map(item => item.str)).toEqual(strings)
})

it('keeps visible, mixed, incomplete, short and malformed records searchable', () => {
  for (const items of [[visible(tag)], [tiny('2x=' + tag)], [tiny(tag + 'x²')],
    [tiny('<latexit '), visible(tag.slice(9))], [tiny(tag.slice(0, -1))],
    [tiny(tag.replace('abcd'.repeat(112), 'AQ=='))], [tiny(tag.replace('abcd', 'a+b'))],
    [tiny(tag.replace('abcd', 'α=π²'))], [tiny(tag.replace('sha1_base64', 'other'))]]) {
    expect(lookupRuns({ items })).toEqual({ runs: items.map(item => item.str), folded: 0 })
  }
})

it('unfolds exact original text and never hides a record intersecting a literal match', () => {
  const excerpt = '🧪 ' + tag + ' value ' + tag + ' π²'
  function marked(term: string): SearchHit {
    const start = Array.from(excerpt.slice(0, excerpt.indexOf(term))).length
    return { ...location, excerpt, start: 0, end: Array.from(excerpt).length, matched_terms: [term],
      literal_match: { start, end: start + term.length, occurrences: 1 } }
  }
  const display = excerptDisplay(marked('value'))
  expect(display).toEqual({ before: '🧪 〔公式编码〕 ', match: 'value', after: ' 〔公式编码〕 π²', folded: 2 })
  const raw = excerptDisplay(marked('value'), true)
  expect(raw.before + raw.match + raw.after).toBe(excerpt)
  const code = excerptDisplay(marked('sha1'))
  expect(code.folded).toBe(1)
  expect(code.before + code.match + code.after).toContain(tag)
  expect(excerptDisplay({ ...location, excerpt: tag.repeat(4) + 'x²' })).toMatchObject({
    before: '〔公式编码 × 4〕x²', folded: 4,
  })
  expect(excerptDisplay({ ...location, excerpt: 'x² + y²' }).before).toBe('x² + y²')
})
