import { expect, test } from '@playwright/test'

const run = {
  run_id: '4f21f4de-764e-454e-91b9-9dc50321dffc', question: '较长的研究问题。'.repeat(17),
  mode: 'live', status: 'partial', report_ready: true, tasks: {}, plans: [], remaining: null,
}
const digest = 'd'.repeat(64)
const paper = {
  title: 'A long paper title that wraps across lines in a narrow report',
  paper_id: 'b'.repeat(32), sha256: 'a'.repeat(64),
}
const excerpt = 'Short lines from a two column PDF.\n'.repeat(19) + 'Last line.'
const hit = { evidence_id: 'unused', page: 1, section: null, excerpt, start: 0, end: excerpt.length,
  selected: true, citation: null, rounds: [1] }

test('reading preserves source status, the exact question and optional original line breaks', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 720 })
  const writes: string[] = []
  const path = '/api/runs/' + run.run_id
  let complete = true
  await page.route('**/*', route => {
    const req = route.request(), url = new URL(req.url())
    if (req.method() !== 'GET') writes.push(req.method())
    if (req.method() !== 'GET' || url.hostname !== '127.0.0.1') return route.abort()
    if (url.pathname === '/api/runs') return route.fulfill({ json: [run] })
    if (url.pathname === path) return route.fulfill({ json: run })
    if (url.pathname === path + '/events') return route.fulfill({
      contentType: 'text/event-stream', body: 'event: settled\ndata: {}\n\n',
    })
    if (url.pathname === path + '/report') return route.fulfill({
      headers: { 'X-ResearchOS-Citations': 'checked', 'X-ResearchOS-Report-Access': 'interactive',
        'X-ResearchOS-Report-Digest': digest },
      json: { ...run, title: 'Report', references: [], limitations: [], sections: [], summary_claims: [],
        library_titles: [paper.title], study_papers: [
          { identifier: 'source', library_id: paper.paper_id, version: 'v2', title: paper.title,
            status: complete ? 'local' : 'missing' },
          { identifier: 'other', title: 'Other paper', status: 'missing', reason: '未授权下载' },
        ] },
    })
    if (url.pathname === path + '/evidence-coverage') {
      return route.fulfill({ json: { report_sha256: digest, papers: [{ ...paper, hits: [hit] }] } })
    }
    return route.continue()
  })
  await page.goto('/')
  const nav = page.getByRole('navigation', { name: '主导航' })
  await nav.getByRole('button', { name: '研究历史' }).click()
  await page.getByLabel('直接打开报告').click()
  const report = page.getByRole('region', { name: '研究报告' })
  await expect(nav.locator('[aria-current="page"]')).toHaveText('研究历史')
  await expect(page.getByText(run.question, { exact: true })).toHaveCount(1)
  await expect(report).not.toContainText('所选 PDF')
  await expect(report.getByText(paper.title, { exact: true })).toHaveCount(1)
  const scope = report.getByRole('region', { name: '指定论文与全文范围' })
  await expect(scope.getByRole('button', { name: paper.title })).toHaveCSS('text-align', 'left')
  for (const text of ['复用本机 PDF', 'v2', '缺少可用全文', '未授权下载']) await expect(scope).toContainText(text)
  const question = report.getByText(run.question, { exact: true })
  const clipped = () => question.evaluate(el => el.scrollHeight > el.clientHeight + 1)
  await expect.poll(clipped).toBe(true)
  const expand = report.getByRole('button', { name: '展开完整问题' })
  await expand.press('Enter')
  await expect.poll(clipped).toBe(false)
  await report.getByRole('button', { name: '收起问题' }).click()
  await report.getByRole('button', { name: '证据去向' }).click()
  await report.getByRole('button', { name: '未引用 1' }).click()
  const quote = report.locator('blockquote')
  await expect(quote).toHaveCSS('white-space', 'normal')
  await report.getByRole('button', { name: '展开完整片段' }).click()
  await expect(quote).toHaveJSProperty('textContent', excerpt)
  await report.getByRole('button', { name: '收起片段' }).click()
  const original = report.getByLabel('保留原文换行')
  await original.check()
  await expect(quote).toHaveCSS('white-space', 'pre-wrap')
  await expect(quote).toHaveJSProperty('textContent', excerpt)
  await expect(report.getByRole('button', { name: '展开完整片段' })).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await original.uncheck()
  await expect(report.getByRole('button', { name: '展开完整片段' })).toBeVisible()
  await page.setViewportSize({ width: 1366, height: 920 })
  await expect(expand).toHaveCount(0)
  await expect.poll(clipped).toBe(false)
  await page.getByRole('button', { name: '研究进度' }).click()
  await expect(page.getByRole('heading', { name: run.question })).toBeVisible()
  complete = false
  await page.getByRole('button', { name: '打开报告' }).click()
  await expect(report).toContainText('所选 PDF · ' + paper.title)
  await nav.getByRole('button', { name: '新建研究' }).click()
  await expect(nav.locator('[aria-current="page"]')).toHaveText('新建研究')
  expect(writes).toEqual([])
})
