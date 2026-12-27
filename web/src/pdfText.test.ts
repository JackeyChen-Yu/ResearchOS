import { expect, test } from 'vitest'
import { citationRuns, matchingRuns, passage, searchKey } from './pdfText'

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
