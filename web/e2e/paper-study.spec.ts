import { expect, test } from '@playwright/test'

test('library-based research pins PDF revisions and keeps legacy report continuation available', async ({ page }) => {
  const id = 'ca45b7f2-daae-4ac3-8bfa-1516dc6ac15f'
  const libraryId = 'b'.repeat(32)
  const sha = 'a'.repeat(64)
  let continued = false
  let question = ''
  await page.route('**/api/preferences', route => route.fulfill({ json: {
    provider: 'deepseek', base_url: 'https://api.deepseek.com', model: 'fixture', has_key: true,
    arxiv_enabled: true, openalex_enabled: false, editable: true, revision: 'a'.repeat(32),
  } }))
  await page.route('**/api/library', route => route.fulfill({ json: [
    { id: libraryId, title: 'Reflexion', has_pdf: true, pdf_sha256: sha, authors: ['Test'], tags: [] },
  ] }))
  await page.route('**/api/runs', route => {
    if (route.request().method() !== 'POST') return route.continue()
    const body = route.request().postDataJSON()
    expect(body).toMatchObject({ library_ids: [libraryId], pdf_versions: { [libraryId]: sha },
      library_titles: { [libraryId]: 'Reflexion' } })
    expect(body).not.toHaveProperty('paper_study')
    expect(body).not.toHaveProperty('paper_sources')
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
  await page.getByLabel('研究问题').fill('比较两种反馈机制')
  await page.getByRole('button', { name: '从论文库选择' }).click()
  await page.getByRole('checkbox', { name: 'Reflexion' }).check()
  await page.getByRole('button', { name: '确认选择' }).click()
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

test('search and cancel preserve ordered local files and guard replaced originals', async ({ page }, info) => {
  const items = [
    'Attention Is All You Need', 'BERT: Pre-training of Deep Bidirectional Transformers',
    'ReAct: Synergizing Reasoning and Acting in Language Models', 'Reflexion', 'Metadata',
  ].map((title, i) => ({
    title, id: String(i).repeat(32), has_pdf: i !== 4, pdf_sha256: String(i).repeat(64),
    authors: ['Vaswani', 'Devlin', 'Yao', 'Shinn', 'Lee'].slice(i, i + 1), tags: ['NLP'],
    published_at: String(2017 + i) + '-01-01', notes: 'private',
  }))
  await page.route('**/api/preferences', route => route.fulfill({ json: {
    model: 'deepseek-chat', has_key: true, arxiv_enabled: false, openalex_enabled: false, editable: true,
  } }))
  await page.route('**/api/library', route => route.fulfill({ json: items }))
  const posts: Record<string, unknown>[] = []
  await page.route('**/api/runs', route => {
    if (route.request().method() !== 'POST') return route.continue()
    posts.push(route.request().postDataJSON())
    return route.fulfill({ status: 409, json: { detail: '论文已更换' } })
  })
  await page.goto('/')
  const btn = (name: string) => page.getByRole('button', { name, exact: true })
  const check = (i: number) => page.getByRole('checkbox', { name: items[i].title, exact: true })
  await btn('指定论文全文研究').click()
  await page.getByLabel('研究问题').fill('这两篇论文使用了哪些不同的训练方法？')
  await btn('从论文库选择').click()
  await expect(check(4)).toBeDisabled()
  const search = page.getByLabel('搜索库中论文')
  await search.fill('Devlin')
  await search.press('Enter')
  await expect(check(0)).toHaveCount(0)
  await check(1).check()
  await search.clear()
  await check(0).check()
  await page.screenshot({ path: info.outputPath('select.png') })
  await check(2).check()
  await expect(check(3)).toBeDisabled()
  await check(2).uncheck()
  await btn('确认选择').click()
  await page.screenshot({ path: info.outputPath('study.png') })
  await btn('从论文库选择').click()
  await check(1).uncheck()
  await page.keyboard.press('Escape')
  await expect(btn('移除 ' + items[1].title)).toBeVisible()
  expect(posts).toEqual([])
  await btn('开始研究').click()
  await expect(page.getByText('论文已更换')).toBeVisible()
  expect(posts[0].library_ids).toEqual([items[1].id, items[0].id])
  expect(JSON.stringify(posts)).not.toContain('private')
  items[1].pdf_sha256 = 'f'.repeat(64)
  await page.setViewportSize({ width: 360, height: 720 })
  await btn('从论文库选择').click()
  await expect(page.getByRole('dialog')).toContainText('原论文已更改或移除')
  await expect(check(1)).not.toBeChecked()
  await expect(check(0)).toBeChecked()
  await expect(btn('确认选择')).toBeInViewport()
  await btn('确认选择').click()
  await expect(btn('移除 ' + items[1].title)).toHaveCount(0)
  expect(posts).toHaveLength(1)
})
