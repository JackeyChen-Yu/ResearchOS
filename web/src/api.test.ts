import { afterEach, expect, it, vi } from 'vitest'
import { ApiError, post, readReport, reportAttachment } from './api'

afterEach(() => vi.unstubAllGlobals())

it('keeps archive trust separate from authorizing new paid actions', async () => {
  const partial = { title: 'History', status: 'partial' }
  for (const [citations, access, standalone, readOnly] of [
    ['checked', 'interactive', false, false],
    ['checked', 'read-only', false, true],
    ['unverified-standalone', 'interactive', true, true],
    ['unverified-standalone', 'read-only', true, true],
    ['unknown', 'interactive', true, true],
  ] as const) {
    vi.stubGlobal('fetch', async () => Response.json(partial, { headers: {
      'X-ResearchOS-Citations': citations, 'X-ResearchOS-Report-Access': access,
      'X-ResearchOS-Native-Downloads': '1',
    } }))
    expect(await readReport('example')).toEqual({
      report: partial, standalone, readOnly, continueOnly: false, nativeDownloads: true,
    })
  }
})

it('never promotes a first-PDF permission to a chat or a standalone action', async () => {
  for (const [citations, status, expected] of [
    ['checked', 'missing', true],
    ['checked', 'local', false],
    ['unverified-standalone', 'missing', false],
  ] as const) {
    vi.stubGlobal('fetch', async () => Response.json({
      mode: 'live', status: 'insufficient_evidence', study_papers: [{ status }],
    }, { headers: {
      'X-ResearchOS-Citations': citations, 'X-ResearchOS-Report-Access': 'continue-only',
    } }))
    const response = await readReport('example')
    expect(response.readOnly).toBe(true)
    expect(response.continueOnly).toBe(expected)
    expect(response.coverageDigest).toBeUndefined()
  }
})

it('never saves a server error as a report file', async () => {
  const signal = new AbortController().signal
  vi.stubGlobal('fetch', async () => Response.json({ detail: '报告核对失败' }, { status: 409 }))
  await expect(reportAttachment('/api/runs/id/report', signal)).rejects.toThrow('报告核对失败')
  vi.stubGlobal('fetch', async () => Response.json({ detail: 'not a download' }))
  await expect(reportAttachment('/api/runs/id/report', signal)).rejects.toThrow('可下载')
  vi.stubGlobal('fetch', async () => new Response('verified', { headers: { 'Content-Disposition': 'attachment' } }))
  expect(await (await reportAttachment('/api/runs/id/report', signal)).text()).toBe('verified')
})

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
