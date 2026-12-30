import { createHash } from 'node:crypto'
import { expect, test, type Page } from '@playwright/test'

const digest = 'a'.repeat(64)
const id = 'c'.repeat(32)
const path = '/api/runs/6b051c62-7b77-403d-af37-97a16bf85f7c'
const quote = 'The report cites this'
const unused = 'An uncited result'
const runs = ['First PDF', 'Legacy PDF', 'Read only'].map((question, index) => ({
  run_id: path.slice('/api/runs/'.length, -1) + ['c', 'd', 'e'][index], question,
  mode: 'live', status: 'partial', report_ready: true, tasks: {}, plans: [], remaining: null,
}))

async function setup(page: Page) {
  await page.setContent('<p>' + quote + '</p><p style="break-before:page">' + unused + '</p>')
  const file = await page.pdf()
  const sha256 = createHash('sha256').update(file).digest('hex')
  const source = { source_id: 's', source_type: 'paper', title: 'Atlas', library_id: id,
    content_hash: sha256, retrieved_at: '2026-01-02T00:00:00Z' }
  const reference = { number: 1, source, evidence: { evidence_id: 'quoted', source_id: 's', snapshot_id: 'snap',
    scope: 'full_text', exact_span: quote, locator: { page: 1, start: 0, end: quote.length } } }
  const sample = { evidence_id: 'selected', page: 2, section: 'Results', excerpt: unused,
    start: 0, end: unused.length, selected: true, citation: null, rounds: [1, 2] }
  const second = 'Empty-' + 'long'.repeat(45)
  const data = { report_sha256: digest, papers: [
    { paper_id: id, sha256, title: 'Atlas', hits: [
      { ...sample, evidence_id: 'quoted', excerpt: quote, page: 1, section: null, end: quote.length, citation: 1 },
      ...[1, 2, 3, 4].map(n => ({ ...sample, selected: false, evidence_id: 'candidate' + n,
        excerpt: 'Candidate ' + n, start: n * 20, end: n * 20 + 11, rounds: [2] })),
      sample,
    ] },
    { paper_id: 'b'.repeat(32), sha256: 'd'.repeat(64), title: second, hits: [] },
  ] }
  const forbidden: string[] = [], requested: string[] = [], downloads: string[] = []
  await page.route('**/*', route => {
    const req = route.request(), url = new URL(req.url())
    if (req.method() !== 'GET' || url.hostname !== '127.0.0.1') {
      // Block all external resources, including scripts injected by the host.
      // Assert on application reads and all writes, not browser-added assets.
      if (req.method() !== 'GET' || ['fetch', 'xhr'].includes(req.resourceType())) {
        forbidden.push(req.method() + ' ' + url.pathname)
      }
      return route.abort()
    }
    if (url.pathname === '/api/runs') return route.fulfill({ json: runs })
    if (url.pathname === '/api/library/' + id + '/pdf') {
      downloads.push(url.search)
      return route.fulfill({ contentType: 'application/pdf', body: file })
    }
    if (url.pathname === path + '/evidence/quoted') return route.fulfill({ json: { ...reference, verified: true } })
    if (url.pathname.endsWith('/evidence-coverage')) {
      requested.push(url.pathname + url.search)
      return route.fulfill({ json: data })
    }
    const run = runs.find(item => url.pathname.startsWith('/api/runs/' + item.run_id))
    if (!run) return route.continue()
    if (url.pathname.endsWith('/events')) return route.fulfill({
      contentType: 'text/event-stream', body: 'event: settled\ndata: {}\n\n',
    })
    if (url.pathname.endsWith('/report')) {
      const headers = { 'X-ResearchOS-Citations': 'checked',
        'X-ResearchOS-Report-Access': run === runs[2] ? 'read-only' : 'interactive',
        'X-ResearchOS-Report-Digest': run === runs[1] ? digest.toUpperCase() : digest }
      return route.fulfill({ headers, json: { ...run, title: 'Review ' + run.question,
        library_titles: ['Atlas', second], references: [reference], limitations: [], sections: [],
        summary_claims: [{ claim_id: 'claim', text: 'A claim', evidence_ids: ['quoted'], kind: 'fact' }] } })
    }
    return route.fulfill({ json: run })
  })
  await page.goto('/')
  async function open(index: number) {
    await page.getByRole('navigation', { name: '主导航' }).getByText('研究历史').click()
    await page.locator('.history-row').filter({ hasText: runs[index].question }).getByLabel('直接打开报告').click()
    await expect(page.getByRole('region', { name: '研究报告' })).toContainText('Review ' + runs[index].question)
  }
  await open(0)
  const panel = page.getByRole('region', { name: '证据去向' })
  const toggle = panel.getByRole('button', { name: '证据去向' })
  return { data, open, requested, forbidden, downloads, panel, toggle }
}

