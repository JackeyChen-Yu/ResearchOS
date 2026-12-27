import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { expect, test } from '@playwright/test'

test('question ablation report works offline with paired comparisons on desktop and mobile', async ({ page, context }, info) => {
  const root = resolve(process.cwd(), '..')
  const python = resolve(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const out = info.outputPath('queries.html')
  execFileSync(python, [
    'examples/phase11/query_report.py', '--output', out, '--batch-trials',
    'examples/phase11/m9-batching.json', 'examples/phase11/m9-batching-replay.json',
  ], { cwd: root, windowsHide: true })
  const external: string[] = []
  const errors: string[] = []
  page.on('request', req => { if (!req.url().startsWith('file:')) external.push(req.resourceType()) })
  page.on('pageerror', err => errors.push(err.name))
  await context.setOffline(true)
  await page.setViewportSize({ width: 1280, height: 1040 })
  await page.goto(pathToFileURL(out).href)
  const grid = page.locator('#questions button')
  const select = page.getByLabel('比较方案')
  await expect(grid).toHaveCount(20)
  await expect(page.locator('#s00')).toContainText('20 / 39')
  await expect(page.locator('#s11')).toContainText('22 / 39')
  await expect(page.locator('#estimate')).toHaveText('+5.0')
  await expect(page.locator('#ci')).toContainText('包含零')
  await expect(page.locator('#flow')).toContainText('新增 3 段，失去 1 段')
  await page.locator('[data-n="10"]').click()
  await expect(page.locator('#detail')).toContainText('第 10 题')
  await expect(page.locator('#detail')).toContainText('共同命中 1 段')
  await expect(page.locator('#batch-question')).toContainText('第 10 题')
  await expect(page.locator('#batch-stats')).toContainText('87 / 100')
  await expect(page.locator('#batch-rows tr')).toHaveCount(2)
  await page.screenshot({ path: info.outputPath('queries-wide.png'), fullPage: true })
  await select.selectOption('s01_minus_s00')
  await expect(page.locator('#estimate')).toHaveText('+6.7')
  await expect(page.locator('#kind')).toHaveText('探索性比较')
  await page.getByRole('button', { name: '必答点覆盖' }).click()
  await expect(page.locator('#s01')).toContainText('35 / 51')
  await expect(page.locator('#flow')).toContainText('无法从数量推断')
  await select.selectOption('interaction')
  await expect(page.locator('#detail tbody tr')).toHaveCount(4)
  await page.getByRole('button', { name: '综合 8' }).click()
  await expect(grid).toHaveCount(8)
  await expect(page.locator('#batch-group')).toHaveText('综合 · 8 题')
  await expect(page.locator('#ci')).toContainText('仅展示描述统计')
  await page.emulateMedia({ colorScheme: 'dark' })
  await page.locator('summary').click()
  for (const width of [885, 390, 320]) {
    await page.setViewportSize({ width, height: 810 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
    if (width === 390) await page.screenshot({ path: info.outputPath('queries-narrow.png'), fullPage: true })
  }
  for (const choice of await select.locator('option').evaluateAll(opts => opts.map(o => (o as HTMLOptionElement).value))) {
    await select.selectOption(choice)
    await expect(page.locator('main')).not.toContainText(/NaN|undefined/)
  }
  expect(errors).toEqual([])
  expect(external).toEqual([])
})
