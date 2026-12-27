import { api, observeWrites } from './api'

export type CloseState = 'safe' | 'active' | 'edits' | 'both' | 'unknown'
export type RecoveryText = { label: string; text: string }

declare global {
  interface Window {
    researchOSCloseState?: () => Promise<CloseState>
  }
}

// This ID only restores navigation after a reload. A blocked storage getter or
// a full quota must not interrupt an accepted run, its progress, or deletion.
const runKey = 'researchos.run'
export function storedRun(): string {
  try {
    const id = sessionStorage.getItem(runKey)
    return id && /^[a-zA-Z0-9_-]{1,128}$/.test(id) ? id : ''
  } catch { return '' }
}

export function rememberRun(id: string) {
  if (id) {
    try {
      sessionStorage.setItem(runKey, id)
      return
    } catch { /* Discard a stale pointer if removal still works. */ }
  }
  try { sessionStorage.removeItem(runKey) } catch { /* In-memory navigation only. */ }
}

// The native bridge only receives a state, never the content of an editor.
export async function closeState(hasEdits: () => boolean, disconnected: () => boolean): Promise<CloseState> {
  if (disconnected()) return hasEdits() ? 'edits' : 'safe'
  const timeout = new AbortController()
  const timer = window.setTimeout(() => timeout.abort(), 1800)
  const hadWrite = observeWrites()
  try {
    const { pending_runs: count } = await api<{ pending_runs: number }>('/api/activity', {
      cache: 'no-store', signal: timeout.signal,
    })
    if (timeout.signal.aborted || disconnected() || !Number.isSafeInteger(count) || count < 0) return 'unknown'
    const active = count > 0 || hadWrite()
    return hasEdits() ? (active ? 'both' : 'edits') : (active ? 'active' : 'safe')
  } catch {
    return 'unknown'
  } finally {
    window.clearTimeout(timer)
  }
}
