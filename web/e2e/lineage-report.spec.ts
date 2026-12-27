import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'
import { expect, test } from '@playwright/test'

test('lineage aligns evidence identities, shows lost and recovered coverage, and remains offline', async ({ page, context }, info) => {
  const root = resolve(process.cwd(), '..')
  const python = resolve(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python')
  const out = info.outputPath('lineage.html')
  execFileSync(python, ['examples/phase11/lineage_report.py', '--output', out], { cwd: root, windowsHide: true })
  const errors: string[] = []
  const requests: string[] = []
  page.on('pageerror', err => errors.push(err.name))
  page.on('request', req => { if (!req.url().startsWith('file:')) requests.push(req.resourceType()) })
  await context.setOffline(true)
  await page.setViewportSize({ width: 1250, height: 960 })
  await page.goto(pathToFileURL(out).href)
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await expect(page.locator('#stages b')).toHaveText(['20', '15', '20'])
  await expect(page.locator('#summary')).toContainText('共有 16 个目标段落')
  await expect(page.locator('#pool')).toContainText('187 个只来自 BM25')
  await expect(page.locator('#arms tr')).toHaveCount(4)
  await expect(page.locator('#arms tr').nth(1)).toContainText('21 / 39')
  await expect(page.locator('#arms tr').last()).toContainText('19 / 39')
  await expect(page.locator('#scores')).toContainText('440 对')
  await expect(page.locator('#paths button')).toHaveCount(8)
  await expect(page.locator('#paths button').first()).toHaveCSS('display', 'grid')
  await button('第 15 题').click()
  await expect(page.locator('#ranks tr')).toHaveCount(4)
  await expect(page.locator('#ranks .selected')).toHaveCount(2)
  await expect(page.locator('#detail-note')).toContainText('3 → 0 → 2')
  await page.screenshot({ path: info.outputPath('lineage-wide.png'), fullPage: true })
  await button('必答点').click()
  await expect(page.locator('#stages b')).toHaveText(['34', '27', '29'])
  await page.locator('[data-key="110"]').click()
  await expect(page.locator('#case-count')).toContainText('6 个必答点')
  await button('第 13 题').click()
  await expect(page.locator('#detail-note')).toContainText('4 → 4 → 0')
  await expect(page.locator('#events')).toContainText('重排段落命中 0 → 0')
  await page.emulateMedia({ colorScheme: 'dark' })
  await page.locator('summary').click()
  for (const width of [985, 875, 390, 320]) {
    await page.setViewportSize({ width, height: 810 })
    expect(await page.locator('#paths button').first().evaluate(b => {
      const cells = Array.from(b.querySelectorAll('.cell'), el => el.getBoundingClientRect())
      return cells.every((v, i) => v.top === cells[0].top && (!i || cells[i-1].right < v.left))
    })).toBe(true)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 1)).toBe(true)
    if (width === 390) await page.screenshot({ path: info.outputPath('lineage-narrow.png'), fullPage: true })
  }
  await page.locator('[data-key="010"]').click()
  await expect(page.locator('#detail')).toBeHidden()
  for (const label of ['单段 12', '综合 8', '全部 20']) {
    await button(label).click()
    await page.locator('[data-key="000"]').click()
    await expect(page.locator('#pairs tbody tr')).toHaveCount(3)
    await expect(page.locator('#dense-info')).toContainText(label.split(' ')[1] + ' 道题')
    await expect(page.locator('main')).not.toContainText(/NaN|undefined/)
  }
  expect(errors).toEqual([])
  expect(requests).toEqual([])
})
