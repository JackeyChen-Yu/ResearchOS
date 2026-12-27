import { expect, test } from 'vitest'
import { exportRevision } from './libraryExport'

test('the whole catalog digest uses sorted revisions and the current reading page', async () => {
  const a = { revision: '1'.repeat(64), page: 3 }
  const b = { revision: 'e'.repeat(64), page: 12 }
  const expected = '97b267efab09464edd8b2e88335dd4183d62dc6118f08793b9421cdcc8bb9449'
  expect(await exportRevision([b, a])).toBe(expected)
  expect(await exportRevision([a, b])).toBe(expected)
  expect(await exportRevision([a])).not.toBe(expected)
  expect(await exportRevision([a, { ...b, page: 13 }])).not.toBe(expected)
  expect(await exportRevision([a, { ...b, revision: 'f'.repeat(64) }])).not.toBe(expected)
})

test('empty or unverifiable catalogs cannot be silently exported', async () => {
  await expect(exportRevision([])).rejects.toThrow('暂无')
  await expect(exportRevision([{ page: 1 }])).rejects.toThrow('无法核对')
  await expect(exportRevision([{ revision: 'd'.repeat(64), page: 0 }])).rejects.toThrow('无法核对')
})
