import { expect, test, type Page } from '@playwright/test'

// Intercept every API route. Nothing in these tests can start a real research run.
async function openReports(page: Page, failStartup = false) {
  const runs = ['live', 'offline'].map(mode => ({
    run_id: mode, mode, question: mode === 'live' ? '在线对比' : '本地摘录示例',
    status: 'completed', report_ready: true, plans: [], remaining: null,
  }))
  const sent: { id: string; body: Record<string, unknown> }[] = []
  const loaded: string[] = []
  let saved: { receipt: string; question: string; answer: string; citations: number[];
    context_turns: number; model: string; input_tokens: number; output_tokens: number } | undefined
  let release!: (status: number) => void
  let loads = 0
  const gate = new Promise<number>(resolve => { release = resolve })
  const turns = [1, 2].map(index => ({
    question: '问题' + index, answer: '旧回答' + index, citations: [], context_turns: 0, model: 'fixture',
  }))
  await page.route('**/api/**', async route => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (path === '/api/config') {
      if (failStartup && ++loads === 1) return route.fulfill({ status: 503, json: { detail: '不可用' } })
      return route.fulfill({ json: { mode: 'live' } })
    }
    if (path === '/api/preferences') return route.fulfill({ json: {
      has_key: true, model: 'fixture', revision: failStartup ? 'b'.repeat(32) : undefined,
    } })
    if (path === '/api/runs' && request.method() === 'GET') return route.fulfill({ json: runs })
    if (path === '/api/pending-deletions' && request.method() === 'GET') return route.fulfill({ json: [] })
    const [, , , id, action] = path.split('/')
    const run = runs.find(item => item.run_id === id)
    if (run && action === 'conversation') {
      if (request.method() === 'GET') {
        loaded.push(id)
        return route.fulfill({ json: {
          revision: id === 'live' && saved ? 'saved-version' : id,
          turns: id !== 'live' ? [] : saved ? [...turns, saved] : turns,
          pinned_turn: id === 'live' ? 1 : null,
        } })
      }
      expect(request.method()).toBe('POST')
      if (failStartup && id === 'live') expect(request.headers()['x-researchos-connection']).toBe('b'.repeat(32))
      const body = request.postDataJSON()
      sent.push({ id, body })
      const status = await gate
      if (id === 'live' && (status === 0 || status === 504)) {
        const key = request.headers()['x-researchos-followup']
        expect(key).toMatch(/^[a-f0-9]{32}$/)
        if (status === 0) {
          saved = { receipt: key, question: '已脱敏的问题', answer: '已落盘的回答', citations: [],
            context_turns: 2, model: 'fixture', input_tokens: 115, output_tokens: 0 }
          return route.abort('connectionreset')
        }
        return route.fulfill({ status: 504, json: { detail: '追问超时' } })
      }
      if (id === 'live' && status === 409) return route.fulfill({ status, json: { detail: '原对话已更新' } })
      return route.fulfill({ json: { revision: 'next', pinned_turn: null, turns: [{
        question: body.question, answer: '本次回答', citations: [], context_turns: 0,
        model: id === 'live' ? 'fixture' : null,
      }] } })
    }
    if (!run || request.method() !== 'GET') throw new Error('Unexpected request ' + path)
    if (!action) return route.fulfill({ json: run })
    if (action === 'events') return route.fulfill({
      contentType: 'text/event-stream', body: 'event: settled\ndata: {}\n\n',
    })
    if (action === 'report') return route.fulfill({ json: {
      ...run, title: '报告示例', summary_claims: [], limitations: [], sections: [], references: [],
      comparison: id === 'live' ? {
        papers: ['Atlas', 'Delta'].map(title => ({ title, library_id: title, cells: {} })),
        conditions: null,
      } : null,
    } })
    throw new Error('Unexpected request ' + path)
  })
  await page.addInitScript(() => sessionStorage.setItem('researchos.run', 'live'))
  await page.goto('/')
  await openConversation(page)
  return { sent, loaded, release }
}

async function openConversation(page: Page) {
  await page.getByRole('button', { name: '打开报告' }).click()
  await page.getByRole('button', { name: '追问报告' }).click()
  await expect(page.getByLabel('追问内容')).toBeVisible()
}

test('failed startup blocks live shortcuts and resumes only after a bound retry and explicit send', async ({ page }) => {
  const { sent, release } = await openReports(page, true)
  const draft = page.getByLabel('追问内容')
  const send = page.getByRole('button', { name: '发送追问' })
  await draft.fill('保留线上草稿')
  await expect(send).toBeDisabled()
  await draft.press('Control+Enter')
  await page.getByRole('main').getByRole('button', { name: '研究历史' }).click()
  await page.getByRole('button', { name: /本地摘录示例/ }).click()
  await openConversation(page)
  await draft.fill('离线问题')
  await expect(send).toBeEnabled()
  await page.getByRole('main').getByRole('button', { name: '研究历史' }).click()
  await page.getByRole('button', { name: /在线对比/ }).click()
  await openConversation(page)
  await expect(draft).toHaveValue('保留线上草稿')
  await page.getByRole('button', { name: '重新载入配置' }).click()
  await expect(send).toBeEnabled()
  expect(sent).toHaveLength(0)
  await send.click()
  release(200)
  await expect(page.getByText('本次回答')).toBeVisible()
  expect(sent).toHaveLength(1)
})

