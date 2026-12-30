import { expect, test } from '@playwright/test'

test('specified-paper demo and version confirmation stay in the same study', async ({ page }) => {
  const id = 'ca45b7f2-daae-4ac3-8bfa-1516dc6ac15f'
  const libraryId = 'b'.repeat(32)
  const sha = 'a'.repeat(64)
  let continued = false
  let question = ''
  await page.route('**/api/preferences', route => route.fulfill({ json: {
    provider: 'deepseek', base_url: 'https://api.deepseek.com', model: 'fixture', has_key: true,
    arxiv_enabled: true, openalex_enabled: false, editable: true, revision: 'a'.repeat(32),
  } }))
  await page.route('**/api/runs', route => {
    if (route.request().method() !== 'POST') return route.continue()
    const body = route.request().postDataJSON()
    expect(body.paper_study).toEqual({
      identifiers: ['2210.03629', '2303.11366'], allow_download: true, sources: ['search_arxiv'],
      procedure_focus: true,
    })
    expect(body.allow_external).toBe(true)
    question = body.question
    return route.fulfill({ status: 202, json: { run_id: id } })
  })
  const root = '**/api/runs/' + id
  await page.route(root, route => route.fulfill({ json: {
    run_id: id, question, mode: 'live', status: continued ? 'completed' : 'partial',
    plans: [], tasks: {}, report_ready: true, cancel_requested: false, remaining: null,
  } }))
  await page.route(root + '/events?**', route => route.fulfill({
    contentType: 'text/event-stream', body: 'event: settled\ndata: {}\n\n',
  }))
  await page.route(root + '/report', route => route.fulfill({ json: {
    title: '反馈比较', mode: 'live', status: 'partial', stop_reason: 'insufficient_evidence',
    question, references: [], sections: [], summary_claims: [], limitations: [],
    study_papers: [{ identifier: 'arxiv:2303.11366v4', title: 'Reflexion', status: 'missing',
      reason: '库中有另一个版本', library_id: libraryId }],
  } }))
  await page.route(root + '/study-sources', route => route.fulfill({ json: [{
    identifier: 'arxiv:2303.11366v4', title: 'Reflexion', library_id: libraryId,
    version: 'v3', version_matches: false, sha256: sha,
  }] }))
  await page.route(root + '/continue-study', route => {
    expect(route.request().postDataJSON()).toEqual({
      allow_external: true, choices: { [libraryId]: sha },
    })
    expect(route.request().headers()['x-researchos-submission']).toMatch(/^[a-f0-9]{32}$/)
    continued = true
    return route.fulfill({ status: 202, json: { run_id: id } })
  })

  await page.setViewportSize({ width: 475, height: 930 })
  await page.goto('/')
  await page.getByRole('button', { name: '指定论文全文研究' }).click()
  await page.getByRole('button', { name: '填入 ReAct 与 Reflexion 示例' }).click()
  await expect(page.getByLabel('研究问题')).toHaveValue(/ReAct 和 Reflexion/)
  await page.getByLabel('允许获取缺失的开放 PDF').check()
  await page.getByRole('button', { name: '开始研究' }).click()
  await page.getByRole('button', { name: '打开报告' }).click()
  await page.getByRole('button', { name: '补入原文并继续' }).click()
  const dialog = page.getByRole('dialog', { name: '继续原研究' })
  const confirm = dialog.getByRole('button', { name: '确认并继续' })
  await expect(confirm).toBeDisabled()
  await dialog.getByLabel('使用库中版本 v3').check()
  await expect(confirm).toBeEnabled()
  await confirm.click()
  await expect(dialog).toBeHidden()
  await expect(page.getByRole('heading', { name: question })).toBeVisible()
  expect(continued).toBe(true)
})
