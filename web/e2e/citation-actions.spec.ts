import { expect, test, type Page } from '@playwright/test'

const run = 'citation-actions'
const reference = {
  number: 1,
  source: { source_type: 'paper', source_id: 'source', content_hash: 'a'.repeat(64), title: 'Atlas',
    library_id: 'paper', retrieved_at: '2026-01-02T00:00:00Z' },
  evidence: { evidence_id: 'excerpt', source_id: 'source', snapshot_id: 'snapshot',
    scope: 'full_text', exact_span: 'Atlas evidence', locator: { page: 1, start: 20, end: 34 } },
}

async function openReport(page: Page, digest?: string) {
  const requests: string[] = []
  const path = '**/api/runs/' + run
  const first = { claim_id: 'one', kind: 'fact', text: 'First claim', evidence_ids: ['excerpt'] }
  const report = {
    title: 'Citation checks', status: digest ? 'partial' : 'completed', question: 'Review source', mode: 'live',
    summary_claims: [first], limitations: [], references: [reference], library_titles: ['Atlas'],
    sections: [{ title: 'Results', claims: [{ ...first, claim_id: 'two',
      text: digest ? 'Table 9, Vector row' : 'Second claim' }] }],
  }
  let verified = true
  await page.addInitScript(id => {
    sessionStorage.setItem('researchos.run', id)
    // Never touch the user's clipboard. Exercise both success and refusal.
    Object.defineProperty(navigator, 'clipboard', { value: { writeText: async (text: string) => {
      if (sessionStorage.getItem('copied')) throw new DOMException('denied', 'NotAllowedError')
      sessionStorage.setItem('copied', text)
    } } })
  }, run)
  await page.route('**/*', route => {
    const request = route.request()
    const url = new URL(request.url())
    if (request.method() !== 'GET') requests.push(request.method() + ' ' + url.pathname)
    if (url.hostname !== '127.0.0.1' || request.method() !== 'GET') return route.abort()
    return route.fallback()
  })
  await page.route(path, route => route.fulfill({ json: {
    run_id: run, question: report.question, mode: 'live', status: report.status, report_ready: true,
    tasks: {}, plans: [], remaining: null,
  } }))
  await page.route(path + '/events?**', route => route.fulfill({
    contentType: 'text/event-stream', body: 'event: settled\ndata: {}\n\n',
  }))
  await page.route(path + '/report', route => route.fulfill({ json: report, headers: digest ? {
    'X-ResearchOS-Report-Access': 'interactive', 'X-ResearchOS-Citations': 'checked',
    'X-ResearchOS-Report-Digest': digest,
  } : undefined }))
  await page.route(path + '/evidence/**', route => route.fulfill({ json: {
    ...reference, verified, context_available: true,
    context: { before: 'Extra text ', after: ' after' },
  } }))
  await page.goto('/')
  await page.getByRole('button', { name: '打开报告' }).click()
  await expect(page.getByRole('region', { name: '研究报告' })).toContainText('Citation checks')
  return { requests, unverify() { verified = false } }
}

test('a table warning links to its own claim and vanishes for a stale response', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 780 })
  const digest = 'c'.repeat(64)
  const { requests } = await openReport(page, digest)
  const checks: string[] = []
  let returned = digest
  await page.route('**/api/runs/' + run + '/evidence/excerpt', route => {
    checks.push(route.request().headers()['x-researchos-report-digest'])
    return route.fulfill({ json: { ...reference, verified: true, table_warnings: {
      report_sha256: returned, items: [{ claim_id: 'two', message: '引文归属待核对。表 9 与表注不符。' }],
    } } })
  })
  await page.locator('.reference-row').click()
  const drawer = page.getByRole('dialog', { name: '引用证据' })
  const note = drawer.getByRole('note', { name: '表号核对提示' })
  await expect(note).toContainText('引文归属待核对')
  await expect(drawer.locator('blockquote')).toHaveText('Atlas evidence')
  expect(await note.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  await note.getByRole('button', { name: /查看正文/ }).click()
  const target = page.locator('li[data-position]').filter({ hasText: 'Table 9, Vector row' })
  await expect(target).toBeFocused()
  await expect(target).toBeInViewport()
  returned = 'd'.repeat(64)
  await target.getByRole('button', { name: '查看引用 1' }).click()
  await expect(drawer.locator('blockquote')).toHaveText('Atlas evidence')
  await expect(note).toHaveCount(0)
  expect(checks).toEqual([digest, digest])
  expect(requests).toEqual([])
})

