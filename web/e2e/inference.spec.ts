import { expect, test } from '@playwright/test'

// Opt in with an external weights directory. Never download or use a remote endpoint.
if (process.env.RESEARCHOS_E2E_MODELS && process.env.RESEARCHOS_E2E_LAB) {
  test('installed CPU models search a real PDF and report the inference settings actually used', async ({ page }, info) => {
    test.setTimeout(90_000)
    await page.setContent('<p>Paper retrieval evidence and grounding</p><p style="break-before:page">Feedback method and evaluation</p>')
    const pdf = await page.pdf()
    const saved = await page.request.post('/api/library/import?title=LocalInference56', {
      headers: { 'Content-Type': 'application/pdf' }, data: pdf,
    })
    expect(saved.ok()).toBe(true)
    const id = (await saved.json()).id
    const externalResponses: string[] = []
    const writes: string[] = []
    const origin = new URL(saved.url()).origin
    const external = (url: URL) => ['https:', 'http:'].includes(url.protocol) && url.origin !== origin
    page.on('response', response => {
      if (external(new URL(response.url()))) externalResponses.push(response.request().resourceType())
    })
    await page.route('**/*', async route => {
      const req = route.request()
      const url = new URL(req.url())
      // Installed browser tools can inject unrelated requests. Deny external HTTP
      // throughout the test and allow only search writes to the local API.
      if (external(url)) return route.abort()
      if (url.origin === origin && url.pathname.startsWith('/api/') && req.method() === 'POST') {
        writes.push(url.pathname)
        if (url.pathname !== '/api/library/search') return route.abort()
      }
      return route.continue()
    })
    const button = (name: string) => page.getByRole('button', { name, exact: true })
    try {
      await page.goto('/')
      await button('论文库').click()
      await button('LocalInference56').click()
      await button('全文研究').click()
      const mode = page.getByRole('combobox', { name: '检索方式' })
      const input = page.getByLabel('全文关键词')
      const scope = page.getByRole('form', { name: '本机全文检索' })
      const details = scope.locator('details.inference')
      await input.fill('feedback')
      for (const method of ['rrf', 'rerank', 'baseline']) {
        await mode.selectOption(method)
        await expect(details).toHaveCount(0)
        const received = page.waitForResponse(res => res.url().endsWith('/api/library/search'), { timeout: 45_000 })
        await button('查找').click()
        const response = await received
        expect(response.ok()).toBe(true)
        const result = await response.json()
        expect(result.ranking.method).toBe(method === 'baseline' ? 'pdf_bm25' : method)
        expect(result.ranking.coverage).toBe(false)
        expect(result.hits.some((hit: { page: number }) => hit.page === 2)).toBe(true)
        await expect(scope.getByRole('status')).toContainText('共返回')
        await scope.getByText('查看排名依据').click()
        await expect(scope.locator('.rank-info')).toHaveCount(result.hits.length)
        if (method === 'rerank') {
          await expect(scope.locator('.rank-info').first()).toContainText('重排前展示')
          await expect(scope.getByText(/RRF 常数 60/)).toBeVisible()
        }
        if (method === 'baseline') {
          expect(result.inference).toBeUndefined()
          await expect(details).toHaveCount(0)
          continue
        }
        expect(result.encoding.passages).toBe(method === 'rrf' ? 2 : 0)
        expect(result.encoding.scored_pairs).toBe(method === 'rrf' ? 0 : 2)
        await scope.getByText('本机推理配置').click()
        await expect(details).toContainText('E5 每批最多 8 段')
        await expect(details).not.toContainText('unavailable')
        await expect(details).toContainText('ONNX Runtime ' + result.inference.runtime.onnxruntime)
        if (method === 'rerank') {
          await expect(details).toContainText('重排每批最多 8 对')
          await page.setViewportSize({ width: 390, height: 860 })
          await expect(scope.getByRole('status')).toContainText('已复用段落向量')
          expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
          await scope.screenshot({ path: info.outputPath('inference.png') })
        } else {
          await expect(details).not.toContainText('重排每批')
        }
      }
      // Use the current BM25 result, querying the local RRF only once.
      await button('对照另一种检索方式').click()
      const compare = scope.getByRole('region', { name: '本机检索对照' })
      await expect(compare.getByLabel('对照方式')).toHaveValue('rrf')
      expect(writes).toHaveLength(3)
      await button('对照查找').click()
      await expect(compare.getByRole('status')).toContainText('共同 1 段')
      await expect(compare.getByRole('status')).toContainText('新增 1 段，涉及 1 个')
      await expect(mode).toHaveValue('baseline')
      await button('新增').click()
      await expect(compare.locator('.passage')).toHaveCount(1)
      await compare.locator('.passage').click()
      const dialog = page.getByRole('dialog', { name: '查看 PDF 原页' })
      await expect(dialog.getByLabel('阅读页码')).toHaveText('第 1 / 2 页')
      await button('关闭原页').click()
      await button('全部').click()
      await expect(compare.locator('.passage')).toHaveCount(2)
      await scope.screenshot({ path: info.outputPath('real-comparison.png') })
      await button('关闭对照').click()
      await expect(scope.locator('.hit')).toHaveCount(1)
      await expect(scope.locator('.hit')).toContainText('第 2 页')
      expect(writes).toEqual(Array(4).fill('/api/library/search'))
      expect(externalResponses).toEqual([])
    } finally {
      await page.request.delete('/api/library/' + id)
    }
  })

  test('alternating PDF selections reuse only the matching matrix, never a query', async ({ page }) => {
    test.setTimeout(90_000)
    const ids: string[] = []
    const button = (name: string) => page.getByRole('button', { name, exact: true })
    const names = ['Preview Alpha', 'Preview Beta']
    const requests: string[] = []
    try {
      for (const name of names) {
        await page.setContent('<p>' + name + ' method and experiment setup</p>')
        const saved = await page.request.post('/api/library/import?title=' + encodeURIComponent(name), {
          headers: { 'Content-Type': 'application/pdf' }, data: await page.pdf(),
        })
        expect(saved.ok()).toBe(true)
        ids.push((await saved.json()).id)
      }
      await page.route('**/api/**', route => {
        const request = route.request()
        if (request.method() !== 'POST') return route.continue()
        const url = new URL(request.url())
        requests.push(url.pathname)
        return url.pathname === '/api/library/search' ? route.continue() : route.abort()
      })
      await page.goto('/')
      await button('论文库').click()
      await button(names[0]).click()
      await button('全文研究').click()
      const form = page.getByRole('form', { name: '本机全文检索' })
      for (const [i, count] of [1, 2, 0, 0].entries()) {
        if (i) await button(names[1]).click()
        await page.getByRole('combobox', { name: '检索方式' }).selectOption(i < 2 ? 'rrf' : 'embedding')
        await form.getByLabel('全文关键词').fill(i < 2 ? 'method' : 'experiment')
        const response = page.waitForResponse(res => res.url().endsWith('/api/library/search'), { timeout: 45_000 })
        await button('查找').click()
        const result = await (await response).json()
        expect(result.encoding).toEqual({ passages: count, queries: 1, scored_pairs: 0 })
        expect(result.hits).toHaveLength(i % 2 + 1)
        await expect(form.getByRole('status')).toContainText(count ? '共返回' : '已复用段落向量')
        await expect(form.locator('.hit')).toHaveCount(i % 2 + 1)
      }
      expect(requests).toEqual(Array(4).fill('/api/library/search'))
    } finally {
      for (const id of ids) await page.request.delete('/api/library/' + id)
    }
  })
}
