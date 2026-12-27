import { expect, test } from '@playwright/test'

test('paper coverage explains promotions, preserves original positions and never repeats a search on filter', async ({ page }, info) => {
  const ids: string[] = []
  const names = ['Orbit', 'Forest', 'Harbor']
  const data = [
    Array.from({ length: 8 }, (_, n) => '<p style="break-after:page">feedback feedback feedback orbit ' + n + '</p>').join(''),
    '<p>Forest method</p><p style="break-before:page">feedback ' + 'forest example '.repeat(24) + '</p>',
    '<p>harbor control case</p>',
  ]
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  try {
    for (const [i, title] of names.entries()) {
      await page.setContent(data[i])
      const imported = await page.request.post('/api/library/import?title=' + title, {
        data: await page.pdf(), headers: { 'Content-Type': 'application/pdf' },
      })
      expect(imported.ok()).toBe(true)
      ids.push((await imported.json()).id)
    }
    const posts: string[] = []
    await page.route('**/api/**', route => {
      if (route.request().method() === 'POST') {
        const path = new URL(route.request().url()).pathname
        posts.push(path)
        if (path !== '/api/library/search') return route.abort()
      }
      return route.continue()
    })
    await page.goto('/')
    await button('论文库').click()
    await button(names[0]).click()
    await button('全文研究').click()
    await button(names[1]).click()
    await button(names[2]).click()
    const form = page.getByRole('form', { name: '本机全文检索' })
    const input = form.getByLabel('全文关键词')
    await input.fill('feedback')
    await button('查找').click()
    await expect(form.getByRole('status')).toContainText('共返回 8 个片段')
    await button('查看排名依据').click()
    const hits = form.locator('.hit')
    await expect(hits).toHaveCount(8)
    await expect(hits.nth(1)).toContainText('Forest · 第 2 页')
    await expect(hits.nth(1)).toContainText('BM25 相关性第 9 · 展示第 2')
    await expect(hits.nth(1)).toContainText('覆盖前移')
    await expect(hits.nth(2)).toContainText('覆盖后移')
    await form.getByRole('button', { name: /篇 Forest，1 个片段/ }).click()
    await expect(hits).toHaveCount(1)
    await expect(hits).toContainText('展示第 2')
    await hits.click()
    const preview = page.getByRole('dialog', { name: '查看 PDF 原页' })
    await expect(preview.getByLabel('阅读页码')).toHaveText('第 2 / 2 页')
    await expect(preview.locator('[data-page="2"] .textLayer')).toContainText('forest')
    await button('关闭原页').click()
    await page.setViewportSize({ width: 390, height: 850 })
    await page.emulateMedia({ colorScheme: 'dark' })
    await form.screenshot({ path: info.outputPath('ranks.png') })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
    await form.getByRole('button', { name: /篇 Harbor，0 个片段/ }).click()
    await expect(form).toContainText('本次返回中没有这篇论文的片段')
    await expect(hits).toHaveCount(0)
    await button('全部 8').click()
    await expect(hits).toHaveCount(8)
    await input.fill('orbit')
    await expect(form.getByRole('group', { name: '筛选本次片段' })).toHaveCount(0)
    await expect(hits).toHaveCount(0)
    expect(posts).toEqual(['/api/library/search'])
  } finally {
    for (const id of ids) await page.request.delete('/api/library/' + id)
  }
})
