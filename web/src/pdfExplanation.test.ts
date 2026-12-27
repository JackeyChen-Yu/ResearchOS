import { afterEach, expect, it, vi } from 'vitest'
import { hasPendingWrites } from './api'
import { discardExplanation, explanationList, explanationRecovery, forgetExplanations, hasExplanation, usePdfExplanation } from './pdfExplanation'

afterEach(() => vi.unstubAllGlobals())

const input = { page: 2, text: 'excerpt', truncated: true, question: 'Question?' }
const answer = { model: 'demo', answer: 'Example' }
const version = 'a'.repeat(64)

it('lets a reader clear a single old receipt without affecting a pending or newer request', async () => {
  let finish!: (response: Response) => void
  const fetch = vi.fn()
    .mockImplementationOnce(() => new Promise<Response>(resolve => { finish = resolve }))
    .mockResolvedValueOnce(Response.json({ ...answer, answer: 'New reply' }))
    .mockResolvedValueOnce(Response.json({ detail: 'PRIVATE transport' }, { status: 503 }))
  vi.stubGlobal('fetch', fetch)
  const first = usePdfExplanation('p', version)
  const second = usePdfExplanation('p', 'b'.repeat(64))
  const old = first.send(input, 'Original title')
  const id = explanationList.value[0].id
  expect(discardExplanation(id)).toBe(false)
  await second.send(input, 'New title')
  finish(Response.json(answer))
  await old
  expect(explanationList.value[0]).toMatchObject({ id, state: 'done', title: 'Original title', digest: version })
  expect(fetch.mock.calls[0][1].body).not.toContain('Original title')
  expect(discardExplanation(id)).toBe(true)
  expect(first.attempt.value).toBeUndefined()
  expect(second.attempt.value).toMatchObject({ answer: 'New reply' })
  await first.send(input, 'Reattached')
  expect(discardExplanation(id)).toBe(false)
  expect(explanationList.value[1].text).toContain('可能已计费')
  expect(JSON.stringify(explanationList.value)).not.toMatch(/excerpt|PRIVATE|demo/)
  expect(JSON.stringify(explanationRecovery())).not.toContain('Reattached')
  expect(fetch).toHaveBeenCalledTimes(3)
  forgetExplanations('p')
})

it.each(['late success', 'late failure'])('removed papers do not regain explanations on %s', async outcome => {
  let finish!: (response: Response) => void
  const fetch = vi.fn()
    .mockImplementationOnce(() => new Promise<Response>(resolve => { finish = resolve }))
    .mockResolvedValueOnce(Response.json(answer))
    .mockResolvedValueOnce(Response.json({ ...answer, answer: 'Reattached' }))
  vi.stubGlobal('fetch', fetch)
  const reader = usePdfExplanation('removed', version)
  const old = reader.send(input)
  const kept = usePdfExplanation('retained', version)
  await kept.send(input)
  kept.close()
  expect(hasExplanation('retained')).toBe(true)
  expect(explanationRecovery()[0].text).toContain('可能已计费')
  forgetExplanations('removed')
  expect(hasExplanation('removed')).toBe(false)
  expect(explanationRecovery()).toEqual([{ label: 'PDF 解读 1 · 第 2 页', text: 'Question?\nExample\nToken 用量未知' }])
  await reader.send(input)
  finish(outcome === 'late success' ? Response.json(answer) : Response.json({ detail: 'PRIVATE' }, { status: 504 }))
  await old
  expect(reader.attempt.value).toMatchObject({ state: 'done', answer: 'Reattached' })
  expect(JSON.stringify(explanationRecovery())).not.toMatch(/PRIVATE|excerpt|demo/)
  kept.dismiss()
  reader.dismiss()
  expect(hasExplanation()).toBe(false)
})

