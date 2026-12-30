import { test, expect, type Page } from '@playwright/test'

const first = { id: 'a'.repeat(32), title: 'pa\u202eper', has_pdf: true, pdf_sha256: '1'.repeat(64),
  page: 1, notes: 'private note', tags: [], status: 'unread', pdf_bytes: 1048576 }
const second = { ...first, id: 'b'.repeat(32), title: 'paper', pdf_sha256: '2'.repeat(64), pdf_bytes: 2097152 }
const names = ['paper · 原件 11111111', 'paper · 原件 22222222']
const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })

async function isolate(page: Page) {
  const blocked: string[] = []
  await page.route('**/*', route => {
    const request = route.request(), url = new URL(request.url())
    if (url.hostname !== '127.0.0.1' || request.method() !== 'GET') {
      // Abort host-injected resources as well, but audit only writes and API calls.
      if (request.method() !== 'GET' || ['fetch', 'xhr'].includes(request.resourceType())) {
        blocked.push(request.method() + ' ' + url.pathname)
      }
      return route.abort()
    }
    if (url.pathname === '/api/preferences') return route.fulfill({ json: {
      model: 'fixture', has_key: true, provider: 'compatible', base_url: 'https://fixture.invalid', editable: true,
    } })
    return route.continue()
  })
  return blocked
}

test('namesakes remain distinct through a filter, import, lookup and explicit approval', async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 720 })
  const blocked = await isolate(page)
  const submitted: unknown[] = []
  const entries = [first, second]
  await page.route('**/api/library', route => route.fulfill({ json: entries }))
  await page.route('**/api/library/import?**', route => route.fulfill({ json: first }))
  await page.route('**/api/library/search', route => route.fulfill({ json: { pages: 2, total_pages: 2,
    hits: entries.map(p => ({ title: p.title, paper_id: p.id, sha256: p.pdf_sha256, page: 1,
      start: 0, end: 4, excerpt: 'text', matched_terms: ['text'] })) } }))
  await page.route('**/api/runs', route => {
    if (route.request().method() === 'GET') return route.fallback()
    submitted.push(route.request().postDataJSON())
    return route.fulfill({ status: 409, json: { detail: 'Stopped before queue' } })
  })
  await page.goto('/')
  await button(page, '论文库').click()
  await button(page, names[1]).click()
  await expect(page.locator('.identity')).toContainText('原件 22222222')
  const filter = page.getByLabel('搜索论文', { exact: true })
  await filter.fill('22222222')
  await expect(page.locator('.result')).toHaveCount(1)
  await expect(button(page, names[1])).toBeVisible()
  await page.getByLabel('导入 PDF', { exact: true }).setInputFiles({
    name: 'alternate name.pdf', mimeType: 'application/pdf', buffer: Buffer.from('upload fixture'),
  })
  const reused = page.getByText('已打开库中相同的 PDF，未重复导入。')
  await expect(reused).toBeInViewport()
  await expect(page.locator('.result')).toHaveCount(2)
  await expect(page.getByLabel('论文标题', { exact: true })).toHaveValue(first.title)
  await expect(button(page, names[0])).toHaveAttribute('aria-pressed', 'true')
  await button(page, '全文研究').click()
  await expect(button(page, '取消选择 ' + names[0])).toBeVisible()
  await button(page, names[1]).click()
  await expect(button(page, '取消选择 ' + names[1])).toBeVisible()
  await page.getByLabel('全文关键词').fill('text')
  await button(page, '查找').click()
  await expect(page.locator('.hit strong')).toHaveText(names.map(name => name + ' · 第 1 页'))
  await button(page, '只看第 2 篇 ' + names[1] + '，1 个片段').click()
  await expect(page.locator('.hit')).toHaveCount(1)
  await expect(page.locator('.hit')).toContainText(names[1])
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.locator('#pdf-question').fill('Compare')
  await button(page, '开始研究').click()
  const modal = page.getByRole('dialog', { name: '确认全文研究' })
  await expect(modal.getByRole('listitem')).toHaveText(['原件 11111111 · 1.00 MiB · paper', '原件 22222222 · 2.00 MiB · paper'])
  await modal.getByRole('button', { name: '取消' }).click()
  expect(submitted).toHaveLength(0)
  await button(page, '开始研究').click()
  await button(page, '确认开始研究').click()
  await expect(page.getByRole('alert')).toContainText('Stopped before queue')
  expect(submitted).toHaveLength(1)
  expect(submitted[0]).toMatchObject({ question: 'Compare', allow_external: true,
    library_titles: { [first.id]: first.title, [second.id]: second.title },
    pdf_versions: { [first.id]: first.pdf_sha256, [second.id]: second.pdf_sha256 } })
  expect(JSON.stringify(submitted)).not.toMatch(/原件|private note|alternate name/)
  await button(page, '返回论文详情').click()
  await expect(reused).toHaveCount(0)
  expect(blocked).toEqual([])
})

