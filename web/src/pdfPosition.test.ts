import { expect, test } from 'vitest'
import { anchoredTop } from './pdfPosition'

test('a tall previous page displaces a citation exactly once with or without browser anchoring', () => {
  const before = { scroll: 820, sheet: 800, offset: 20 }
  for (const scroll of [820, 1420, 1419.5]) {
    expect(anchoredTop(before, { scroll, sheet: 1400, max: 3000 })).toBe(1420)
  }
  expect(anchoredTop(before, { scroll: 930, sheet: 1400, max: 3000 })).toBeNull()
})

test('a clamped jump keeps its requested page while free scrolling keeps the visible offset', () => {
  const before = { scroll: 600, sheet: 900 }
  const after = { scroll: 600, sheet: 940, max: 800 }
  expect(anchoredTop({ ...before, offset: 0 }, after)).toBe(800)
  expect(anchoredTop(before, after)).toBe(640)
  expect(anchoredTop(before, { scroll: 350, sheet: 610, max: 350 })).toBe(310)
})
