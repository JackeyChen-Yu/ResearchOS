import { afterEach, expect, it, vi } from 'vitest'
import { ApiError, post } from './api'

afterEach(() => vi.unstubAllGlobals())

it('distinguishes stale conversation revisions without replaying a model request', async () => {
  const send = vi.fn(async () => Response.json({ detail: '对话已更新' }, { status: 409 }))
  vi.stubGlobal('fetch', send)
  const error = await post('/api/runs/example/conversation', { revision: 'old' }).catch(reason => reason)
  expect(error).toBeInstanceOf(ApiError)
  expect(error).toMatchObject({ status: 409, message: '对话已更新' })
  expect(send).toHaveBeenCalledOnce()
})
