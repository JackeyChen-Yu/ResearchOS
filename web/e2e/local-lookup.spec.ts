import { expect, test, type Page } from '@playwright/test'

const first = { id: 'a'.repeat(32), title: 'Atlas', has_pdf: true, pdf_sha256: '1'.repeat(64),
  page: 1, pdf_bytes: 71, notes: '', tags: [], status: 'unread' }
const second = { ...first, id: 'b'.repeat(32), title: 'Beacon', pdf_sha256: '2'.repeat(64) }

async function catalog(page: Page) {
  let papers = [first, second]
  const writes: string[] = []
  await page.route('**/*', route => {
    const req = route.request(), url = new URL(req.url())
    if (url.hostname !== '127.0.0.1') return route.abort()
    if (req.method() !== 'GET') {
      writes.push(req.method() + ' ' + url.pathname)
      return route.abort()
    }
    if (url.pathname === '/api/preferences') return route.fulfill({ json: {
      provider: 'compatible', model: 'none', has_key: false, editable: true, arxiv_enabled: false,
    } })
    if (url.pathname === '/api/library') return route.fulfill({ json: papers })
    return route.continue()
  })
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await page.goto('/')
  await button('论文库').click()
  await button(first.title).click()
  return { button, writes, replace() { papers = [first, { ...second, pdf_sha256: '3'.repeat(64) }] } }
}

if (!process.env.RESEARCHOS_E2E_LAB) test('direct lookup uses the current PDF and isolates the full-text draft', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 720 })
  const { button, writes, replace } = await catalog(page)
  const calls: string[] = []
  let wrongPaper = false
  await page.route('**/api/library/search', route => {
    const data = route.request().postDataJSON()
    calls.push(data.query)
    expect(data).toMatchObject({ automatic: true, paper_ids: [second.id], pdf_versions: { [second.id]: second.pdf_sha256 } })
    const paper = wrongPaper ? first : second
    return route.fulfill({ json: { pages: 1, total_pages: 1, hits: [{
      paper_id: paper.id, title: paper.title, sha256: paper.pdf_sha256, page: 1,
      start: 0, end: 8, excerpt: 'evidence', matched_terms: ['evidence'],
    }] } })
  })
  await button('全文研究').click()
  const draft = page.getByLabel('研究问题', { exact: true })
  await draft.fill('Private draft for Atlas')
  await button('返回论文详情').click()
  await button(second.title).click()
  const quick = button('本机查找')
  await quick.press('Enter')
  const form = page.getByRole('form', { name: '本机全文检索' })
  const field = form.getByLabel('全文关键词')
  await expect(field).toBeFocused()
  await expect(field).toBeInViewport()
  await expect(form.getByRole('button', { name: '取消选择 Beacon' })).toBeVisible()
  await expect(draft).toHaveCount(0)
  await expect(button('开始研究')).toHaveCount(0)
  await expect(button('连接模型')).toHaveCount(0)
  await expect(page.getByRole('combobox', { name: '检索方式' })).toHaveCount(0)
  expect(calls).toEqual([])
  await field.fill('evidence')
  await field.press('Enter')
  await expect(form.locator('.hit')).toContainText('Beacon')
  await page.getByLabel('搜索论文', { exact: true }).fill('Atlas')
  await expect(page.getByText(/含筛选隐藏的 1 篇/)).toBeVisible()
  await expect(form.locator('.hit')).toContainText('Beacon')
  await button('Atlas').click()
  await expect(form.locator('.hit')).toHaveCount(0)
  await button('取消选择 Atlas').click()
  wrongPaper = true
  await button('查找').click()
  await expect(form.getByRole('alert')).toContainText('版本无法核对')
  await expect(form.locator('.hit')).toHaveCount(0)
  replace()
  await button('刷新论文库').click()
  await expect(form.getByRole('status')).toContainText('被更换或移除')
  await expect(field).toHaveValue('evidence')
  await expect(button('查找')).toBeDisabled()
  await expect(form.getByRole('alert')).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await button('返回论文详情').click()
  await expect(quick).toBeFocused()
  await button('全文研究').click()
  await expect(draft).toHaveValue('Private draft for Atlas')
  await expect(button('取消选择 Atlas')).toBeVisible()
  await expect(button('取消选择 Beacon')).toHaveCount(0)
  expect(calls).toEqual(['evidence', 'evidence'])
  expect(writes).toEqual([])
})

