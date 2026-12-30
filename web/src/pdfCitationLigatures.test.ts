import { expect, test } from 'vitest'
import { citationRuns } from './pdfText'

test('locates a complete ligature in either direction and only marks original text nodes', () => {
  const forms = ['ff', 'fi', 'fl', 'ffi', 'ffl', 'st', 'st']
  for (const [index, letters] of forms.entries()) {
    const glyph = String.fromCodePoint(0xfb00 + index)
    expect(citationRuns(['Before', 'x' + glyph, '\n', 'y', 'After'], 'x' + letters + 'y'))
      .toEqual([false, true, false, true, false])
    expect(citationRuns(['𠀀', ...letters, '💡', '后'], glyph + '💡'))
      .toEqual([false, ...Array(letters.length).fill(true), true, false])
  }
})

test('keeps offset alignment across multiple expansions, supplementary characters and run boundaries', () => {
  const runs = ['ﬁ', 'ﬃ', '𠀀𝒳', ' ', '🙂', 'ﬂ', 'o', 'w', '𝟠', 'ﬁend']
  expect(citationRuns(runs, '🙂flow𝟠')).toEqual([false, false, false, false, true, true, true, true, true, false])
  expect(citationRuns(runs, 'ﬁend')).toEqual([false, false, false, false, false, false, false, false, false, true])
  expect(citationRuns(['pre-', 'trained', 'ﬁne-', 'tuned', 'on'], 'trained fine-\ntuned'))
    .toEqual([false, true, true, true, false])
})

test('refuses cropped glyphs and repeats, including repeats introduced by expansion', () => {
  expect(citationRuns(['ofi', 'of', 'ﬁ'], 'ofﬁ')).toEqual([false, true, true])
  expect(citationRuns(['office', 'oﬃce'], 'oﬃce')).toBeNull()
  expect(citationRuns(['ff', 'ﬀ'], 'ﬀ')).toBeNull()
  expect(citationRuns(['Qﬃx'], 'Qff')).toBeNull()
  expect(citationRuns(['Qﬃx'], 'fix')).toBeNull()
  expect(citationRuns(['🙂x'], '\uDE42x')).toBeNull()
})

test('never folds case, punctuation, mathematical symbols, regular hyphens or formatting numbers', () => {
  for (const [page, quote] of [
    ['ﬁne-tuned', 'Fine-tuned'], ['ﬁne-tuned', 'finetuned'], ['ﬁ0.5', 'fi05'],
    ['ﬁx²', 'fix2'], ['W₀', 'W0'], ['𝜇', 'μ'], ['０.５', '0.5'], ['①', '1'],
    ['㎏', 'kg'], ['a−b', 'a-b'], ['ﬁ', 'fI'],
  ]) expect(citationRuns([page], quote)).toBeNull()
})