test('uncited excerpts are lazy, counted once, and open the original PDF without writes', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 800 })
  const { panel, toggle, requested, forbidden, downloads, data } = await setup(page)
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  expect(requested).toEqual([])
  await toggle.click()
  await expect(panel).toContainText('未引用片段未经结论核验')
  await expect(panel).toContainText('无法确认模型实际读到')
  const paper = panel.getByRole('article', { name: 'Atlas' })
  await expect(paper).toContainText('检索返回 6')
  await expect(paper).toContainText('写作预选 2')
  await expect(panel.getByRole('article', { name: /Empty/ })).toContainText('检索返回 0')
  await expect(paper.locator('blockquote')).toHaveCount(0)
  await paper.getByRole('button', { name: '未引用 5' }).click()
  const omitted = paper.getByRole('list', { name: '未引用片段' })
  await expect(omitted.locator('blockquote').first()).toHaveText(unused)
  await expect(omitted).toContainText('第 1、2 轮 · Results')
  await expect(omitted.locator('blockquote')).toHaveCount(4)
  await paper.getByRole('button', { name: '显示更多片段' }).click()
  await expect(omitted.locator('blockquote')).toHaveCount(5)
  expect(await panel.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  expect(downloads).toEqual([])
  await omitted.getByRole('button', { name: '打开 PDF 第 2 页' }).first().click()
  const preview = page.getByRole('dialog', { name: '查看 PDF 原页' })
  await expect(preview.getByLabel('阅读页码')).toHaveText('第 2 / 2 页')
  await expect(preview.locator('[data-page="2"] .citation-line').first()).toBeInViewport()
  expect(downloads).toEqual(['?sha256=' + data.papers[0].sha256])
  await preview.getByLabel('关闭原页').click()
  await paper.getByRole('button', { name: '最终引用 1' }).click()
  await expect(omitted).toHaveCount(0)
  await paper.getByRole('button', { name: '查看引用 [1]' }).click()
  await expect(page.getByRole('dialog', { name: '引用证据' })).toContainText(quote)
  await page.getByLabel('关闭证据').click()
  await toggle.click()
  await toggle.click()
  expect(requested).toEqual([path + '/evidence-coverage?report_sha256=' + digest])
  expect(forbidden).toEqual([])
})

test('revision mismatches and unavailable archives are recoverable without exposing stale excerpts', async ({ page }) => {
  const { panel, toggle, data, requested, forbidden } = await setup(page)
  let attempts = 0
  await page.route('**/evidence-coverage?**', route => {
    if (++attempts === 1) return route.fulfill({ status: 409, json: { detail: 'Archive changed' } })
    if (attempts === 2) return route.fulfill({ json: { ...data, report_sha256: 'b'.repeat(64) } })
    return route.fallback()
  })
  await toggle.click()
  await expect(panel.getByRole('alert')).toContainText('无法确认')
  await panel.getByRole('button', { name: '重试' }).click()
  await expect(panel.getByRole('alert')).toContainText('与当前报告不一致')
  await expect(panel.getByRole('article')).toHaveCount(0)
  await panel.getByRole('button', { name: '重新读取报告' }).click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  expect(attempts).toBe(2)
  await toggle.click()
  await expect(panel.getByRole('article')).toHaveCount(2)
  expect(requested).toHaveLength(1)
  expect(forbidden).toEqual([])
})

test('leaving a report cancels outstanding reads and other reports do not inherit eligibility', async ({ page }) => {
  const { open, toggle, forbidden, requested } = await setup(page)
  await page.evaluate(() => {
    const fetch = window.fetch
    window.fetch = (input, options) => {
      if (!String(input).includes('/evidence-coverage?')) return fetch(input, options)
      return new Promise((_resolve, reject) => {
        options?.signal?.addEventListener('abort', () => {
          sessionStorage.setItem('coverage-aborted', 'yes')
          reject(new DOMException('Cancelled', 'AbortError'))
        })
      })
    }
  })
  await toggle.click()
  await expect(page.getByText('正在读取本机片段记录…')).toBeVisible()
  await open(1)
  await expect(toggle).toHaveCount(0)
  expect(await page.evaluate(() => sessionStorage.getItem('coverage-aborted'))).toBe('yes')
  await open(2)
  await expect(toggle).toHaveCount(0)
  expect(requested).toEqual([])
  expect(forbidden).toEqual([])
})
