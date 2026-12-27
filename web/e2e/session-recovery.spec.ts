import { expect, test, type Page } from '@playwright/test'

const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })

for (const fault of ['disabled', 'full']) {
  test('an accepted run remains accessible with session storage ' + fault, async ({ page }) => {
    const errors: string[] = []
    page.on('pageerror', error => errors.push(error.message))
    await page.addInitScript(mode => {
      if (mode === 'disabled') {
        Object.defineProperty(window, 'sessionStorage', {
          get() { throw new DOMException('Storage unavailable', 'SecurityError') },
        })
      } else {
        Storage.prototype.setItem = () => { throw new DOMException('Storage full', 'QuotaExceededError') }
      }
    }, fault)
    const run = {
      run_id: 'fixture-id', question: '在当前窗口查看研究', mode: 'live', status: 'completed',
      plans: [], report_ready: true, source: 'online',
    }
    let submitted = 0, deleted = 0
    await page.route('**/api/preferences', route => route.fulfill({ json: {
      provider: 'compatible', model: 'fixture', has_key: true, arxiv_enabled: true, editable: true,
    } }))
    await page.route(/\/api\/runs(?:[/?]|$)/, route => {
      const request = route.request()
      const path = new URL(request.url()).pathname
      if (path === '/api/runs' && request.method() === 'POST') {
        submitted++
        return route.fulfill({ status: 202, json: { run_id: run.run_id, status: 'queued' } })
      }
      if (path === '/api/runs/fixture-id' && request.method() === 'DELETE') {
        deleted++
        return route.fulfill({ status: 204 })
      }
      if (path === '/api/runs') return route.fulfill({ json: deleted ? [] : [run] })
      if (path.endsWith('/events')) return route.fulfill({
        contentType: 'text/event-stream', body: 'event: settled\ndata: {}\n\n',
      })
      if (path.endsWith('/report')) return route.fulfill({ json: {
        ...run, title: '已受理的研究报告', references: [], sections: [], limitations: [], summary_claims: [],
      } })
      return route.fulfill({ json: run })
    })
    await page.goto('/')
    await page.getByLabel('研究问题').fill(run.question)
    await button(page, '开始研究').click()
    await expect(page.getByRole('heading', { name: run.question })).toBeVisible()
    await button(page, '新建研究').click()
    await expect(page.getByLabel('研究问题')).toHaveValue('')
    await button(page, '研究历史').click()
    await button(page, '直接打开报告').click()
    await expect(page.getByRole('heading', { name: '已受理的研究报告' })).toBeVisible()
    await page.getByRole('main').getByRole('button', { name: '研究历史' }).click()
    await button(page, '删除记录').click()
    await button(page, '确认删除').click()
    await expect(page.getByText('还没有研究记录。')).toBeVisible()
    expect({ submitted, deleted, errors }).toEqual({ submitted: 1, deleted: 1, errors: [] })
  })
}

