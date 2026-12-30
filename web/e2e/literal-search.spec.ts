import { expect, test } from '@playwright/test'

if (!process.env.RESEARCHOS_E2E_LAB) test('literal pages preserve exact marks and reject stale batches', async ({ page }) => {
  await page.setContent(Array.from({ length: 13 }, (_, i) =>
    '<p style="break-after:page">Case ' + (i + 1) + ' 195.3% is different from 95.3% and 95.3%.</p>').join(''))
  const saved = await page.request.post('/api/library/import?title=LiteralPages', {
    headers: { 'Content-Type': 'application/pdf' }, data: await page.pdf(),
  })
  expect(saved.ok()).toBeTruthy()
  const item = await saved.json()
  const writes: number[] = []
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  let hold = false
  let temporary = true
  let release!: () => void
  const pending = new Promise<void>(resolve => { release = resolve })
  try {
    await page.setContent('<p>Replacement file 95.3%</p>')
    const replacement = await page.pdf()
    await page.setViewportSize({ width: 360, height: 720 })
    await page.route('**/*', async route => {
      const request = route.request()
      const url = new URL(request.url())
      if (url.hostname !== '127.0.0.1') return route.abort()
      if (request.method() === 'GET') return route.continue()
      if (url.pathname !== '/api/library/search') return route.abort()
      const body = request.postDataJSON()
      expect(body.automatic).toBe(true)
      expect(body.pdf_versions).toEqual({ [item.id]: item.pdf_sha256 })
      writes.push(body.literal_offset)
      if (temporary && body.literal_offset === 8) {
        temporary = false
        return route.fulfill({ status: 503, json: { detail: '本机服务繁忙' } })
      }
      if (hold) {
        await pending
        return route.abort()
      }
      return route.continue()
    })
    await page.goto('/')
    await button('论文库').click()
    await button('LiteralPages').click()
    await button('全文研究').click()
    const form = page.getByRole('form', { name: '本机全文检索' })
    const input = form.getByLabel('全文关键词')
    await input.fill('95.3%')
    await button('查找').click()
    const status = form.getByRole('status')
    await expect(status).toContainText('13 页共 26 处')
    await expect(form.locator('.hit')).toHaveCount(8)
    const first = form.locator('.hit').first()
    await expect(first.locator('mark')).toHaveText('95.3%')
    await expect(first.locator('.exact')).toContainText('195.3% is different from 95.3%')
    expect(await first.locator('mark').evaluate(node => node.previousSibling?.textContent)).toContain('195.3%')
    await expect(button('上一批')).toBeDisabled()
    await button('下一批').click()
    await expect(form.getByRole('alert')).toContainText('翻页失败')
    await expect(status).toContainText('第 1–8 个匹配页')
    await expect(form.locator('.hit')).toHaveCount(8)
    await button('重试').click()
    await expect(status).toContainText('第 9–13 个匹配页')
    await expect(form.locator('.hit')).toHaveCount(5)
    await expect(button('下一批')).toBeDisabled()
    await form.getByRole('button', { name: /LiteralPages · 第 13 页/ }).click()
    const preview = page.getByRole('dialog', { name: '查看 PDF 原页' })
    await expect(preview.getByLabel('阅读页码')).toHaveText('第 13 / 13 页')
    await preview.locator('summary').first().click()
    await expect(preview.locator('details mark')).toHaveText('95.3%')
    await button('关闭原页').click()
    await button('上一批').click()
    await expect(status).toContainText('第 1–8 个匹配页')
    hold = true
    const sent = page.waitForRequest('**/api/library/search')
    await button('下一批').click()
    await sent
    await button('取消查找').click()
    release()
    await expect(status).toContainText('第 1–8 个匹配页')
    await expect(first.locator('mark')).toHaveText('95.3%')
    await input.fill('other')
    await expect(form.locator('.hit')).toHaveCount(0)
    await expect(form.getByRole('group', { name: '原文匹配翻页' })).toHaveCount(0)
    hold = false
    await input.fill('95.3%')
    await button('查找').click()
    await expect(status).toContainText('第 1–8 个匹配页')
    const path = '/api/library/' + item.id + '/pdf'
    expect((await page.request.delete(path)).ok()).toBeTruthy()
    const changed = await page.request.post(path, {
      headers: { 'Content-Type': 'application/pdf' }, data: replacement,
    })
    expect(changed.ok()).toBeTruthy()
    const stale = page.waitForResponse('**/api/library/search')
    await button('下一批').click()
    expect((await stale).status()).toBe(409)
    await expect(form.getByRole('alert')).toContainText('PDF 已更换')
    await expect(form.locator('.hit')).toHaveCount(0)
    await expect(button('下一批')).toHaveCount(0)
    await expect(button('重试')).toHaveCount(0)
    expect(writes).toEqual([0, 8, 8, 0, 8, 0, 8])
  } finally {
    release()
    await page.request.delete('/api/library/' + item.id)
  }
})

