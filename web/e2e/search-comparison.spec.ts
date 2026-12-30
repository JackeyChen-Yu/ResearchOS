import { expect, test } from '@playwright/test'

if (process.env.RESEARCHOS_E2E_LAB) test('comparison is opt-in, retryable and discarded on stale input without changing the paid draft', async ({ page }) => {
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await page.setContent('<p>Unique ranking fixture</p><p style="break-before:page">Feedback</p>')
  const res = await page.request.post('/api/library/import?title=CompareCancel', {
    headers: { 'Content-Type': 'application/pdf' }, data: await page.pdf(),
  })
  const paper = await res.json()
  const body = { paper_ids: [paper.id], pdf_versions: { [paper.id]: paper.pdf_sha256 }, query: 'Feedback' }
  // The base lookup uses the real test library. Intercept only error cases
  // of an optional local encoder. No remote model or stored credentials.
  const requests: string[] = []
  let release!: () => void
  const wait = new Promise<void>(done => { release = done })
  let exit = 'delayed'
  let aborted = 0
  try {
    await page.route('**/api/preferences', route => route.fulfill({ json: {
      provider: 'compatible', model: 'test', has_key: true, editable: true,
    } }))
    await page.route('**/api/config', async route => route.fulfill({
      json: { ...(await (await route.fetch()).json()), retrieval_modes: ['baseline', 'embedding'] },
    }))
    await page.route('**/api/**', async route => {
      const req = route.request()
      if (req.method() !== 'POST') return route.fallback()
      requests.push(new URL(req.url()).pathname)
      if (!req.url().endsWith('/api/library/search')) return route.abort()
      const data = req.postDataJSON()
      if (!data.retrieval) return route.continue()
      expect(data).toEqual({ ...body, limit: 8, retrieval: 'embedding' })
      if (exit === 'delayed') await wait
      if (exit === 'stale') return route.fulfill({ status: 409, json: { detail: '版本变化' } })
      return route.fulfill({ status: 422, json: { detail: '测试中断本次本机编码' } })
    })
    page.on('requestfailed', req => {
      if (req.url().endsWith('/api/library/search') && req.failure()?.errorText === 'net::ERR_ABORTED') aborted++
    })
    await page.goto('/')
    await button('论文库').click()
    await button('CompareCancel').click()
    await button('全文研究').click()
    const input = page.getByLabel('全文关键词')
    const scope = page.getByRole('form', { name: '本机全文检索' })
    await input.fill(' Feedback ')
    await button('查找').click()
    await button('对照另一种检索方式').click()
    expect(requests).toHaveLength(1)
    await button('对照查找').click()
    await expect.poll(() => requests.length).toBe(2)
    await button('取消对照').click()
    await expect.poll(() => aborted).toBe(1)
    await expect(scope.locator('.hit')).toHaveCount(1)
    await button('对照查找').click()
    await expect.poll(() => requests.length).toBe(3)
    await input.fill('Unique')
    await expect.poll(() => aborted).toBe(2)
    release()
    await expect(scope.getByRole('alert')).toHaveCount(0)
    await expect(scope.locator('.hit')).toHaveCount(0)
    await expect(button('对照查找')).toHaveCount(0)
    exit = 'error'
    await input.fill('Feedback')
    await button('查找').click()
    await button('对照另一种检索方式').click()
    await button('对照查找').click()
    await expect(scope.getByRole('alert')).toContainText('测试中断本次本机编码')
    await expect(scope.locator('.hit')).toHaveCount(1)
    await page.getByLabel('研究问题', { exact: true }).fill('Which source?')
    await button('开始研究').click()
    const dialog = page.getByRole('dialog', { name: '确认全文研究' })
    await expect(dialog).toContainText('关键词 · BM25')
    await dialog.getByRole('button', { name: '取消' }).click()
    exit = 'stale'
    await button('对照查找').click()
    await expect(scope.getByRole('alert')).toContainText('重新查找')
    await expect(scope.locator('.hit')).toHaveCount(0)
    await expect(button('对照查找')).toHaveCount(0)
    expect(requests).toEqual(Array(6).fill('/api/library/search'))
  } finally {
    release()
    await page.request.delete('/api/library/' + paper.id)
  }
})
