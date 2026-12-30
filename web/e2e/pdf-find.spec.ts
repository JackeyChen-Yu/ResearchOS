import { expect, test, type Page } from '@playwright/test'

async function fixture(page: Page, title: string) {
  // Multiple hits inside one PDF.js run, at opposite ends of a page and
  // beyond the virtualized reader window. No library or provider fixtures.
  await page.setContent('<title>' + title + '</title><style>p{font: 18px sans-serif}</style>' +
    '<p>Trace one and Trace two</p><p>Trace three</p><p style="margin-top: 730px">Trace four</p>' +
    [2, 3, 4, 5, 6, 7].map(i => '<p style="break-before: page">' +
      (i === 7 ? 'Trace five' : 'Unrelated paragraph') + '</p>').join(''))
  const record = await page.request.post('/api/library/import?title=' + title, {
    data: await page.pdf(), headers: { 'Content-Type': 'application/pdf' },
  })
  expect(record.ok()).toBe(true)
  const path = '/api/library/' + (await record.json()).id
  await page.goto('/')
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await button('论文库').click()
  await button(title).click()
  await button('阅读 PDF').click()
  await button('搜索全文').click()
  const field = page.getByLabel('搜索关键词')
  await field.fill('trace')
  await field.press('Enter')
  const status = page.getByRole('search').getByRole('status')
  await expect(status).toContainText('1 / 5 处 · 2 页匹配')
  return { field, button, status, path }
}

test('PDF find visits each occurrence, retains page controls and survives virtual redraw', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 700 })
  const { field, button, status } = await fixture(page, 'ReaderOccurrences')
  const position = page.getByLabel('阅读页码')
  const first = page.locator('[data-page="1"]')
  const mark = first.locator('.current-match').first()
  await expect(mark).toBeInViewport()
  const left = await mark.evaluate(tag => tag.getBoundingClientRect().left)
  await field.press('Enter')
  await expect(status).toContainText('2 / 5 处')
  await expect.poll(() => mark.evaluate(tag => tag.getBoundingClientRect().left)).toBeGreaterThan(left)
  await field.press('Enter')
  await button('下一处匹配').click()
  await expect(status).toContainText('4 / 5 处')
  await expect(position).toHaveText('第 1 / 7 页')
  await expect(mark).toBeInViewport()
  const canvas = await first.locator('canvas').evaluate(tag => tag.width)
  await button('放大').click()
  await expect.poll(() => first.locator('canvas').evaluate(tag => tag.width)).toBeGreaterThan(canvas)
  await expect(mark).toBeInViewport()
  await field.press('Enter')
  await expect(status).toContainText('5 / 5 处')
  await expect(position).toHaveText('第 7 / 7 页')
  await expect(first.locator('canvas')).toHaveCount(0)
  await field.press('Shift+Enter')
  await expect(status).toContainText('4 / 5 处')
  await expect(mark).toBeInViewport()
  await button('下一个匹配页').click()
  await expect(position).toHaveText('第 7 / 7 页')
  await button('上一个匹配页').click()
  await expect(status).toContainText('1 / 5 处')
  await button('上一处匹配').click()
  await expect(status).toContainText('5 / 5 处')
  await field.press('Enter')
  await expect(mark).toBeInViewport()
  await expect(status).toContainText('1 / 5 处')
  // Highlight overlays must leave actual text nodes and selected notes intact.
  const selected = await first.evaluate(sheet => {
    const text = sheet.querySelector('.textLayer span.match')?.firstChild
    if (!text) throw new Error('Text layer unavailable')
    window.getSelection()?.setBaseAndExtent(text, 0, text, 5)
    return window.getSelection()?.toString()
  })
  expect(selected).toBe('Trace')
  await button('摘录选区').click()
  await expect(page.getByLabel('阅读笔记')).toHaveValue('第 1 页 · 原文摘录\nTrace')
  await field.press('Escape')
  await expect(button('搜索全文')).toBeFocused()
  await expect(page.locator('.current-match, .match')).toHaveCount(0)
})

test('small-screen search resets on keyword change and never transfers results to a replacement PDF', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const { field, button, status, path } = await fixture(page, 'ReaderReplacement')
  await field.press('Enter')
  await expect(status).toContainText('2 / 5 处')
  expect(await page.getByRole('search').evaluate(form => form.scrollWidth <= form.clientWidth + 1)).toBe(true)
  await field.fill('absent')
  await expect(page.locator('.current-match, .match')).toHaveCount(0)
  await field.press('Enter')
  await expect(status).toContainText('无匹配页')
  const other = await page.context().newPage()
  await other.setContent('<p>Replacement PDF</p>')
  const file = await other.pdf()
  await other.close()
  expect((await page.request.delete(path + '/pdf')).ok()).toBe(true)
  expect((await page.request.post(path + '/pdf', {
    data: file, headers: { 'Content-Type': 'application/pdf' },
  })).ok()).toBe(true)
  await field.fill('trace')
  await field.press('Enter')
  await button('返回列表').click()
  await button('刷新论文库').click()
  await button('阅读 PDF').click()
  await expect(page.getByLabel('阅读页码')).toHaveText('第 1 / 1 页')
  await expect(page.locator('.current-match, .match')).toHaveCount(0)
  await button('搜索全文').click()
  await field.fill('trace')
  await field.press('Enter')
  await expect(status).toContainText('无匹配页')
})