test('only the production quick lookup requests literal matching and opens the right page', async ({ page }) => {
  const lab = !!process.env.RESEARCHOS_E2E_LAB
  await page.setContent('<p>A red marker and a blue marker.</p><p style="break-before: page">Red blue 95.3%</p>')
  const saved = await page.request.post('/api/library/import?title=LiteralLookup', {
    headers: { 'Content-Type': 'application/pdf' }, data: await page.pdf(),
  })
  expect(saved.ok()).toBeTruthy()
  const paper = await saved.json()
  const writes: string[] = []
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  try {
    await page.route('**/*', route => {
      const req = route.request()
      const url = new URL(req.url())
      if (url.hostname !== '127.0.0.1') return route.abort()
      if (req.method() !== 'GET') {
        writes.push(url.pathname)
        if (url.pathname !== '/api/library/search') return route.abort()
      }
      return route.continue()
    })
    await page.goto('/')
    await button('论文库').click()
    await button('LiteralLookup').click()
    await button('全文研究').click()
    const form = page.getByRole('form', { name: '本机全文检索' })
    const search = async (query: string) => {
      await form.getByLabel('全文关键词').fill(query)
      const received = page.waitForResponse(res => res.url().endsWith('/api/library/search'))
      await button('查找').click()
      const response = await received
      expect(response.ok()).toBeTruthy()
      const body = response.request().postDataJSON()
      expect(body.pdf_versions).toEqual({ [paper.id]: paper.pdf_sha256 })
      if (lab) expect(body).not.toHaveProperty('automatic')
      else expect(body.automatic).toBe(true)
      return response.json()
    }
    const found = await search('“red blue”')
    if (lab) {
      expect(found).not.toHaveProperty('literal')
      expect(found.ranking.method).toBe('pdf_bm25')
      expect(writes).toEqual(['/api/library/search'])
      return
    }
    expect(found.literal).toBe('phrase')
    expect(found.hits).toHaveLength(1)
    await expect(form.getByRole('status')).toContainText('按原文匹配')
    await form.getByRole('button', { name: /LiteralLookup · 第 2 页/ }).click()
    const preview = page.getByRole('dialog', { name: '查看 PDF 原页' })
    await expect(preview.getByLabel('阅读页码')).toHaveText('第 2 / 2 页')
    await button('关闭原页').click()
    await search('"blue red"')
    await expect(form.getByRole('status')).toContainText('没有找到连续原文')
    await expect(form.locator('.hit')).toHaveCount(0)
    await search('5.3%')
    await expect(form.getByRole('status')).toContainText('没有找到该数值')
    await search('10.5555/absent')
    await expect(form.getByRole('status')).toContainText('正文中未找到该标识')
    expect(writes).toEqual(Array(4).fill('/api/library/search'))
  } finally {
    await page.request.delete('/api/library/' + paper.id)
  }
})