it('keeps one in-flight explanation across readers, isolated by both paper and file', async () => {
  let finish!: (response: Response) => void
  const fetch = vi.fn((_url: string, _options: RequestInit) => new Promise<Response>(resolve => { finish = resolve }))
  vi.stubGlobal('fetch', fetch)
  const first = usePdfExplanation('p1', version)
  const sent = first.send(input)
  first.dismiss()
  expect(hasPendingWrites()).toBe(true)
  const reopened = usePdfExplanation('p1', version)
  expect(reopened.attempt.value).toEqual({ ...input, state: 'pending' })
  expect(usePdfExplanation('p2', version).attempt.value).toBeUndefined()
  expect(usePdfExplanation('p1', 'b'.repeat(64)).attempt.value).toBeUndefined()
  await reopened.send(input)
  expect(fetch).toHaveBeenCalledOnce()
  const [url, options] = fetch.mock.calls[0]
  expect(url).toBe('/api/library/p1/explain')
  expect(new Headers(options.headers).get('X-ResearchOS-PDF')).toBe(version)
  expect(new Headers(options.headers).get('X-ResearchOS-Usage')).toBe('1')
  expect(JSON.parse(String(options.body))).toEqual({
    text: 'excerpt', question: 'Question?', page: 2, allow_external: true,
  })
  finish(Response.json({ ...answer, input_tokens: 8, output_tokens: 0 }))
  await sent
  expect(hasPendingWrites()).toBe(false)
  expect(reopened.attempt.value).toMatchObject({ ...input, ...answer, state: 'done', usage: '输入 8 · 输出 0 Token' })
  reopened.dismiss()
  expect(first.attempt.value).toBeUndefined()
})

it('retains a rejected note across readers until a single successful local append', async () => {
  const request = vi.fn(async () => Response.json({ ...answer, input_tokens: 10, output_tokens: 3 }))
  vi.stubGlobal('fetch', request)
  const first = usePdfExplanation('overflow', version)
  const rejected = vi.fn(() => false)
  expect(first.addToNotes(rejected)).toBe(false)
  expect(rejected).not.toHaveBeenCalled()
  await first.send(input)
  expect(first.addToNotes(rejected)).toBe(false)
  first.close()
  const reopened = usePdfExplanation('overflow', version)
  expect(reopened.attempt.value).toMatchObject({
    ...input, ...answer, state: 'done', noteFailed: true, usage: '输入 10 · 输出 3 Token',
  })
  expect(usePdfExplanation('overflow', 'b'.repeat(64)).attempt.value).toBeUndefined()
  expect(usePdfExplanation('different', version).attempt.value).toBeUndefined()
  await reopened.send(input)
  const accepted = vi.fn(() => true)
  expect(reopened.addToNotes(accepted)).toBe(true)
  expect(reopened.addToNotes(accepted)).toBe(false)
  expect(accepted).toHaveBeenCalledOnce()
  expect(accepted).toHaveBeenCalledWith('第 2 页 · 模型解读\nQuestion?\nExample')
  expect(first.attempt.value).toBeUndefined()
  expect(request).toHaveBeenCalledOnce()
})

it.each([429, 502, 504, 'network', 'truncated'] as const)('keeps ambiguous %s until acknowledged', async kind => {
  const fetch = vi.fn(async () => {
    if (kind === 'network') throw new TypeError('network error')
    if (kind === 'truncated') return Response.json({ model: 'demo' })
    return Response.json({ detail: '请求未确认' }, { status: kind })
  })
  vi.stubGlobal('fetch', fetch)
  const id = 'p-' + kind
  await usePdfExplanation(id, version).send(input)
  const reopened = usePdfExplanation(id, version)
  expect(reopened.attempt.value).toMatchObject({ ...input, state: 'uncertain' })
  await reopened.send(input)
  expect(fetch).toHaveBeenCalledOnce()
  reopened.dismiss()
  expect(fetch).toHaveBeenCalledOnce()
  expect(reopened.attempt.value).toBeUndefined()
})

it('distinguishes a preflight rejection and never infers missing or malformed token counts', async () => {
  const reader = usePdfExplanation('p3', version)
  vi.stubGlobal('fetch', async () => Response.json({ detail: 'PDF 已更换' }, { status: 409 }))
  await reader.send(input)
  expect(reader.attempt.value).toMatchObject({ state: 'rejected', error: 'PDF 已更换' })
  for (const output_tokens of [undefined, true, -1, 1.5, Number.MAX_SAFE_INTEGER + 1]) {
    reader.dismiss()
    vi.stubGlobal('fetch', async () => Response.json({ ...answer, input_tokens: 0, output_tokens }))
    await reader.send(input)
    expect(reader.attempt.value).toMatchObject({ ...answer, state: 'done', usage: 'Token 用量未知' })
  }
  reader.dismiss()
})
