import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { expect, test } from '@playwright/test'

test('published depth trials remain local, selectable and paired by question', async ({ page, context }, info) => {
  const root = resolve(process.cwd(), '..')
  const py = resolve(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const out = info.outputPath('depth.html')
  execFileSync(py, [
    'examples/phase11/view_probe.py', '--output', out, '--depth',
    'examples/phase11/m9-depth.json', 'examples/phase11/m9-depth-replay.json',
  ], { cwd: root, windowsHide: true })
  const external: string[] = []
  const errors: string[] = []
  page.on('request', req => { if (!req.url().startsWith('file:')) external.push(req.resourceType()) })
  page.on('pageerror', err => errors.push(err.name))
  await context.setOffline(true)
  await page.goto(pathToFileURL(out).href)
  const card = page.locator('#depth-card')
  const grid = card.locator('#depth-grid button')
  await expect(card).toBeVisible()
  await expect(grid).toHaveCount(20)
  await expect(card.locator('#depth-body tr')).toHaveCount(4)
  await card.getByRole('button', { name: '前 8 段', exact: true }).click()
  await expect(card.locator('.picked')).toContainText('160')
  await expect(card.locator('#depth-summary')).toContainText('79.5%')
  await expect(card.locator('#depth-summary')).toContainText('增加 4 题，持平 13 题，减少 3 题')
  await card.locator('[data-number="13"]').click()
  await expect(page.locator('#question')).toHaveValue('13')
  await expect(card.locator('#depth-detail')).toContainText('第 13 题')
  await card.screenshot({ path: info.outputPath('depth-desktop.png') })
  await page.locator('#groups button[data-value="synthesis"]').click()
  await expect(grid).toHaveCount(8)
  await page.locator('#units button[data-value="average"]').click()
  await expect(card.locator('thead')).toContainText('首轮每题')
  await card.getByRole('button', { name: '前 32 段', exact: true }).click()
  await expect(card.locator('#depth-body .picked')).toContainText('前 32 段')
  await page.locator('#reset').click()
  await expect(grid).toHaveCount(20)
  await expect(card.locator('.picked')).toContainText('前 16 段')
  await page.emulateMedia({ colorScheme: 'dark' })
  for (const width of [790, 390]) {
    await page.setViewportSize({ width, height: 820 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
  }
  await card.screenshot({ path: info.outputPath('depth-narrow.png') })
  expect(external).toEqual([])
  expect(errors).toEqual([])
})
