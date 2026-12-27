import { expect, test } from 'vitest'
import { isFindKey, pageNumber } from './findKeys'

const cmd = {
  key: 'f', metaKey: true, ctrlKey: false, altKey: false, shiftKey: false,
  repeat: false, defaultPrevented: false, keyCode: 70, isComposing: false,
}

test('only plain local find shortcuts are handled, respecting input methods and other handlers', () => {
  expect(isFindKey(cmd)).toBe(true)
  expect(isFindKey({ ...cmd, key: 'F', ctrlKey: true, metaKey: false })).toBe(true)
  for (const change of [
    { key: 'g' }, { ctrlKey: true }, { metaKey: false }, { shiftKey: true }, { altKey: true },
    { repeat: true }, { defaultPrevented: true }, { keyCode: 229 }, { isComposing: true },
  ]) expect(isFindKey({ ...cmd, ...change })).toBe(false)
})

test('PDF page jumps accept whole physical pages, including full-width Chinese input', () => {
  expect(pageNumber('１', 12)).toBe(1)
  expect(pageNumber(' ０12 ', 12)).toBe(12)
  expect(pageNumber('1', 0)).toBeNull()
  for (const raw of ['', ' ', '13', '0', '-1', '2.5', '2e0', '1 2', '1页', '0xB']) {
    expect(pageNumber(raw, 12)).toBeNull()
  }
})
