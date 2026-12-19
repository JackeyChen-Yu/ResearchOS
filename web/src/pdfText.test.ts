import { expect, test } from 'vitest'
import { matchingRuns, passage, searchKey } from './pdfText'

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
