import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { expect, test } from '@playwright/test'

test('archived paper pool report separates unlabelled slots and losses without a server', async ({ page, context }, info) => {
  const root = resolve(process.cwd(), '..')
  const python = resolve(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const output = info.outputPath('pool.html')
  execFileSync(python, ['examples/phase11/pool_report.py', '--output', output], { cwd: root, windowsHide: true })
  const errors: string[] = []
  page.on('pageerror', err => errors.push(err.message))
  page.on('request', r => { if (!r.url().startsWith('file:')) errors.push('network') })
  await context.setOffline(true)
  await page.setViewportSize({ width: 1250, height: 960 })
  await page.goto(pathToFileURL(output).href)
  await expect(page.locator('details')).toHaveCount(20)
  await expect(page.locator('.strip .other')).toHaveCount(33)
  await expect(page.locator('.strip .hit')).toHaveCount(34)
  await expect(page.locator('#lossTitle')).toContainText('6 个目标段落')
  await page.locator('summary').first().click()
  await expect(page.locator('details[open] .inspect')).toContainText('加入 2、3')
  await page.screenshot({ path: info.outputPath('pool-wide.png') })
  await page.getByLabel('筛选').selectOption('down')
  await expect(page.locator('details')).toHaveCount(1)
  await page.getByRole('button', { name: 'E5 向量' }).click()
  await expect(page.locator('details')).toHaveCount(5)
  await expect(page.locator('#cards strong')).toHaveText(['7', '13', '21'])
  await page.getByLabel('筛选').selectOption('up')
  await expect(page.locator('#cases')).toContainText('没有符合条件')
  await page.getByLabel('筛选').selectOption('all')
  await page.getByRole('button', { name: 'RRF 融合' }).click()
  await expect(page.locator('#lost b')).toHaveText(['0', '1', '5'])
  await page.getByRole('button', { name: 'BM25' }).click()
  await expect(page.locator('.strip .other')).toHaveCount(43)
  await page.emulateMedia({ colorScheme: 'dark' })
  await page.locator('summary').last().click()
  for (const width of [920, 680, 520, 390, 320]) {
    await page.setViewportSize({ width, height: 860 })
    if (width < 540) {
      const tops = await page.locator('nav button').evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().top))
      expect(tops[0]).toEqual(tops[1])
      expect(tops[2]).toEqual(tops[3])
      expect(tops[1]).toBeLessThan(tops[2])
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    if (width === 390) await page.screenshot({ path: info.outputPath('pool-dark.png'), fullPage: true })
  }
  expect(errors).toEqual([])
})
