import { expect, test } from 'vitest'
import type { ReadingHistory, ReadingSuggestion } from './api'
import { historyRows, matchingPapers, readingRows, selectionProblem } from './readingSelection'

const candidate: ReadingSuggestion = {
  work_id: 'w1', title: '旧文献', material: 'abstract', version_status: 'pinned', pinned: false,
  identifier: 'arxiv:2401.12345v2', identifiers: ['arxiv:2401.12345v2', 'doi:10.5555/example'],
  can_prefill: true, conflict: false, reason: '前次引用', warning: null, cited: true,
}
const other = {
  ...candidate, work_id: 'w2', title: '新文献', identifier: 'arxiv:2401.00001v1',
  identifiers: ['arxiv:2401.00001v1'],
}
const current = readingRows({ run_id: 'now', question: '问题', suggestions: [other] }, 'now', '问题')

async function payload(empty = false): Promise<ReadingHistory> {
  const input = JSON.stringify(['now', '问题', empty ? [] : [['w2', '新文献', ['arxiv:2401.00001v1']]]])
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(input))
  const context = Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2, '0')).join('')
  return {
    run_id: 'now', suggestions: [candidate], context, current_policy: 'topic-search-v3',
    previous_policy: 'topic-search-v2', previous_finished_at: '2025-01-03T00:00:00Z',
    limited: false, unbound: 0, fingerprint: 'a'.repeat(64), warnings: [],
  }
}

test('history includes only unselected pinned candidates and keeps existing edits', async () => {
  const edits = [{ ...current[0], selected: true, draft: '2401.00001v3' }]
  const found = await historyRows(await payload(), edits, 'now', '问题')
  expect(edits[0].draft).toBe('2401.00001v3')
  expect(edits[0].selected).toBe(true)
  expect(found[0].selected).toBe(false)
  expect(found[0].draft).toBe(candidate.identifier)
  expect(matchingPapers([...edits, ...found], '旧', 'previous')).toEqual(found)
  expect(await historyRows(await payload(true), [], 'now', '问题')).toEqual(found)
  expect(selectionProblem([...edits, ...found])).toBe('')
  expect(selectionProblem([...edits, ...found, ...edits, ...found])).toContain('3 篇')
})

test('wrong run, question, inventory, origin, or version fail closed', async () => {
  const data = await payload()
  await expect(historyRows(data, current, 'elsewhere', '问题')).rejects.toThrow()
  await expect(historyRows(data, current, 'now', '相似问题')).rejects.toThrow()
  await expect(historyRows(data, [], 'now', '问题')).rejects.toThrow()
  await expect(historyRows({ ...data, fingerprint: null }, current, 'now', '问题')).rejects.toThrow()
  for (const row of [
    { ...candidate, cited: false },
    { ...candidate, work_id: 'w2' },
    { ...candidate, identifier: 'arxiv:2301.12345v3' },
    { ...candidate, identifier: 'arxiv:2301.12345', identifiers: ['arxiv:2301.12345'] },
    { ...candidate, identifiers: [...candidate.identifiers, 'doi:10.48550/arxiv.2401.00001v4'] },
  ]) {
    await expect(historyRows({ ...data, suggestions: [row] }, current, 'now', '问题')).rejects.toThrow()
  }
})

test('editing the current selection cannot duplicate or change a prior citation', async () => {
  const [row] = await historyRows(await payload(), current, 'now', '问题')
  for (const draft of ['2401.12345v1', '10.5555/EXAMPLE']) {
    const changed = { ...current[0], draft }
    expect(selectionProblem([changed, row])).toContain('同一篇')
    expect(selectionProblem([row, changed])).toContain('同一篇')
  }
  expect(selectionProblem([{ ...row, draft: '2401.12345v1' }])).toContain('版本')
})
