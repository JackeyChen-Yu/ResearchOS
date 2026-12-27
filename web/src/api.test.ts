import { afterEach, expect, it, vi } from 'vitest'
import { ApiError, post } from './api'

afterEach(() => vi.unstubAllGlobals())

it('distinguishes failed startup from a loaded legacy connection and keeps a valid binding on malformed updates', async () => {
  vi.resetModules()
  const { bindConnection, connectionLoaded, post } = await import('./api')
  const profile = {
    provider: 'compatible' as const, model: 'fixture', base_url: 'https://example.invalid',
    has_key: true, arxiv_enabled: true, openalex_enabled: false, has_openalex_key: false,
    editable: false, legacy_available: false, storage_error: null,
  }
  const headers: (string | null)[] = []
  vi.stubGlobal('fetch', async (_path: string, options: RequestInit) => {
    headers.push(new Headers(options.headers).get('X-ResearchOS-Connection'))
    return Response.json({})
  })
  expect(connectionLoaded.value).toBe(false)
  expect(() => bindConnection({ ...profile, revision: '' })).toThrow()
  expect(connectionLoaded.value).toBe(false)
  bindConnection(profile)
  expect(connectionLoaded.value).toBe(true)
  await post('/api/runs')
  bindConnection({ ...profile, revision: 'a'.repeat(32) })
  expect(() => bindConnection({ ...profile, revision: 'wrong' })).toThrow()
  await post('/api/runs')
  expect(headers).toEqual([null, 'a'.repeat(32)])
})

it('forwards a preview abort signal without cancelling a research request', async () => {
  const send = vi.fn(async (_path: string, options: RequestInit) => {
    await Promise.resolve()
    options.signal?.throwIfAborted()
    return Response.json({ run_id: 'example' })
  })
  vi.stubGlobal('fetch', send)
  const controller = new AbortController()
  const preview = post('/api/library/search', { query: 'feedback' }, controller.signal)
  const run = post('/api/runs', { question: 'feedback' })
  controller.abort()
  await expect(preview).rejects.toMatchObject({ name: 'AbortError' })
  await expect(run).resolves.toEqual({ run_id: 'example' })
  expect(send).toHaveBeenCalledTimes(2)
})

it('distinguishes stale conversation revisions without replaying a model request', async () => {
  const send = vi.fn(async () => Response.json({ detail: '对话已更新' }, { status: 409 }))
  vi.stubGlobal('fetch', send)
  const error = await post('/api/runs/example/conversation', { revision: 'old' }).catch(reason => reason)
  expect(error).toBeInstanceOf(ApiError)
  expect(error).toMatchObject({ status: 409, message: '对话已更新' })
  expect(send).toHaveBeenCalledOnce()
})