test('narrow research entry reveals the draft without changing scope or stealing text input', async ({ page }) => {
  const blocked = await isolate(page)
  await page.setViewportSize({ width: 360, height: 720 })
  const long = { ...first, title: 'A long title '.repeat(14) + '2311.09476v2' }
  await page.route('**/api/library', route => route.fulfill({ json: [long, second] }))
  await page.goto('/')
  await button(page, '论文库').click()
  const enter = button(page, '全文研究')
  const field = page.locator('#pdf-question')
  await expect(enter).toBeEnabled()
  await enter.press('Enter')
  await expect(field).toBeInViewport({ ratio: 1 })
  await expect(page.locator('label[for=pdf-question]')).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(field).toBeFocused()
  await field.fill('My draft for the first PDF')
  await button(page, '返回论文详情').click()
  await button(page, second.title).click()
  await enter.click()
  await expect(field).toHaveValue('My draft for the first PDF')
  await expect(field).toBeInViewport({ ratio: 1 })
  await expect(button(page, '取消选择 ' + long.title)).toBeVisible()
  await expect(button(page, '取消选择 ' + second.title)).toHaveCount(0)
  await button(page, '返回论文详情').click()
  long.pdf_sha256 = '3'.repeat(64)
  const refreshed = page.waitForResponse('**/api/library')
  await button(page, '刷新论文库').click()
  await refreshed
  await expect(enter).toBeEnabled()
  await enter.press('Enter')
  const warning = page.getByText(/草稿中的 PDF 已更换/)
  await expect(warning).toBeFocused()
  await expect(warning).toBeInViewport()
  await expect(field).toHaveValue('My draft for the first PDF')
  await expect(button(page, '开始研究')).toBeDisabled()
  await expect(page.locator('.selection button')).toHaveCount(0)
  expect(blocked).toEqual([])
})

test('archived PDF labels survive comparison, references and follow-ups without changing evidence matching', async ({ page }) => {
  const blocked = await isolate(page)
  const run = 'namesake-report'
  const path = '**/api/runs/' + run
  const references = [first, second].map((p, i) => ({
    number: i + 1,
    source: { library_id: p.id, title: p.title, content_hash: p.pdf_sha256, source_type: 'paper',
      source_id: 'source' + i, retrieved_at: '2026-09-07T12:05:00Z' },
    evidence: { source_id: 'source' + i, snapshot_id: 'snap' + i, evidence_id: 'ev' + i,
      scope: 'full_text', exact_span: 'text', locator: { page: 1, start: 0, end: 4 } },
  }))
  const papers = [first, second].map(p => ({ library_id: p.id, title: p.title, sha256: p.pdf_sha256, cells: {} }))
  await page.addInitScript(id => sessionStorage.setItem('researchos.run', id), run)
  await page.route(path, route => route.fulfill({ json: { run_id: run, question: 'Compare', mode: 'live',
    status: 'completed', report_ready: true, plans: [], tasks: {}, remaining: null } }))
  await page.route(path + '/events?**', route => route.fulfill({
    contentType: 'text/event-stream', body: 'event: settled\ndata: {}\n\n',
  }))
  await page.route(path + '/report', route => route.fulfill({ json: {
    title: 'Rev\u2066iew', question: 'Compare', mode: 'live', status: 'completed', references,
    library_titles: [first.title, second.title], comparison: { papers, conditions: null },
    summary_claims: [], sections: [], limitations: [],
  } }))
  await page.route(path + '/conversation', route => route.fulfill({ json: { revision: 'first', turns: [
    { question: 'What?', answer: 'Prior response', citations: [1, 2], context_turns: 0, model: 'fixture' },
  ] } }))
  let original = true
  await page.route(path + '/evidence/ev0', route => route.fulfill({ json: {
    ...references[0], verified: true, source: { ...references[0].source, title: original ? first.title : second.title },
  } }))
  await page.goto('/')
  await button(page, '打开报告').click()
  await expect(page.getByRole('heading', { name: 'Review' })).toBeVisible()
  await expect(page.getByRole('columnheader')).toHaveText(['对比项', ...names])
  await expect(page.locator('.reference-row')).toHaveText(names.map((name, i) => (i + 1) + name + ' · 第 1 页'))
  await button(page, '补查 ' + names[1] + ' 的实验预算').click()
  await expect(page.getByRole('dialog', { name: '定向补查' })).toContainText(names[1])
  await button(page, '取消').click()
  await button(page, '追问报告').click()
  const cite = button(page, '查看追问引用 1')
  await expect(cite).toHaveAttribute('title', names[0])
  await cite.click()
  const drawer = page.getByRole('dialog', { name: '引用证据' })
  await expect(drawer.locator('h3')).toHaveText(names[0])
  await button(page, '关闭证据').click()
  original = false
  await cite.click()
  await expect(drawer.getByRole('alert')).toContainText('与报告引用不一致')
  expect(blocked).toEqual([])
})
