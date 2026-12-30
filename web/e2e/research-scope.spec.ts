import { expect, test, type Page } from '@playwright/test'

const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })
const profile = {
  provider: 'compatible', base_url: 'https://model.example.invalid/private/path', model: 'model-fixture',
  has_key: true, openalex_enabled: true, arxiv_enabled: true, editable: true, revision: 'd'.repeat(32),
}
const run = {
  run_id: 'f524e8a1-2c06-4bdf-b1b1-1c8a545267d0', question: '范围示例', mode: 'live',
  status: 'partial', report_ready: true, tasks: {}, plans: [], remaining: null,
}
const first = { id: 'a'.repeat(32), title: 'First', has_pdf: true, pdf_sha256: '1'.repeat(64),
  page: 1, pdf_bytes: 71, notes: '', tags: [], status: 'unread' }
const target = { ...first, title: 'Target', id: 'b'.repeat(32), pdf_sha256: '2'.repeat(64) }

async function setup(page: Page) {
  await page.setViewportSize({ width: 360, height: 720 })
  const posts: Record<string, unknown>[] = []
  let papers = [first]
  await page.route('**/*', route => {
    const req = route.request(), url = new URL(req.url())
    if (url.hostname !== '127.0.0.1') return route.abort()
    if (req.method() !== 'GET') {
      expect([req.method(), url.pathname]).toEqual(['POST', '/api/runs'])
      posts.push(req.postDataJSON())
      return route.fulfill({ status: 409, json: { detail: '本机请求边界' } })
    }
    if (url.pathname === '/api/preferences') return route.fulfill({ json: profile })
    if (url.pathname === '/api/library') return route.fulfill({ json: papers })
    if (url.pathname === '/api/runs') return route.fulfill({ json: [run] })
    const path = '/api/runs/' + run.run_id
    if (url.pathname === path) return route.fulfill({ json: run })
    if (url.pathname === path + '/events') return route.fulfill({ status: 204 })
    if (url.pathname === path + '/report') return route.fulfill({
      headers: { 'X-ResearchOS-Citations': 'checked', 'X-ResearchOS-Report-Access': 'interactive' },
      json: { ...run, title: 'Report', references: [], limitations: [], sections: [], summary_claims: [],
        library_titles: [target.title], study_papers: [
          { identifier: 'source', library_id: target.id, version: 'v2', title: target.title,
            status: 'local', sha256: target.pdf_sha256 },
        ] },
    })
    return route.continue()
  })
  await page.goto('/')
  return { posts, display(list: typeof papers) { papers = list } }
}

test('report target loss or replacement never transfers to another PDF or its search scope', async ({ page }) => {
  const { posts, display } = await setup(page)
  const btn = (name: string) => button(page, name)
  const catalog = page.getByRole('complementary', { name: '论文列表' })
  await btn('研究历史').click()
  await btn('直接打开报告').click()
  await btn(target.title).click()
  const issue = page.getByRole('alert')
  const title = page.getByLabel('论文标题', { exact: true })
  await expect(issue).toContainText('不在本机')
  await expect(title).toHaveCount(0)
  await expect(btn(first.title)).toHaveAttribute('aria-pressed', 'false')
  await expect(btn('全文研究')).toBeDisabled()
  const quick = btn('本机查找')
  if (!process.env.RESEARCHOS_E2E_LAB) await expect(quick).toBeDisabled()
  const search = page.getByLabel('搜索论文', { exact: true })
  await search.fill(first.title)
  await expect(title).toHaveCount(0)
  await search.clear()
  const changed = { ...target, pdf_sha256: '3'.repeat(64) }
  display([first, changed])
  await btn('刷新论文库').click()
  await expect(issue).toContainText('更换或移除')
  await expect(title).toHaveCount(0)
  await expect(catalog.locator('.result[aria-pressed="true"]')).toHaveCount(0)
  display([first, target])
  await btn('刷新论文库').click()
  await expect(title).toHaveValue(target.title)
  await expect(issue).toHaveCount(0)
  if (!process.env.RESEARCHOS_E2E_LAB) {
    await quick.click()
    await expect(btn('取消选择 Target')).toBeVisible()
    await expect(btn('取消选择 First')).toHaveCount(0)
    display([first, changed])
    await btn('刷新论文库').click()
    await expect(issue).toContainText('更换或移除')
    await expect(btn('查找')).toBeDisabled()
    await btn('返回论文详情').click()
    await expect(quick).toBeDisabled()
    await expect(search).toBeFocused()
  }
  await btn(first.title).click()
  await expect(issue).toHaveCount(0)
  await expect(title).toHaveValue(first.title)
  await btn('返回报告').click()
  await expect(btn(target.title)).toBeVisible()
  expect(posts).toEqual([])
})