test('follow-up shows its own price and context, separate from any comparison supplement', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.emulateMedia({ colorScheme: 'dark' })
  const { sent, release } = await openReports(page)
  const panel = page.getByRole('region', { name: '报告对话' })
  const draft = panel.getByLabel('追问内容')
  const send = panel.getByRole('button', { name: '发送追问' })
  await expect(draft).toHaveAccessibleDescription(/最多 1 次模型请求.*单独计费.*报告要点.*最多 2 轮历史对话.*不会重新检索/)
  await expect(panel).toContainText('「补查」需另行确认')
  await expect(panel).toContainText('最多 4 次模型请求、2 次本机检索')
  await panel.getByLabel('对话上下文').selectOption('0')
  await expect(send).not.toHaveAccessibleDescription(/历史对话/)
  await expect(panel).toContainText('本次不使用任何历史对话，包括固定轮')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  expect(sent).toHaveLength(0)
  await draft.fill('这项结论有哪些依据？')
  await send.evaluate(node => {
    const button = node as HTMLButtonElement
    button.click()
    button.click()
  })
  await expect(send).toBeDisabled()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect.poll(() => sent.length).toBe(1)
  release(200)
  await expect(panel.getByText('本次回答')).toBeVisible()
  expect(sent).toEqual([{ id: 'live', body: {
    question: '这项结论有哪些依据？', revision: 'live', history_limit: 0, allow_external: true,
  } }])
})

test('a late conflict cannot reload, submit or move a draft into the next report', async ({ page }) => {
  const { sent, loaded, release } = await openReports(page)
  const draft = page.getByLabel('追问内容')
  await draft.fill('在线追问')
  await draft.dispatchEvent('keydown', { key: 'Enter', ctrlKey: true, repeat: true })
  await draft.press('Control+Enter')
  await expect.poll(() => sent.length).toBe(1)
  await page.getByRole('main').getByRole('button', { name: '研究历史' }).click()
  await page.getByRole('button', { name: /本地摘录示例/ }).click()
  await openConversation(page)
  await expect(draft).toHaveValue('')
  await expect(page.getByText(/最多 1 次模型请求/)).toHaveCount(0)
  await draft.fill('本地追问')
  const late = page.waitForResponse(response => response.status() === 409 && response.url().endsWith('/live/conversation'))
  release(409)
  await late
  await expect(draft).toHaveValue('本地追问')
  await expect(page.getByRole('alert')).toHaveCount(0)
  await draft.press('Control+Enter')
  await expect(page.getByText('本次回答')).toBeVisible()
  expect(loaded).toEqual(['live', 'offline'])
  expect(sent).toEqual([
    { id: 'live', body: { question: '在线追问', revision: 'live', history_limit: 6, allow_external: true } },
    { id: 'offline', body: { question: '本地追问', revision: 'offline', history_limit: 6, allow_external: false } },
  ])
})

test('recover an accepted follow-up after switching away and losing the response', async ({ page }) => {
  const { sent, loaded, release } = await openReports(page)
  const draft = page.getByLabel('追问内容')
  await draft.fill('敏感问题不能写入浏览器存储')
  await draft.press('Control+Enter')
  await expect.poll(() => sent.length).toBe(1)
  await page.getByRole('main').getByRole('button', { name: '研究历史' }).click()
  await page.getByRole('button', { name: /本地摘录示例/ }).click()
  await openConversation(page)
  const lost = page.waitForEvent('requestfailed', req => req.url().endsWith('/live/conversation'))
  release(0)
  await lost
  await expect(draft).toHaveValue('')
  expect(await page.evaluate(() => JSON.stringify(sessionStorage))).not.toContain('敏感问题')
  await page.getByRole('main').getByRole('button', { name: '研究历史' }).click()
  await page.getByRole('button', { name: /在线对比/ }).click()
  await openConversation(page)
  await expect(page.getByText('已落盘的回答')).toBeVisible()
  await expect(page.getByText(/已从本机找回第 3 轮/)).toBeVisible()
  await expect(page.getByText(/输入 115 · 输出 0 Token/)).toBeVisible()
  await expect(draft).toHaveValue('')
  expect(await page.evaluate(() => sessionStorage.getItem('researchos.followup.live'))).toBeNull()
  expect(loaded).toEqual(['live', 'offline', 'live'])
  expect(sent).toHaveLength(1)
})

test('an unresolved receipt survives refresh and requires a separate acknowledgement', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 820 })
  await page.emulateMedia({ colorScheme: 'dark' })
  const { sent, loaded, release } = await openReports(page)
  const draft = page.getByLabel('追问内容')
  const send = page.getByRole('button', { name: '发送追问' })
  await draft.fill('仅在当前内存的草稿')
  await send.click()
  release(504)
  const warning = page.getByRole('alert').filter({ hasText: '可能已计费' })
  await expect(warning).toBeVisible()
  await expect(draft).toHaveValue('仅在当前内存的草稿')
  await expect(send).toBeDisabled()
  await draft.press('Control+Enter')
  await page.getByRole('button', { name: '只刷新对话' }).click()
  await expect.poll(() => loaded.length).toBe(3)
  expect(sent).toHaveLength(1)
  expect(await page.evaluate(() => JSON.stringify(sessionStorage))).not.toContain('仅在当前内存')
  await page.reload()
  await openConversation(page)
  await expect(warning).toBeVisible()
  await expect(send).toBeDisabled()
  await expect(draft).toHaveValue('')
  await expect(draft).not.toBeEditable()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.getByRole('button', { name: '已了解，继续编辑' }).click()
  await expect(warning).toHaveCount(0)
  await expect(draft).toBeEditable()
  expect(sent).toHaveLength(1)
})
