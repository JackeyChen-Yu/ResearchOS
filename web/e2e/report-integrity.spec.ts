import { expect, test } from '@playwright/test'

test('report errors recover locally and unverified downloads never enable paid actions', async ({ page }) => {
  const run = {
    run_id: '5e59c91b-7b77-403d-af37-97a16bf85f7c', question: '历史报告兼容性测试',
    mode: 'live', status: 'partial', report_ready: true, tasks: {}, plans: [],
  }
  const report = {
    ...run, title: '论文对照', summary_claims: [], sections: [], limitations: [], references: [],
    comparison: { papers: ['A', 'B'].map(title => ({ library_id: title.repeat(32), title, cells: {} })) },
  }
  let reads = 0
  const writes: string[] = []
  await page.route('**/*', route => {
    const req = route.request(), url = new URL(req.url())
    if (req.method() !== 'GET') {
      writes.push(url.pathname)
      return route.abort()
    }
    if (url.hostname !== '127.0.0.1') return route.abort()
    const path = '/api/runs/' + run.run_id
    if (url.pathname === '/api/runs') return route.fulfill({ json: [run] })
    if (url.pathname === path) return route.fulfill({ json: run })
    if (url.pathname === path + '/events') return route.fulfill({
      contentType: 'text/event-stream', body: 'event: settled\ndata: {}\n\n',
    })
    if (url.pathname === path + '/report') {
      if (url.searchParams.get('download')) return route.fulfill({ status: 409, json: { detail: '归档用量不完整' } })
      if (++reads === 1) return route.fulfill({ status: 409, json: { detail: '原始引文不一致' } })
      return route.fulfill({ json: report, headers: {
        'X-ResearchOS-Citations': reads === 2 ? 'unverified-standalone' : 'checked',
        'X-ResearchOS-Report-Access': reads < 4 ? 'read-only' : 'interactive',
      } })
    }
    return route.continue()
  })
  await page.goto('/')
  await page.getByRole('navigation', { name: '主导航' }).getByText('研究历史').click()
  await page.locator('.history-row').filter({ hasText: run.question }).getByLabel('直接打开报告').click()
  const retry = page.getByRole('button', { name: '重新核对' })
  await expect(page.getByRole('alert')).toContainText('原始引文不一致')
  await retry.click()
  const section = page.getByRole('region', { name: '研究报告' })
  await expect(section).toContainText('原始证据账本或主张核验记录不完整')
  await expect(section).toContainText('追问和补查已停用')
  await expect(section.getByRole('table')).toBeVisible()
  await expect(section.getByRole('button', { name: /补查|追问报告/ })).toHaveCount(0)
  const initial = page.url()
  await section.getByRole('link', { name: 'Markdown' }).click()
  await expect(section.getByRole('alert')).toContainText('归档用量不完整')
  expect(page.url()).toBe(initial)
  await retry.click()
  await expect(section).toContainText('引文已与归档快照核对')
  await expect(section.getByRole('button', { name: /补查|追问报告/ })).toHaveCount(0)
  await retry.click()
  await expect(section.getByRole('button', { name: /补查/ }).first()).toBeVisible()
  await expect(section.getByRole('button', { name: /追问报告/ })).toBeVisible()
  expect(writes).toEqual([])
})

test('a verified first-PDF action stays separate from chat and sends only the last preview', async ({ page }) => {
  const run = {
    run_id: '58b73043-911f-4ad8-af8b-103d63fb9b73', question: '待补论文测试',
    mode: 'live', status: 'insufficient_evidence', report_ready: true, tasks: {}, plans: [],
  }
  const path = '/api/runs/' + run.run_id
  const paper = { identifier: 'arxiv:2401.00123', title: 'Alpha', status: 'missing' }
  const report = {
    ...run, title: '指定论文全文研究', summary_claims: [], sections: [], limitations: [],
    references: [], study_papers: [paper],
  }
  const libraryId = 'f'.repeat(32)
  let preview = 0
  let writes = 0
  await page.route('**/*', route => {
    const req = route.request(), url = new URL(req.url())
    if (url.hostname !== '127.0.0.1') return route.abort()
    if (req.method() !== 'GET') {
      writes++
      expect(url.pathname).toBe(path + '/continue-study')
      expect(req.postDataJSON()).toEqual({
        allow_external: true, choices: { [libraryId]: 'd'.repeat(64) }, reviewed_sha256: 'b'.repeat(64),
      })
      return route.fulfill({ status: 409, json: { detail: '版本已变化，请刷新后重新确认' } })
    }
    if (url.pathname === '/api/preferences') return route.fulfill({ json: {
      provider: 'deepseek', base_url: 'https://api.deepseek.com', model: 'fixture', has_key: true,
      arxiv_enabled: true, openalex_enabled: false, editable: true, revision: 'a'.repeat(32),
    } })
    if (url.pathname === '/api/runs') return route.fulfill({ json: [run] })
    if (url.pathname === path) return route.fulfill({ json: run })
    if (url.pathname === path + '/events') return route.fulfill({
      contentType: 'text/event-stream', body: 'event: settled\ndata: {}\n\n',
    })
    if (url.pathname === path + '/report') return route.fulfill({ json: report, headers: {
      'X-ResearchOS-Citations': 'checked', 'X-ResearchOS-Report-Access': 'continue-only',
    } })
    if (url.pathname === path + '/study-sources') {
      preview++
      return route.fulfill({
        headers: { 'X-ResearchOS-Study-Selection': (preview === 1 ? 'a' : 'b').repeat(64) },
        json: [{ ...paper, library_id: libraryId, version_matches: true,
          sha256: (preview === 1 ? 'c' : 'd').repeat(64) }],
      })
    }
    return route.continue()
  })
  await page.goto('/')
  await page.getByRole('navigation', { name: '主导航' }).getByText('研究历史').click()
  await page.locator('.history-row').filter({ hasText: run.question }).getByLabel('直接打开报告').click()
  const section = page.getByRole('region', { name: '研究报告' })
  await expect(section).toContainText('暂无可用原文')
  await expect(section.getByRole('button', { name: /补查|追问报告/ })).toHaveCount(0)
  const add = section.getByRole('button', { name: '补入原文并继续' })
  const dialog = page.getByRole('dialog', { name: '继续原研究' })
  const submit = dialog.getByRole('button', { name: '确认并继续' })
  await add.click()
  await expect(submit).toBeEnabled()
  await dialog.getByRole('button', { name: '关闭' }).click()
  await add.click()
  await expect(submit).toBeEnabled()
  expect(writes).toBe(0)
  await submit.click()
  await expect(dialog.getByRole('alert')).toContainText('版本已变化')
  expect(writes).toBe(1)
})
