import { expect, test, type Page } from '@playwright/test'

const btn = (page: Page, name: string) => page.getByRole('button', { name, exact: true })
const nav = (page: Page, name: string) => page.getByRole('navigation', { name: '主导航' }).getByRole('button', { name })
const profile = {
  model: '', has_key: false, base_url: 'https://fixture.invalid', provider: 'compatible', editable: true,
  arxiv_enabled: true, openalex_enabled: false, has_openalex_key: false,
}
const paper = { id: 'a'.repeat(32), title: 'Narrow screen local PDF', has_pdf: true, pdf_sha256: 'c'.repeat(64),
  page: 1, pdf_bytes: 71, notes: '', tags: [], status: 'unread' }

test('first launch offers free local reading without submitting settings, opening a file picker or sending research', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 720 })
  await page.setContent('<h1>Local reading example</h1>')
  const pdf = await page.pdf()
  const writes: string[] = []
  let pickers = 0
  page.on('filechooser', () => pickers++)
  await page.route('**/*', route => {
    const req = route.request(), url = new URL(req.url())
    if (url.hostname !== '127.0.0.1') return route.abort()
    if (req.method() !== 'GET') {
      writes.push(url.pathname)
      if (url.pathname !== '/api/library/import') return route.abort()
    }
    if (url.pathname === '/api/preferences') return route.fulfill({ json: profile })
    if (url.pathname === '/api/library') return route.fulfill({ json: [] })
    return route.continue()
  })
  await page.goto('/')
  const guide = btn(page, '前往导入')
  await expect(guide).toBeInViewport({ ratio: 1 })
  await expect(guide).toHaveAccessibleDescription(/无需配置模型.*本机完成/)
  const model = page.getByLabel('默认模型')
  await model.fill('unsaved')
  await guide.click()
  const confirmation = page.getByRole('dialog', { name: '放弃未保存的设置？' })
  await expect(confirmation).toBeVisible()
  await btn(page, '继续编辑').click()
  await expect(model).toHaveValue('unsaved')
  await model.clear()
  await guide.press('Enter')
  await expect(page.getByLabel('按阅读状态筛选')).toHaveCount(0)
  await expect(page.getByLabel('按标签筛选')).toHaveCount(0)
  const pick = btn(page, '导入 PDF')
  await expect(pick).toBeFocused()
  await expect(pick).toBeInViewport({ ratio: 1 })
  expect(writes).toEqual([])
  expect(pickers).toBe(0)
  const file = page.waitForEvent('filechooser')
  await pick.press('Enter')
  await (await file).setFiles({ name: 'LocalExample.pdf', mimeType: 'application/pdf', buffer: pdf })
  await expect(page.getByLabel('按阅读状态筛选')).toBeVisible()
  await expect(page.getByLabel('按标签筛选')).toBeVisible()
  const read = btn(page, '阅读 PDF')
  await expect(read).toBeFocused()
  await expect(read).toBeInViewport({ ratio: 1 })
  if (!process.env.RESEARCHOS_E2E_LAB) await expect(btn(page, '本机查找')).toBeInViewport({ ratio: 1 })
  await read.click()
  await expect(page.locator('[data-page="1"] .textLayer')).toContainText('Local reading example')
  const back = btn(page, '返回列表')
  await expect(back).toBeInViewport({ ratio: 1 })
  await back.click()
  await expect(read).toBeFocused()
  await expect(read).toBeInViewport({ ratio: 1 })
  await btn(page, 'LocalExample').click()
  await expect(read).toBeFocused()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  expect(writes).toEqual(['/api/library/import'])
  expect(pickers).toBe(1)
})