test('a concurrent PDF change at a report target protects unsaved notes through conflict resolution', async ({ page }) => {
  const { posts, display } = await setup(page)
  const btn = (name: string) => button(page, name)
  display([first, target])
  const current = { ...target, pdf_sha256: '3'.repeat(64), notes: '另一窗口的观察' }
  await page.route('**/api/library/' + target.id, route => route.request().method() === 'PATCH'
    ? route.fulfill({ status: 409, json: { detail: 'Library changed' } })
    : route.fulfill({ json: current }))
  await btn('研究历史').click()
  await btn('直接打开报告').click()
  await btn(target.title).click()
  const notes = page.getByLabel('阅读笔记')
  await notes.fill('我在原版 PDF 上的观察')
  await btn('刷新论文库').click()
  const conflict = page.getByRole('region', { name: '核对修改' })
  await expect(conflict).toContainText('我在原版 PDF 上的观察')
  await expect(conflict).toContainText(current.notes)
  await expect(notes).toHaveValue('我在原版 PDF 上的观察')
  await expect(btn('阅读 PDF')).toHaveCount(0)
  await expect(btn('全文研究')).toBeDisabled()
  await btn('采用已存版本').click()
  await expect(page.getByRole('alert')).toContainText('更换或移除')
  await expect(notes).toHaveCount(0)
  expect(posts).toEqual([])
})

test('a library jump from a reviewed continuation preserves that candidate revision', async ({ page }) => {
  const { posts, display } = await setup(page)
  const btn = (name: string) => button(page, name)
  const path = '**/api/runs/' + run.run_id
  await page.route(path + '/report', route => route.fulfill({
    headers: { 'X-ResearchOS-Citations': 'checked', 'X-ResearchOS-Report-Access': 'continue-only' },
    json: { ...run, title: 'Missing', status: 'insufficient_evidence', references: [], limitations: [],
      sections: [], summary_claims: [], study_papers: [{ identifier: 'source', status: 'missing', title: target.title }] },
  }))
  await page.route(path + '/study-sources', route => route.fulfill({ json: [{
    identifier: 'source', library_id: target.id, title: target.title, version_matches: true, sha256: target.pdf_sha256,
  }] }))
  await btn('研究历史').click()
  await btn('直接打开报告').click()
  await btn('补入原文并继续').click()
  await expect(btn('确认并继续')).toBeEnabled()
  display([first, { ...target, pdf_sha256: '3'.repeat(64) }])
  await btn('打开论文条目').click()
  await expect(page.getByRole('alert')).toContainText('更换或移除')
  await expect(page.getByLabel('论文标题', { exact: true })).toHaveCount(0)
  expect(posts).toEqual([])
})

test('finishing a budget edit with Enter never authorizes a paid request', async ({ page }) => {
  const { posts } = await setup(page)
  await page.getByLabel('研究问题', { exact: true }).fill('确认预算')
  await page.getByText('高级选项', { exact: true }).click()
  const cost = page.getByLabel('模型请求上限')
  await cost.fill('6')
  await cost.press('Enter')
  await expect(cost).toBeFocused()
  await page.getByText('高级选项', { exact: true }).click()
  expect(posts).toEqual([])
  await button(page, '开始研究').press('Enter')
  await expect(page.getByText('本机请求边界')).toBeVisible()
  expect(posts).toEqual([expect.objectContaining({ max_model_calls: 6 })])
})

