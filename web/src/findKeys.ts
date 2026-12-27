type Key = Pick<KeyboardEvent, 'key' | 'defaultPrevented' | 'isComposing' | 'keyCode' |
  'repeat' | 'altKey' | 'shiftKey' | 'ctrlKey' | 'metaKey'>

export function usableKey(event: Key) {
  // Some input methods report the composition key (229) before isComposing changes.
  return !event.defaultPrevented && !event.isComposing && event.keyCode !== 229 && !event.repeat
}

export function isFindKey(event: Key) {
  return usableKey(event) && event.key.toLowerCase() === 'f' && !event.altKey &&
    !event.shiftKey && event.ctrlKey !== event.metaKey
}

export function editingElsewhere(target: EventTarget | null, field?: HTMLInputElement) {
  return target instanceof HTMLElement && target !== field &&
    (target.isContentEditable || !!target.closest('input, textarea, select, [role="textbox"]'))
}

export function focusFind(target: EventTarget | null, field?: HTMLInputElement) {
  if (!field || field.disabled || editingElsewhere(target, field)) return false
  field.focus()
  field.select()
  return true
}

export function pageNumber(value: string, total: number) {
  const digits = value.trim().replace(/[０-９]/g, digit => String(digit.charCodeAt(0) - 0xff10))
  if (!/^[0-9]+$/.test(digits)) return null
  const page = Number(digits)
  return Number.isSafeInteger(page) && page >= 1 && page <= total ? page : null
}
