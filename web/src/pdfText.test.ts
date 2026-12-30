import { expect, test } from 'vitest'
import { citationRuns, countPageMatches, matchingRuns, pageHighlights, passage, searchKey } from './pdfText'

test('finds matches split across text runs and ignores spacing and soft hyphens', () => {
  const runs = ['A', 'ＬＬＭ ', '记', '忆\n', '研究', 'LLM记忆']
  expect(matchingRuns(runs, searchKey('LLM 记忆'))).toEqual([false, true, true, true, false, true])
  expect(searchKey('evi\u00addence')).toBe('evidence')
  expect(matchingRuns(['first', 'second'], '')).toEqual([false, false])
})

test('keeps overlapping matches and complete Unicode characters', () => {
  expect(matchingRuns(['a', 'a', 'a', 'b'], 'aa')).toEqual([true, true, true, false])
  expect(passage('文'.repeat(11999) + '📖')).toBe('文'.repeat(11999))
})

test('maps individual overlapping occurrences without replacing or splitting PDF text nodes', () => {
  const runs = ['aaa', 'b aa a']
  expect(countPageMatches(runs, 'aa')).toBe(4)
  expect(pageHighlights(runs, 'aa', 1).parts).toEqual([{ run: 0, from: 1, to: 3 }])
  expect(pageHighlights(runs, 'aa', 3).parts).toEqual([{ run: 1, from: 3, to: 6 }])
  expect(pageHighlights(runs, 'aa', 4).parts).toEqual([])
  expect(countPageMatches(runs, '')).toBe(0)
  expect(pageHighlights(runs, '', 0).parts).toEqual([])
})

test('one hit can cross runs, whitespace, ligatures and combining characters', () => {
  const runs = ['📖 Oﬃ', '  ', 'ce\u0301 \u00ad ﬁ', 'le', ' ＯＦＦＩＣÉ file']
  const key = searchKey('officé file')
  expect(countPageMatches(runs, key)).toBe(2)
  expect(pageHighlights(runs, key, 0)).toEqual({
    marked: [true, false, true, true, true],
    parts: [{ run: 0, from: 3, to: 5 }, { run: 2, from: 0, to: 7 }, { run: 3, from: 0, to: 2 }],
  })
  expect(pageHighlights(runs, key, 1).parts).toEqual([{ run: 4, from: 1, to: 12 }])
  expect(pageHighlights(runs, 'fi', 0).parts).toEqual([{ run: 0, from: 4, to: 5 }])
  expect(pageHighlights(runs, '📖', 0).parts).toEqual([{ run: 0, from: 0, to: 2 }])
})

test('marks only runs intersecting the unique whole citation across lines and repeated spaces', () => {
  const runs = ['前言', '章节  An', '  \n\t', 'ex', 'ample\u00a0', '中', '文说明', '结尾']
  expect(citationRuns(runs, ' An\n example    中 文 ')).toEqual([false, true, false, true, true, true, true, false])
  expect(citationRuns(['A', 'B', 'C'], 'B')).toEqual([false, true, false])
})

test('refuses incomplete, repeated, overlapping or keyword-only citation matches', () => {
  expect(citationRuns(['example', 'text'], 'example missing')).toBeNull()
  expect(citationRuns(['Same  words', '\nSame', 'words'], 'Same words')).toBeNull()
  expect(citationRuns(['a', 'aa'], 'aa')).toBeNull()
  expect(citationRuns(['paper'], ' \t\n')).toBeNull()
  expect(citationRuns(['Results 0.5'], 'results 0.5')).toBeNull()
  expect(citationRuns(['Results 0.5'], 'Results 05')).toBeNull()
})
