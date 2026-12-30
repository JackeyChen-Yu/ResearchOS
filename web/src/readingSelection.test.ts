import { expect, test } from 'vitest'
import type { ReadingSuggestion } from './api'
import { matchingPapers, readingRows, selectionProblem } from './readingSelection'

const paper: ReadingSuggestion = {
  work_id: 'w1', title: 'Example', material: 'abstract', version_status: 'pinned', pinned: false,
  identifier: 'arxiv:2401.12345v2', identifiers: ['arxiv:2401.12345v2'], can_prefill: true,
  conflict: false, reason: 'Found twice', warning: null,
}
const payload = { run_id: 'one', question: 'Question', suggestions: [paper] }
const row = (draft: string) => ({ ...paper, selected: true, draft })

test('inventory search spans identifiers, query purpose and archived citation state', () => {
  const extra = { ...paper, work_id: 'more', title: 'ＲＡＧ study', cited: false,
    search_intents: ['counterexample' as const], identifiers: ['doi:10.9999/RAG'] }
  const rows = readingRows({ ...payload, other_candidates: [extra] }, 'one', 'Question')
  expect(rows.map(row => row.additional)).toEqual([false, true])
  expect(matchingPapers(rows, 'rag 9999', 'uncited')).toEqual([rows[1]])
  expect(matchingPapers(rows, '', 'counterexample')).toEqual([rows[1]])
  expect(matchingPapers(rows, '', 'conflict')).toEqual([])
  expect(matchingPapers(rows, '', 'original')).toEqual([])
  expect(() => readingRows({ ...payload, other_candidates: [paper] }, 'one', 'Question')).toThrow()
})

test('rejects a different run, a changed question and ambiguous row identities', () => {
  expect(() => readingRows(payload, 'two', 'Question')).toThrow()
  expect(() => readingRows(payload, 'one', 'Other')).toThrow()
  expect(() => readingRows({ ...payload, suggestions: [paper, paper] }, 'one', 'Question')).toThrow()
})

test('suggestions are unselected, only a confirmed version or DOI is eligible for prefill', () => {
  const rows = readingRows({
    ...payload,
    suggestions: [
      paper,
      { ...paper, work_id: 'w2', version_status: 'doi', identifier: 'doi:10.1000/id' },
      { ...paper, work_id: 'w3', version_status: 'multiple' },
      { ...paper, work_id: 'w4', version_status: 'unknown' },
      { ...paper, work_id: 'w5', version_status: 'unavailable' },
      { ...paper, work_id: 'w6', can_prefill: false },
    ],
  }, 'one', 'Question')
  expect(rows.some(item => item.selected)).toBe(false)
  expect(rows.map(item => item.draft)).toEqual([paper.identifier, 'doi:10.1000/id', '', '', '', ''])
})

test('keeps one paper per work and a maximum of three papers', () => {
  const valid = ['2401.12345v2', 'arXiv:cs.AI/0101010v5', 'doi:10.1000/Accepted'].map(row)
  expect(selectionProblem(valid)).toBe('')
  expect(selectionProblem([...valid, row('10.1000/second')])).toContain('最多选 3')
  expect(selectionProblem([valid[0], row('DOI:10.48550/arXiv.2401.12345v3')])).toContain('同一篇')
  expect(selectionProblem([valid[2], row('10.1000/accepted')])).toContain('同一篇')
})

test('ambiguous papers require explicit version selection and invalid entries stay local', () => {
  expect(selectionProblem([{ ...row('2401.12345'), version_status: 'multiple' }])).toContain('版本号')
  expect(selectionProblem([{ ...row('2401.12345v2'), version_status: 'multiple' }])).toBe('')
  for (const value of ['', '2401.12345v0', 'arxiv:10.1234/not-arxiv', '10.1234/a%20b',
    '10.1234/x\n10.1234/y', '10.1234/id,other', '10.1234/' + 'x'.repeat(512)]) {
    expect(selectionProblem([row(value)]), value).not.toBe('')
  }
})
