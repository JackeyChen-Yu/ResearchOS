// A measured sheet can change the height of the stack. The browser may have
// kept scrollTop, anchored to the displaced sheet, or clamped at the new end.
export function anchoredTop(before: { scroll: number; sheet: number; offset?: number },
  after: { scroll: number; sheet: number; max: number }): number | null {
  const clamp = (top: number) => Math.max(0, Math.min(after.max, top))
  const shifted = before.scroll + after.sheet - before.sheet
  const wanted = clamp(before.offset === undefined ? shifted : after.sheet + before.offset)
  // Any other displacement belongs to the reader. Never rewind it.
  return [clamp(before.scroll), clamp(shifted), wanted].some(top => Math.abs(top - after.scroll) < 1)
    ? wanted : null
}
