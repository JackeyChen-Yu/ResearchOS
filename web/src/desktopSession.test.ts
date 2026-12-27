import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api, post } from './api'
import { closeState, rememberRun, storedRun } from './desktopSession'

const no = () => false
const idle = () => Response.json({ pending_runs: 0 })
function deferred() {
  let reply!: (response: Response) => void
  const pending = new Promise<Response>(resolve => { reply = resolve })
  return { pending, reply }
}

beforeEach(() => { vi.stubGlobal('window', { setTimeout, clearTimeout }) })
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

it('restores only a run identifier and never reopens a stale run after quota failure', () => {
  const values = new Map([['researchos.submission', 'unrelated receipt'], ['researchos.run', '../invalid']])
  const storage = {
    getItem: (key: string) => values.get(key),
    setItem: vi.fn((key: string, value: string) => { values.set(key, value) }),
    removeItem: (key: string) => values.delete(key),
  }
  vi.stubGlobal('sessionStorage', storage)
  expect(storedRun()).toBe('')
  rememberRun('older')
  expect(storedRun()).toBe('older')
  storage.setItem.mockImplementationOnce(() => { throw new DOMException('Full', 'QuotaExceededError') })
  rememberRun('newer')
  expect(storedRun()).toBe('')
  expect(values.get('researchos.submission')).toBe('unrelated receipt')
  rememberRun('restored')
  rememberRun('')
  expect(storedRun()).toBe('')
})

it.each(['/api/runs', '/api/runs/id/resume', '/api/runs/id/supplement'])(
  'does not trust an idle snapshot taken before %s was accepted', async path => {
    const original = deferred()
    const send = vi.fn().mockReturnValueOnce(original.pending)
      .mockResolvedValueOnce(Response.json({ run_id: 'id' }, { status: 202 }))
      .mockResolvedValueOnce(idle())
    vi.stubGlobal('fetch', send)
    const close = closeState(no, no)
    await post(path)
    original.reply(idle())
    expect(await close).toBe('active')
    expect(send).toHaveBeenCalledTimes(2)
    // Returning to the workbench and quitting later starts a fresh check.
    expect(await closeState(no, no)).toBe('safe')
  },
)

it.each(['starting', 'finishing', 'throughout'])('detects a write %s during the check', async kind => {
  const activity = deferred(), save = deferred()
  vi.stubGlobal('fetch', (path: string) => path === '/api/activity' ? activity.pending : save.pending)
  const write = () => api('/api/preferences', { method: 'PUT' })
  let pending = kind === 'starting' ? null : write()
  const close = closeState(() => true, no)
  if (!pending) pending = write()
  if (kind === 'finishing') {
    save.reply(Response.json({}))
    await pending
  }
  activity.reply(idle())
  expect(await close).toBe('both')
  if (kind !== 'finishing') {
    save.reply(Response.json({}))
    await pending
  }
})

it('uses a separate observation window per probe and ignores reads', async () => {
  const old = deferred(), fresh = deferred()
  const send = vi.fn().mockReturnValueOnce(old.pending).mockResolvedValueOnce(Response.json({}))
    .mockReturnValueOnce(fresh.pending).mockResolvedValueOnce(Response.json({}))
  vi.stubGlobal('fetch', send)
  const first = closeState(no, no)
  await api('/api/library/id', { method: 'PATCH' })
  const second = closeState(no, no)
  await api('/api/runs/id')
  fresh.reply(idle())
  expect(await second).toBe('safe')
  old.reply(idle())
  expect(await first).toBe('active')
})

it('a failed or aborted write cannot leak a pending state into a later probe', async () => {
  const activity = deferred()
  vi.stubGlobal('fetch', vi.fn().mockReturnValueOnce(activity.pending)
    .mockRejectedValueOnce(new DOMException('Aborted', 'AbortError')).mockResolvedValueOnce(idle()))
  const close = closeState(no, no)
  await expect(post('/api/library/restore')).rejects.toMatchObject({ name: 'AbortError' })
  activity.reply(idle())
  expect(await close).toBe('active')
  expect(await closeState(no, no)).toBe('safe')
})

it('does not approve a stale success after disconnect or timeout', async () => {
  vi.useFakeTimers()
  vi.stubGlobal('window', { setTimeout, clearTimeout })
  const disconnected = deferred(), late = deferred()
  const send = vi.fn().mockReturnValueOnce(disconnected.pending).mockReturnValueOnce(late.pending)
  vi.stubGlobal('fetch', send)
  let stopped = false
  const first = closeState(no, () => stopped)
  stopped = true
  disconnected.reply(idle())
  expect(await first).toBe('unknown')
  expect(await closeState(() => true, () => stopped)).toBe('edits')
  const second = closeState(no, no)
  await vi.advanceTimersByTimeAsync(1800)
  late.reply(idle())
  expect(await second).toBe('unknown')
  expect(send).toHaveBeenCalledTimes(2)
})