test('the visible budget, receivers and active publication conditions match the outgoing request', async ({ page }) => {
  const { posts } = await setup(page)
  const btn = (name: string) => button(page, name)
  const details = page.getByText('高级选项', { exact: true })
  const summary = page.getByRole('region', { name: '本次研究范围' })
  const question = page.getByLabel('研究问题', { exact: true })
  const topic = page.getByLabel('开放主题研究')
  const sources = page.getByRole('combobox', { name: '论文来源', exact: true })
  const start = btn('开始研究')
  await question.fill('旧问题')
  await topic.check()
  await details.click()
  await sources.selectOption('search_arxiv')
  await page.getByLabel('论文排序').selectOption('recent')
  await page.getByLabel('起始日期').fill('2018-01-01')
  await page.getByLabel('结束日期').fill('2018-12-31')
  await page.getByLabel('检索上限').fill('6')
  await page.getByLabel('总轮次').fill('2')
  await page.getByLabel('模型请求上限').fill('7')
  await page.getByLabel('补检前等待我的批准').check()
  await btn('研究历史').click()
  await btn('新建研究').click()
  await expect(summary).toContainText('2018-01-01 至 2018-12-31')
  await expect(summary).toContainText('按发表时间排序')
  await expect(summary).not.toContainText('OpenAlex')
  await expect(summary).not.toContainText('private/path')
  await btn('论文检索').click()
  await question.fill('2026 年的新论文')
  await expect(summary).not.toContainText('2018')
  await expect(summary).not.toContainText('按发表时间排序')
  await expect(start).toHaveAccessibleDescription(/arXiv.*model.example.invalid.*最多检索 6 次，共 2 轮.*补检前等待批准.*最多 7 次模型请求/)
  await expect(summary).not.toContainText('OpenAlex')
  expect(posts).toEqual([])
  await start.click()
  await expect(page.getByText('本机请求边界')).toBeVisible()
  expect(posts).toEqual([expect.objectContaining({ question: '2026 年的新论文', output: 'literature',
    max_model_calls: 7, max_rounds: 2, max_tools: 6, require_approval: true, paper_sources: ['search_arxiv'],
    allow_external: true, publication_dates: null })])
  for (const key of ['paper_sort', 'topic_study', 'publication_years', 'paper_study']) expect(posts[0]).not.toHaveProperty(key)
  await btn('研究报告').click()
  await topic.check()
  await expect(summary).toContainText('2018-01-01 至 2018-12-31')
  await btn('指定论文全文研究').click()
  const download = page.getByLabel('允许获取缺失的开放 PDF')
  await page.getByLabel('指定论文', { exact: true }).fill('2210.03629')
  await expect(summary).toContainText('arXiv 可接收论文标识')
  await expect(summary).not.toContainText('2018')
  await download.check()
  await expect(summary).toContainText('下载缺失的 PDF')
  await details.click()
  await sources.selectOption('search_openalex')
  await expect(download).not.toBeChecked()
  await expect(summary).toContainText('OpenAlex 可接收论文标识')
  await expect(summary).toContainText('不下载 PDF')
  await expect(summary).toContainText('arXiv 标识仅匹配本机原文')
  await start.click()
  await expect.poll(() => posts.length).toBe(2)
  expect(posts[1]).toMatchObject({ paper_study: { identifiers: ['2210.03629'], allow_download: false,
    sources: ['search_openalex'], procedure_focus: true } })
  for (const key of ['paper_sources', 'publication_dates', 'paper_sort']) expect(posts[1]).not.toHaveProperty(key)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})
