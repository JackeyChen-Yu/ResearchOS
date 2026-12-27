import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { expect, test } from '@playwright/test'

test('paper-paired coverage can be reversed and checked without a network', async ({ page, context }, info) => {
  const root = resolve(process.cwd(), '..')
  const python = resolve(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const output = info.outputPath('pairs.html')
  execFileSync(python, ['examples/phase11/paper_pairs.py', '--output', output], { cwd: root, windowsHide: true })
  const errors: string[] = []
  page.on('pageerror', err => errors.push(err.name))
  page.on('request', request => { if (!request.url().startsWith('file:')) errors.push('network') })
  await context.setOffline(true)
  await page.setViewportSize({ width: 1250, height: 1000 })
  await page.goto(pathToFileURL(output).href)
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await expect(page.locator('.case')).toHaveCount(20)
  await expect(page.locator('.case.up')).toHaveCount(3)
  await expect(page.locator('.case.down')).toHaveCount(3)
  await expect(page.locator('#ci')).toHaveText('−25.0 至 +25.0')
  await expect(page.locator('#loo')).toHaveText('−5.3 至 +5.3')
  await page.locator('.case.up').first().click()
  await expect(page.locator('#preview')).toContainText('−5.3 个百分点')
  await page.screenshot({ path: info.outputPath('pairs-wide.png'), fullPage: true })
  await button('清除选择').click()
  await expect(page.locator('#cases [aria-pressed=true]')).toHaveCount(0)
  await button('多段 8').click()
  await expect(page.locator('.case')).toHaveCount(8)
  await expect(page.locator('#ci')).toContainText('未估计')
  await expect(page.locator('.diff b')).toHaveText('−12.5')
  await button('交换方案').click()
  await expect(page.locator('.diff b')).toHaveText('+12.5')
  await expect(page.locator('#loo')).toHaveText('0 至 +28.6')
  await button('全部 20').click()
  await page.getByLabel('方案 A', { exact: true }).selectOption('embedding')
  await page.getByLabel('方案 B', { exact: true }).selectOption('rerank')
  await expect(page.locator('.diff b')).toHaveText('−10.0')
  await expect(page.locator('#ci')).toHaveText('−30.0 至 +10.0')
  await page.emulateMedia({ colorScheme: 'dark' })
  for (const width of [920, 680, 500, 390, 320]) {
    await page.setViewportSize({ width, height: 820 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    if (width === 390) await page.screenshot({ path: info.outputPath('pairs-dark.png'), fullPage: true })
  }
  await page.locator('summary').click()
  await expect(page.locator('#method')).toContainText('2000 次')
  expect(errors).toEqual([])
})
