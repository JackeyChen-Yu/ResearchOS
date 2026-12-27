import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { clearReceipt, needsReceipt, readReceipt, submissionLocked, submitRun } from './submission'

const body = { question: 'never store a draft' }
const start = () => submitRun('/api/runs', body)
beforeEach(() => {
  vi.stubGlobal('window', { setTimeout, clearTimeout })
})
afterEach(() => {
  clearReceipt()
  vi.unstubAllGlobals()
})

it('blocks a second launch even while the first network response is pending', async () => {
  let respond!: (reply: Response) => void
  const reply = new Promise<Response>(resolve => { respond = resolve })
  const fetch = vi.fn(() => reply)
  vi.stubGlobal('fetch', fetch)
  const first = start()
  expect(submissionLocked.value).toBe(true)
  expect(needsReceipt.value).toBe(false)
  clearReceipt()
  expect(await start()).toBeNull()
  expect(fetch).toHaveBeenCalledOnce()
  respond(Response.json({ run_id: 'job' }, { status: 202 }))
  expect(await first).toEqual({ run_id: 'job' })
  expect(submissionLocked.value).toBe(false)
})

it.each([400, 403, 404, 409, 422])('frees an explicitly rejected launch with status %i', async status => {
  vi.stubGlobal('fetch', async () => Response.json({ detail: 'rejected' }, { status }))
  await expect(start()).rejects.toMatchObject({ status })
  expect(submissionLocked.value).toBe(false)
})

it.each([
  () => Response.json({}, { status: 409, headers: { 'X-ResearchOS-Submission-Used': '1' } }),
  () => Response.json({}, { status: 502 }),
  () => Response.json({ run_id: '../invalid' }),
  () => new Response('unreadable', { status: 202 }),
  () => { throw new Error('lost') },
])('never repeats a POST on a doubtful result and ignores invalid redirects', async response => {
  const fetch = vi.fn(async (path: string, options: RequestInit) => {
    if (path === '/api/runs') return response()
    expect(options.method).toBeUndefined()
    return Response.json({ status: 'accepted', run_id: '/bad' })
  })
  vi.stubGlobal('fetch', fetch)
  expect(await start()).toBeNull()
  expect(needsReceipt.value).toBe(true)
  expect(await start()).toBeNull()
  expect(await readReceipt()).toEqual({ status: 'unknown' })
  expect(fetch).toHaveBeenCalledTimes(2)
  const header = (i: number) => new Headers(fetch.mock.calls[i][1].headers).get('X-ResearchOS-Submission')
  expect(header(0)).toMatch(/^[a-f0-9]{32}$/)
  expect(header(1)).toBe(header(0))
  expect(submissionLocked.value).toBe(true)
})
