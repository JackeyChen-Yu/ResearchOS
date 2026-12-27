import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { expect, test } from '@playwright/test'

test('preview measurements open offline with the same counts on narrow and dark screens', async ({ page, context }, info) => {
  const root = resolve(process.cwd(), '..')
  const python = resolve(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const output = info.outputPath('preview.html')
  execFileSync(python, ['examples/phase11/preview_report.py', '--html', output], { cwd: root, windowsHide: true })
  const errors: string[] = []
  page.on('pageerror', err => errors.push(err.message))
  page.on('request', r => { if (!r.url().startsWith('file:')) errors.push('network') })
  await context.setOffline(true)
  await page.setViewportSize({ width: 1110, height: 940 })
  await page.goto(pathToFileURL(output).href)
  await expect(page.locator('.line b')).toHaveText(['52.908 秒', '25.801 秒', '25.020 秒', '47.804 秒'])
  await expect(page.getByRole('table').locator('strong')).toHaveText(['163', '91', '254', '0', '0', '0', '0'])
  await page.screenshot({ path: info.outputPath('cache-wide.png') })
  await page.locator('summary').last().press('Enter')
  await expect(page.getByRole('table').last()).toContainText('0.151 秒')
  await page.emulateMedia({ colorScheme: 'dark' })
  for (const width of [768, 620, 395, 320]) {
    await page.setViewportSize({ width, height: 830 })
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  }
  await page.screenshot({ path: info.outputPath('cache-small.png'), fullPage: true })
  expect(errors).toEqual([])
})
