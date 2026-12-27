import { expect, test } from '@playwright/test'

test('missing local assets leave retry instructions and a manual reload opens the workbench', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 430 })
  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' })
  const requests: string[] = []
  page.on('request', request => requests.push(new URL(request.url()).pathname))
  await page.route('**/assets/**', route => route.fulfill({ status: 404 }))
  const response = await page.goto('/')
  expect(response?.headers()['content-security-policy']).toContain("script-src 'self'")
  const help = page.locator('#startup-help')
  await expect(help.getByRole('heading', { name: '工作台尚未打开' })).toBeVisible()
  await expect(help).toContainText('按 ⌘Q 退出')
  await expect(help).toContainText('刷新当前页面')
  await expect(help).toContainText('保留原有数据目录')
  expect(await help.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true)
  expect(requests.filter(path => path === '/')).toHaveLength(1)
  expect(requests.some(path => path.startsWith('/api/'))).toBe(false)

  await page.unroute('**/assets/**')
  await page.reload()
  await expect(page.getByRole('button', { name: '论文库', exact: true })).toBeVisible()
  await expect(help).toHaveCSS('display', 'none')
})

test('the hint starts hidden and remains available if the entry module fails to execute', async ({ page }) => {
  // The document becomes interactive before its deferred module executes.
  await page.addInitScript(() => {
    document.addEventListener('readystatechange', () => {
      if (document.readyState === 'interactive') {
        const hint = document.getElementById('startup-help')
        if (hint) hint.dataset.initialVisibility = getComputedStyle(hint).visibility
      }
    })
  })
  await page.route('**/assets/*.js', route => route.fulfill({
    contentType: 'text/javascript', body: 'throw new Error("Synthetic startup failure")',
  }))
  const failed = page.waitForEvent('pageerror', { timeout: 5_000 })
  await page.goto('/')
  expect((await failed).message).toContain('Synthetic startup failure')
  const help = page.locator('#startup-help')
  await expect(help).toHaveAttribute('data-initial-visibility', 'hidden')
  await expect(help).toBeVisible()
  await expect(page.locator('#app')).toBeEmpty()
})