if (!process.env.RESEARCHOS_E2E_LAB) test('cancellation, edits, switching papers and navigation discard delayed lookups', async ({ page }) => {
  const { button, writes } = await catalog(page)
  const queries: string[] = []
  let release!: () => void
  const delayed = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/library/search', async route => {
    const data = route.request().postDataJSON()
    queries.push(data.query)
    if (data.query !== 'current') await delayed
    await route.fulfill({ json: { pages: 1, total_pages: 1, hits: [{
      paper_id: first.id, sha256: first.pdf_sha256, title: first.title, page: 1,
      start: 0, end: data.query.length, excerpt: data.query, matched_terms: [data.query],
    }] } })
  })
  await page.evaluate(() => {
    const fetch = window.fetch
    window.fetch = (input, options) => {
      if (String(input).endsWith('/api/library/search')) options?.signal?.addEventListener('abort', () => {
        sessionStorage.setItem('aborted', String(1 + Number(sessionStorage.getItem('aborted'))))
      })
      return fetch(input, options)
    }
  })
  const form = page.getByRole('form', { name: '本机全文检索' })
  const field = form.getByLabel('全文关键词')
  const run = async (text: string) => {
    await field.fill(text)
    const sent = page.waitForRequest('**/api/library/search')
    await field.press('Enter')
    await sent
  }
  try {
    await button('本机查找').click()
    await run('cancel')
    await field.press('Escape')
    await expect(field).toHaveValue('cancel')
    await expect(field).toBeFocused()
    await expect(form.getByRole('status')).toContainText('已取消查找')
    await run('edit')
    await field.fill('updated')
    await expect(button('取消查找')).toHaveCount(0)
    await run('other')
    await button(second.title).click()
    await expect(button('取消查找')).toHaveCount(0)
    await button(second.title).click()
    await run('switch')
    await button('返回论文详情').click()
    await button('本机查找').click()
    await expect(field).toHaveValue('')
    await run('current')
    const hit = form.locator('.hit')
    await expect(hit).toContainText('current')
    release()
    await expect.poll(() => page.evaluate(() => sessionStorage.getItem('aborted'))).toBe('4')
    await expect(hit).toContainText('current')
    await field.dispatchEvent('compositionstart')
    await expect(hit).toHaveCount(0)
    expect(queries).toEqual(['cancel', 'edit', 'other', 'switch', 'current'])
    expect(writes).toEqual([])
  } finally { release() }
})

test('table searches, details and retries stay attached to one submitted query', async ({ page }) => {
  const { button, writes } = await catalog(page)
  const queries: string[] = []
  let release!: () => void
  const delayed = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/library/*/structure**', async route => {
    const url = new URL(route.request().url())
    expect(url.searchParams.get('sha256')).toBe(first.pdf_sha256)
    expect(route.request().method()).toBe('GET')
    if (url.pathname.endsWith('/table/1')) return route.fulfill({ json: {
      data: { num_rows: 1, num_cols: 1, table_cells: [] }, native_text: [],
    } })
    const query = url.searchParams.get('query')!
    queries.push(query)
    if (query === 'slow') await delayed
    if (query === 'new' && queries.filter(value => value === 'new').length === 1) {
      return route.fulfill({ status: 503, json: { detail: '稍后重试' } })
    }
    return route.fulfill({ json: { available: true, result: {
      pages: 1, pages_without_text: [], table_count: 1, tables: [{
        index: 1, pages: [1], caption: query || 'Original table', rows: 1, columns: 1,
      }],
    } } })
  })
  try {
    await page.getByText('结构化解析', { exact: true }).click()
    await button('Original table').click()
    const preview = page.getByRole('region', { name: '表格预览' })
    await expect(preview).toBeVisible()
    const field = page.getByLabel('查找表格内容')
    await field.fill('slow')
    await expect(preview).toHaveCount(0)
    await expect(button('Original table')).toHaveCount(0)
    await field.press('Enter')
    await expect.poll(() => queries).toEqual(['', 'slow'])
    await field.press('Escape')
    await expect(field).toHaveValue('slow')
    await expect(button('取消读取')).toHaveCount(0)
    await field.press('Enter')
    await expect.poll(() => queries).toEqual(['', 'slow', 'slow'])
    await field.fill('new')
    await field.press('Enter')
    await expect(page.getByRole('alert')).toContainText('稍后重试')
    await expect(button('Original table')).toHaveCount(0)
    await button('重试').click()
    await expect(button('new')).toBeVisible()
    release()
    await expect(button('slow')).toHaveCount(0)
    await expect(button('new')).toBeVisible()
    expect(queries).toEqual(['', 'slow', 'slow', 'new', 'new'])
    expect(writes).toEqual([])
  } finally { release() }
})