test('the read-only browser composer keeps its question, and a slow import does not steal catalog focus', async ({ page }) => {
  const question = page.getByLabel('研究问题', { exact: true })
  const writes: string[] = []
  let resume!: () => void
  const wait = new Promise<void>(resolve => { resume = resolve })
  await page.route('**/*', async route => {
    const req = route.request(), url = new URL(req.url())
    if (url.hostname !== '127.0.0.1') return route.abort()
    if (req.method() !== 'GET') {
      writes.push(url.pathname)
      if (url.pathname !== '/api/library/import') return route.abort()
      await wait
      return route.fulfill({ json: paper })
    }
    if (url.pathname === '/api/preferences') return route.fulfill({ json: { ...profile, editable: false } })
    if (url.pathname === '/api/library') return route.fulfill({ json: [] })
    return route.continue()
  })
  await page.goto('/')
  await question.fill('本窗口的草稿')
  await btn(page, '前往导入').click()
  await expect(btn(page, '导入 PDF')).toBeFocused()
  await page.getByLabel('导入 PDF', { exact: true }).setInputFiles({
    name: 'Local.pdf', mimeType: 'application/pdf', buffer: Buffer.from('local upload fixture'),
  })
  const catalog = page.getByLabel('搜索论文', { exact: true })
  await catalog.focus()
  resume()
  await expect(btn(page, '阅读 PDF')).toBeVisible()
  await expect(catalog).toBeFocused()
  await nav(page, '新建研究').click()
  await expect(question).toHaveValue('本窗口的草稿')
  expect(writes).toEqual(['/api/library/import'])
})

test('a settled history question goes to its report with progress and deletion separate', async ({ page }) => {
  const finished = { run_id: 'finished', question: '完整问题。'.repeat(25), status: 'completed',
    mode: 'live', report_ready: true, plans: [], tasks: {}, remaining: null }
  const pending = { ...finished, run_id: 'pending', question: '等待批准的任务', status: 'awaiting_approval' }
  const reads: string[] = [], writes: string[] = []
  await page.setViewportSize({ width: 360, height: 720 })
  await page.route('**/*', route => {
    const req = route.request(), url = new URL(req.url())
    if (url.hostname !== '127.0.0.1') return route.abort()
    if (req.method() !== 'GET') { writes.push(url.pathname); return route.abort() }
    if (url.pathname === '/api/preferences') return route.fulfill({ json: profile })
    if (url.pathname === '/api/runs') return route.fulfill({ json: [finished, pending] })
    if (url.pathname.endsWith('/events')) return route.fulfill({ status: 204 })
    if (url.pathname === '/api/runs/finished') return route.fulfill({ json: finished })
    if (url.pathname === '/api/runs/pending') return route.fulfill({ json: pending })
    if (url.pathname.endsWith('/report')) {
      reads.push(url.pathname)
      return route.fulfill({ json: { ...finished, title: '已完成的报告', summary_claims: [],
        sections: [], limitations: [], references: [] } })
    }
    return route.continue()
  })
  await page.goto('/')
  const history = nav(page, '研究历史')
  const row = page.locator('.history-row').filter({ hasText: finished.question })
  const remove = row.getByRole('button', { name: '删除记录' })
  await history.click()
  await expect(remove).toHaveAccessibleDescription(finished.question)
  await expect(row.getByLabel('直接打开报告')).toHaveAccessibleDescription(/完整问题.*已完成/)
  const progress = row.getByRole('button', { name: '查看进度' })
  const a = (await progress.boundingBox())!, b = (await remove.boundingBox())!
  expect(b.x - a.x - a.width).toBeGreaterThan(24)
  await row.getByText(finished.question, { exact: true }).click()
  await expect(page.getByRole('region', { name: '研究报告' })).toContainText('已完成的报告')
  await history.click()
  await progress.click()
  await expect(btn(page, '研究进度')).toHaveAttribute('aria-pressed', 'true')
  await history.click()
  await page.getByText(pending.question, { exact: true }).click()
  await expect(btn(page, '批准补检')).toBeVisible()
  await history.click()
  await remove.click()
  await expect(page.getByRole('dialog')).toContainText(finished.question)
  await btn(page, '取消').click()
  expect(reads).toEqual(['/api/runs/finished/report'])
  expect(writes).toEqual([])
})
