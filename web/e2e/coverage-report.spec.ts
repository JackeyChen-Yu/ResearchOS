import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { expect, test } from '@playwright/test'

test('public PDF report connects original ranks to archived context in a disconnected browser', async ({ page, context }, info) => {
  const root = resolve(process.cwd(), '..')
  const python = resolve(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const out = info.outputPath('coverage.html')
  execFileSync(python, ['examples/phase11/coverage_report.py', '--output', out], { cwd: root, windowsHide: true })
  const errors: string[] = []
  const requests: string[] = []
  page.on('pageerror', err => errors.push(err.name))
  page.on('request', req => { if (!req.url().startsWith('file:')) requests.push(req.resourceType()) })
  await context.setOffline(true)
  await page.setViewportSize({ width: 1280, height: 960 })
  await page.goto(pathToFileURL(out).href)
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await expect(page.locator('#reason')).toContainText('原第 28 名进入展示第 2 位')
  await expect(page.locator('#before li').nth(4)).toContainText('移出')
  await expect(page.locator('#after li').nth(1)).toContainText('原第 28')
  await expect(page.locator('#flow tr')).toHaveCount(4)
  await expect(page.locator('#flow td:last-child span')).toHaveCount(3)
  await page.screenshot({ path: info.outputPath('coverage.png'), fullPage: true })
  await button('交叉编码器重排').click()
  await button('检索 3').click()
  await expect(page.locator('#lines path')).toHaveCount(5)
  await expect(page.locator('#reason')).toContainText('展示顺序保持不变')
  await expect(page.locator('#lost')).toContainText('「环境观察」已在展示前五出现')
  await expect(page.locator('#flow td:last-child span')).toHaveCount(1)
  await button('检索 2').click()
  await expect(page.locator('#reason')).toContainText('原第 36')
  await page.emulateMedia({ colorScheme: 'dark' })
  await page.locator('summary').click()
  for (const width of [750, 390, 320]) {
    await page.setViewportSize({ width, height: 830 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
    if (width === 390) await page.screenshot({ path: info.outputPath('coverage-dark.png'), fullPage: true })
  }
  for (const mode of ['BM25', 'E5 向量', 'RRF 融合', '交叉编码器重排']) {
    await button(mode).click()
    for (const n of [1, 2, 3, 4]) {
      await button('检索 ' + n).click()
      await expect(page.locator('#after li')).toHaveCount(5)
      await expect(page.locator('#before li')).toHaveCount(5)
      await expect(page.locator('main')).not.toContainText(/NaN|undefined/)
    }
  }
  expect(requests).toEqual([])
  expect(errors).toEqual([])
})