for (const change of ['replacement', 'deletion']) {
  test('a PDF reply remains readable after another window performs ' + change, async ({ page, context }) => {
    const title = 'Temporary-' + change
    const late = change === 'deletion'
    const other = await context.newPage()
    await page.setContent('<p>PRIVATE EXCERPT ' + change + '</p>')
    const saved = await page.request.post('/api/library/import?title=' + title, {
      headers: { 'Content-Type': 'application/pdf' }, data: await page.pdf(),
    })
    expect(saved.ok()).toBe(true)
    const paper = await saved.json()
    const path = '/api/library/' + paper.id
    let release!: () => void
    const gate = new Promise<void>(resolve => { release = resolve })
    let calls = 0
    try {
      await page.route('**/api/library/*/explain', async route => {
        calls++
        expect(route.request().postDataJSON()).not.toHaveProperty('title')
        if (late) await gate
        await route.fulfill({ json: {
          answer: 'Temporary answer', model: 'PRIVATE MODEL', input_tokens: 4, output_tokens: 7,
        } })
      })
      await other.setContent('<p>Different edition</p>')
      const replacement = await other.pdf()
      for (const tab of [page, other]) {
        await tab.bringToFront()
        await tab.goto('/')
        await button(tab, '论文库').click()
        await button(tab, title).click()
      }
      await page.bringToFront()
      await button(page, '阅读 PDF').click()
      await button(page, '解读本页').click()
      await page.getByLabel('向模型提问').fill('Temporary question')
      await button(page, '开始解读').click()
      await expect.poll(() => calls).toBe(1)
      if (!late) await expect(page.getByText('Temporary answer')).toBeVisible()
      await button(page, '关闭解读').click()
      await button(page, '返回列表').click()
      await other.bringToFront()
      await expect(button(other, '本窗口解读 · 1')).toHaveCount(0)
      if (late) {
        await button(other, '删除论文').click()
        await button(other, '确认删除').click()
        await expect(button(other, title)).toHaveCount(0)
      } else {
        await button(other, '移除 PDF').click()
        await button(other, '确认移除').click()
        await other.getByLabel('关联 PDF').setInputFiles({
          name: 'edition.pdf', mimeType: 'application/pdf', buffer: replacement,
        })
        await expect(other.getByText('PDF 已保存到本机')).toBeVisible()
      }
      await page.bringToFront()
      await button(page, '刷新论文库').click()
      if (late) await expect(button(page, title)).toHaveCount(0)
      else {
        await expect(page.getByRole('link', { name: '导出 PDF' })).not.toHaveAttribute('href', new RegExp(paper.pdf_sha256))
        await button(page, '阅读 PDF').click()
        await expect(button(page, '解读本页')).toBeEnabled()
        await expect(button(page, '查看解读结果')).toHaveCount(0)
        await button(page, '返回列表').click()
      }
      await page.setViewportSize({ width: 390, height: 720 })
      await page.emulateMedia({ colorScheme: 'dark' })
      await button(page, '本窗口解读 · 1').press('Enter')
      const dialog = page.getByRole('dialog', { name: '本窗口的 PDF 解读' })
      const clear = button(page, '清除这条解读')
      await expect(dialog).toContainText(title)
      await expect(dialog).toContainText('未找到原版 PDF')
      if (late) {
        await expect(dialog).toContainText('正在解读')
        await expect(clear).toHaveCount(0)
        release()
      }
      const record = dialog.getByLabel('解读记录 1')
      await expect(record).toHaveValue('Temporary question\nTemporary answer\n输入 4 · 输出 7 Token')
      await expect(dialog).not.toContainText('PRIVATE')
      await expect(record).not.toBeEditable()
      await expect(button(page, '解读加入笔记')).toHaveCount(0)
      expect(await dialog.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
      expect(await page.evaluate(() => JSON.stringify([sessionStorage, localStorage]))).not.toMatch(/Temporary|PRIVATE/)
      const state = () => page.evaluate(() => window.researchOSCloseState?.())
      await expect.poll(state).toBe('edits')
      await page.keyboard.press('Escape')
      await expect(button(page, '本窗口解读 · 1')).toBeFocused()
      await expect(page.getByLabel('解读记录 1')).toHaveCount(0)
      await button(page, '本窗口解读 · 1').press('Enter')
      await clear.press('Enter')
      await expect(button(page, '保留')).toBeFocused()
      await page.keyboard.press('Escape')
      await expect(clear).toBeFocused()
      await clear.click()
      await button(page, '确认清除').click()
      await expect(dialog).toHaveCount(0)
      await expect(page.getByLabel('搜索论文')).toBeFocused()
      await expect.poll(state).toBe('safe')
      if (!late) expect((await (await page.request.get(path)).json()).notes).toBe('')
      expect(calls).toBe(1)
    } finally {
      release()
      await other.close()
      await page.request.delete(path)
    }
  })
}