test('copying uses only the verified span and shared references navigate to the specified body row', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 820 })
  const { requests, unverify } = await openReport(page)
  const copied = () => page.evaluate(() => sessionStorage.getItem('copied'))
  await page.locator('.reference-row').click()
  const drawer = page.getByRole('dialog', { name: '引用证据' })
  await drawer.getByRole('button', { name: '查看上下文' }).click()
  await expect(drawer.locator('blockquote')).toHaveText('Extra text Atlas evidence after')
  await drawer.locator('mark').evaluate(el => window.getSelection()?.selectAllChildren(el))
  expect(await copied()).toBeNull()
  const copy = drawer.getByRole('button', { name: '复制引文及出处' })
  await copy.click()
  await expect(drawer.getByRole('status')).toContainText('已复制引文及出处')
  const expected = 'Atlas · PDF 第 1 页 · 快照字符区间 [20, 34)\nAtlas evidence'
  expect(await copied()).toEqual(expected)
  expect(await page.evaluate(() => window.getSelection()?.toString())).toBe('Atlas evidence')
  await copy.click()
  await expect(drawer.getByLabel('手动复制引文及出处')).toHaveValue(expected)
  await drawer.getByRole('button', { name: '正文引用位置 · 2' }).click()
  await drawer.getByRole('button', { name: /Results · 回到正文.*Second claim/ }).click()
  await expect(drawer).not.toBeVisible()
  const target = page.locator('li[data-position]').filter({ hasText: 'Second claim' })
  await expect(target).toBeFocused()
  await expect(target).toBeInViewport()
  unverify()
  await target.getByRole('button', { name: '查看引用 1' }).click()
  await expect(drawer).toContainText('定位失败')
  await expect(copy).toHaveCount(0)
  await expect(drawer.getByLabel('手动复制引文及出处')).toHaveCount(0)
  expect(requests).toEqual([])
})

test('return to the citation after searching a distant page without changing zoom or saving progress', async ({ page }) => {
  await page.setContent('<p style="padding-top:560px">Atlas evidence</p>' +
    '<p style="break-before:page">Middle</p>'.repeat(6) + '<p style="break-before:page">Destination</p>')
  const file = await page.pdf()
  let downloads = 0
  await page.route('**/api/library/paper/pdf?**', route => {
    expect(new URL(route.request().url()).searchParams.get('sha256')).toBe(reference.source.content_hash)
    downloads++
    return route.fulfill({ contentType: 'application/pdf', body: file })
  })
  const { requests } = await openReport(page)
  await page.getByRole('button', { name: '打开引用 1 第 1 页' }).first().click()
  const preview = page.getByRole('dialog', { name: '查看 PDF 原页' })
  const line = preview.locator('[data-page="1"] .citation-line').first()
  await expect(line).toBeInViewport()
  await line.evaluate(el => window.getSelection()?.selectAllChildren(el))
  await expect(preview.getByRole('button', { name: '取消选区后返回' })).toBeDisabled()
  expect(await page.evaluate(() => window.getSelection()?.toString())).toContain('Atlas')
  await line.evaluate(() => window.getSelection()?.removeAllRanges())
  await preview.getByRole('button', { name: '放大' }).click()
  await preview.getByRole('button', { name: '搜索全文' }).click()
  await preview.getByLabel('搜索关键词').fill('Destination')
  await preview.getByRole('button', { name: '查找', exact: true }).click()
  await expect(preview.getByLabel('阅读页码')).toHaveText('第 8 / 8 页')
  await expect(line).toHaveCount(0)
  await preview.getByRole('button', { name: '回到引文' }).click()
  await expect(preview.getByLabel('阅读页码')).toHaveText('第 1 / 8 页')
  await expect(line).toBeInViewport()
  await expect(preview.getByRole('button', { name: '适合宽度' })).toHaveText('125%')
  await expect(preview.locator('.match')).toHaveCount(0)
  await expect(preview.getByLabel('连续阅读 PDF')).toBeFocused()
  expect(downloads).toBe(1)
  expect(requests).toEqual([])
})
