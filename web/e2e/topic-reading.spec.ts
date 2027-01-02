import { expect, test, type Page } from '@playwright/test'

const runs = [
  { run_id: 'a25107bf-ed68-4910-938a-0bf8f2351c01', question: 'Memory agents', status: 'partial', topic_study: true },
  { run_id: 'edee3fa0-3c78-4807-bb10-9feacac0ac02', question: 'Learning agents', status: 'completed', topic_study: true },
  { run_id: '85968884-ca2a-4f68-abcb-814b0295cc03', question: 'Quick report', status: 'completed' },
].map(run => ({ ...run, mode: 'live', report_ready: true, tasks: {}, plans: [], remaining: null }))
const primary = {
  work_id: 'w1', title: 'Alpha', identifiers: ['arxiv:2401.12345v2'], identifier: 'arxiv:2401.12345v2',
  material: 'abstract', version_status: 'pinned', warning: '需核对全文。', reason: '在 2 个检索任务中发现。',
  can_prefill: true, pinned: false, conflict: false,
}
const suggestions = [
  primary,
  { ...primary, title: 'Beta', work_id: 'w2', conflict: true, version_status: 'multiple', identifier: null,
    identifiers: ['arxiv:2402.54321v1', 'arxiv:2402.54321v3'], can_prefill: false, warning: '请核对后手动选择。' },
  { ...primary, title: 'Gamma', work_id: 'w3', material: 'metadata', version_status: 'doi',
    identifiers: ['doi:10.1000/gamma'], identifier: 'doi:10.1000/gamma', warning: '暂无可引用证据。' },
  { ...primary, title: 'Delta', work_id: 'w4', identifiers: [], identifier: null,
    version_status: 'unavailable', can_prefill: false },
]

async function workbench(page: Page) {
  const writes: string[] = []
  const reads: string[] = []
  page.on('request', request => {
    if (request.method() !== 'GET') writes.push(new URL(request.url()).pathname)
  })
  await page.route('**/*', route => {
    const request = route.request()
    // Block external assets (including scripts injected by the host) independently of writes.
    if (request.method() !== 'GET' || new URL(request.url()).hostname !== '127.0.0.1') return route.abort()
    return route.continue()
  })
  await page.route('**/api/preferences', route => route.fulfill({ json: {
    provider: 'compatible', base_url: 'https://fixture.invalid', model: 'fixture', has_key: true,
    arxiv_enabled: true, openalex_enabled: true, editable: true, revision: 'a'.repeat(32),
  } }))
  await page.route('**/api/library', route => route.fulfill({ json: [
    { title: 'Alpha', arxiv_id: '2401.12345v1' }, { title: 'Beta', arxiv_id: '2402.54321v3' },
    { title: 'Gamma', doi: '10.1000/gamma' }, { title: 'Other', arxiv_id: '2011.76543v1' },
    { title: 'Wrong edition', arxiv_id: '2401.12345v2' },
  ].map((p, i) => ({ ...p, id: String(i).repeat(32), pdf_sha256: String(i).repeat(64), has_pdf: true, tags: [] })) }))
  await page.route('**/api/runs?**', route => route.fulfill({ json: runs }))
  for (const run of runs) {
    const path = '**/api/runs/' + run.run_id
    await page.route(path, route => route.fulfill({ json: run }))
    await page.route(path + '/events?**', route => route.fulfill({
      contentType: 'text/event-stream', body: 'event: settled\ndata: {}\n\n',
    }))
    await page.route(path + '/report', route => route.fulfill({ json: {
      title: '研究摘要', status: run.status, question: run.question, mode: 'live',
      references: [], sections: [], summary_claims: [], limitations: [], stop_reason: 'round_limit',
    } }))
    await page.route(path + '/reading-suggestions', route => {
      expect(route.request().method()).toBe('GET')
      reads.push(run.run_id)
      return route.fulfill({ json: { run_id: run.run_id, question: run.question, suggestions } })
    })
  }
  await page.goto('/')
  await expect(page.getByLabel('研究问题', { exact: true })).toBeVisible()
  return { writes, reads }
}

async function report(page: Page, index: number) {
  await page.getByRole('navigation', { name: '主导航' }).getByText('研究历史').click()
  await page.locator('.history-row').filter({ hasText: runs[index].question }).getByLabel('直接打开报告').click()
  await expect(page.getByRole('region', { name: '研究报告' })).toContainText(runs[index].question)
}

test('topic selection validates versions and only fills a draft with PDF permission off', async ({ page }) => {
  await page.setViewportSize({ width: 475, height: 930 })
  const { writes, reads } = await workbench(page)
  await page.getByText('指定论文全文研究', { exact: true }).click()
  await report(page, 0)
  expect(reads).toHaveLength(0)
  await page.getByRole('button', { name: '查看选读建议' }).click()
  const section = page.getByRole('region', { name: '全文选读' })
  await expect(section).toContainText('在 2 个检索任务中发现')
  await expect(section).toContainText('涉及分歧')
  await expect(section).toContainText('多个版本待核对')
  await expect(section).toContainText('仅题录')
  const confirm = section.getByRole('button', { name: '确认并填入研究草稿' })
  await expect(confirm).toBeDisabled()
  await section.getByRole('checkbox', { name: 'Alpha' }).check()
  const alpha = section.getByLabel('精读标识 · Alpha')
  await expect(alpha).toHaveValue('arxiv:2401.12345v2')
  await alpha.fill('2401.12345v1')
  await section.getByRole('checkbox', { name: 'Beta' }).check()
  await expect(section.getByLabel('精读标识 · Beta')).toHaveValue('')
  await expect(confirm).toBeDisabled()
  await section.getByRole('button', { name: '填入 arxiv:2402.54321v3' }).click()
  await section.getByRole('checkbox', { name: 'Gamma' }).check()
  await expect(section.getByRole('checkbox', { name: 'Delta' })).toBeDisabled()
  await expect(section).toContainText('已选 3 / 3 篇')
  await expect(section).toContainText('不会下载 PDF 或发起研究')
  await confirm.click()
  await expect(page.getByLabel('研究问题', { exact: true })).toHaveValue(runs[0].question)
  const picker = page.getByRole('dialog', { name: '从论文库选择' })
  for (const name of ['Alpha', 'Beta', 'Gamma']) await expect(picker.getByRole('checkbox', { name })).toBeChecked()
  await expect(picker.getByRole('checkbox', { name: 'Wrong edition' })).not.toBeChecked()
  await picker.getByRole('button', { name: '确认选择' }).click()
  await expect(page.getByRole('button', { name: '开始研究' })).toBeEnabled()
  expect(reads).toEqual([runs[0].run_id])
  expect(writes).toEqual([])
})

test('unfinished composer contents survive and ordinary reports have no reading action', async ({ page }) => {
  const { reads, writes } = await workbench(page)
  await page.getByLabel('研究问题', { exact: true }).fill('Keep my draft')
  await page.getByText('指定论文全文研究', { exact: true }).click()
  await page.getByRole('button', { name: '从论文库选择' }).click()
  await page.getByRole('checkbox', { name: 'Alpha' }).check()
  await page.getByRole('button', { name: '确认选择' }).click()
  await report(page, 1)
  await page.getByRole('button', { name: '查看选读建议' }).click()
  await page.getByRole('checkbox', { name: 'Alpha' }).check()
  await expect(page.getByText(/有未提交的草稿/)).toBeVisible()
  await expect(page.getByRole('button', { name: '确认并填入研究草稿' })).toBeDisabled()
  await report(page, 2)
  await expect(page.getByRole('region', { name: '全文选读' })).toHaveCount(0)
  await page.getByRole('button', { name: '新建研究', exact: true }).click()
  await expect(page.getByLabel('研究问题', { exact: true })).toHaveValue('Keep my draft')
  await expect(page.getByRole('button', { name: '移除 Alpha' })).toBeVisible()
  expect(reads).toEqual([runs[1].run_id])
  expect(writes).toEqual([])
})

test('discard late suggestions on navigation and reject a mismatched response before displaying titles', async ({ page }) => {
  const { writes } = await workbench(page)
  let release!: () => void
  const held = new Promise<void>(resolve => { release = resolve })
  const foreign = { run_id: runs[0].run_id, question: runs[0].question, suggestions: [{ ...primary, title: 'Other project' }] }
  await page.route('**/api/runs/' + runs[0].run_id + '/reading-suggestions', async route => {
    await held
    await route.fulfill({ json: foreign }).catch(() => {}) // A cancelled request can already be closed.
  })
  await page.route('**/api/runs/' + runs[1].run_id + '/reading-suggestions', route => route.fulfill({ json: foreign }), { times: 1 })
  await report(page, 0)
  await page.getByRole('button', { name: '查看选读建议' }).click()
  await expect(page.getByText(/正在读取本次研究/)).toBeVisible()
  await report(page, 1)
  release()
  await page.getByRole('button', { name: '查看选读建议' }).click()
  await expect(page.getByText(/未能核对本报告/)).toBeVisible()
  await expect(page.getByText('Other project')).toHaveCount(0)
  await page.getByRole('button', { name: '重试', exact: true }).click()
  await expect(page.getByRole('checkbox', { name: 'Alpha' })).not.toBeChecked()
  await expect(page.getByText('Other project')).toHaveCount(0)
  expect(writes).toEqual([])
})

test('browse past the shortlist and select an uncited result without dropping an edited version', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 900 })
  const { writes } = await workbench(page)
  const run = runs[0]
  const extra = { ...primary, work_id: 'other', title: 'Independent RAG study',
    search_intents: ['counterexample'], cited: false, identifiers: ['arxiv:2011.76543v1'], identifier: 'arxiv:2011.76543v1' }
  await page.route('**/api/runs/' + run.run_id + '/reading-suggestions', route => route.fulfill({
    json: { run_id: run.run_id, question: run.question, suggestions: suggestions.slice(0, 3), other_candidates: [extra] },
  }))
  await report(page, 0)
  await page.getByRole('button', { name: '查看选读建议' }).click()
  const region = page.getByRole('region', { name: '全文选读' })
  const other = region.getByRole('checkbox', { name: extra.title })
  await expect(other).toHaveCount(0)
  await region.getByRole('checkbox', { name: 'Alpha' }).check()
  await region.getByLabel('精读标识 · Alpha').fill('2401.12345v1')
  await region.getByRole('button', { name: '浏览全部候选' }).click()
  await expect(other).toBeVisible()
  await region.getByLabel('搜索全部候选论文').fill('rag 2011')
  await region.getByLabel('筛选候选论文').selectOption('counterexample')
  await expect(region).toContainText('检索目的仅表示发现路径')
  await expect(region.getByRole('checkbox', { name: 'Beta' })).toHaveCount(0)
  await other.check()
  await region.getByRole('button', { name: '清除筛选' }).click()
  await region.getByRole('button', { name: '只看建议和已选' }).click()
  await expect(other).toBeChecked()
  await expect(region.getByLabel('精读标识 · Alpha')).toHaveValue('2401.12345v1')
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await region.getByRole('button', { name: '确认并填入研究草稿' }).click()
  const picker = page.getByRole('dialog', { name: '从论文库选择' })
  await expect(picker.getByRole('checkbox', { name: 'Alpha' })).toBeChecked()
  await expect(picker.getByRole('checkbox', { name: 'Other' })).toBeChecked()
  await picker.getByRole('button', { name: '确认选择' }).click()
  await expect(page.getByLabel('使用动态研究策略')).toHaveCount(0)
  expect(writes).toEqual([])
})

test('unquoted evidence remains readable and a retry restores scope without sending anything', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 890 })
  const { reads, writes } = await workbench(page)
  const run = { ...runs[0], status: 'insufficient_evidence', paper_sources: ['search_arxiv'],
    publication_dates: ['2023-05-01', '2023-09-30'], paper_sort: 'recent',
    topic_options: { max_tools: 6, max_model_calls: 7, max_rounds: 2, report_language: 'en', require_approval: true },
    tasks: { t: { task_id: 't', status: 'completed', evidence_ids: ['e'] } } }
  const path = '**/api/runs/' + run.run_id
  await page.route(path, route => route.fulfill({ json: run }))
  await page.route(path + '/report', route => route.fulfill({ json: {
    title: '检索记录', status: run.status, question: run.question, mode: 'live',
    references: [], sections: [], summary_claims: [], limitations: [], stop_reason: run.status,
  } }))
  await report(page, 0)
  await expect(page.getByRole('button', { name: '查看选读建议' })).toBeVisible()
  await page.getByRole('button', { name: '沿用条件新建' }).click()
  await expect(page.getByLabel('研究问题', { exact: true })).toHaveValue(run.question)
  await expect(page.getByLabel('开放主题研究')).toBeChecked()
  const sources = page.getByRole('combobox', { name: '论文来源', exact: true })
  await expect(sources).toHaveValue('search_arxiv')
  await expect(page.getByLabel('起始日期')).toHaveValue('2023-05-01')
  await expect(page.getByLabel('结束日期')).toHaveValue('2023-09-30')
  await expect(page.getByLabel('报告语言')).toHaveValue('en')
  await expect(page.getByLabel('检索上限')).toHaveValue('6')
  await expect(page.getByLabel('总轮次')).toHaveValue('2')
  await expect(page.getByLabel('模型请求上限')).toHaveValue('7')
  await expect(page.getByLabel('补检前等待我的批准')).toBeChecked()
  await expect(page.locator('#topic-scope')).toHaveCount(0)
  await page.getByLabel('论文排序').selectOption('citations')
  await expect(page.getByRole('button', { name: '开始研究' })).toBeDisabled()
  await sources.selectOption('search_openalex')
  await expect(page.getByRole('button', { name: '开始研究' })).toBeEnabled()
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  expect(reads).toEqual([])
  expect(writes).toEqual([])
})

test('empty topic results explain what happened and never retry or fetch candidates automatically', async ({ page }) => {
  const { reads, writes } = await workbench(page)
  const history = runs.map(run => ({ ...run, status: 'insufficient_evidence', topic_study: true }))
  await page.route('**/api/library', route => route.fulfill({ json: [
    { title: 'Alpha', arxiv_id: '2401.12345v1' }, { title: 'Beta', arxiv_id: '2402.54321v3' },
    { title: 'Gamma', doi: '10.1000/gamma' }, { title: 'Other', arxiv_id: '2011.76543v1' },
    { title: 'Wrong edition', arxiv_id: '2401.12345v2' },
  ].map((p, i) => ({ ...p, id: String(i).repeat(32), pdf_sha256: String(i).repeat(64), has_pdf: true, tags: [] })) }))
  await page.route('**/api/runs?**', route => route.fulfill({ json: history }))
  const notice = page.getByRole('region', { name: '主题检索结果' })
  const expected = ['论文检索未成功', '当前检索条件下没有命中论文', '只取得题录']
  for (const [index, run] of history.entries()) {
    const path = '**/api/runs/' + run.run_id
    const leads = index === 2 ? [{ source_id: 's1', source_type: 'paper', title: 'Gamma' }] : []
    const task = index === 0 ? { status: 'failed', reason: 'http_429' }
      : { status: 'empty', source_ids: leads.map(row => row.source_id) }
    await page.route(path, route => route.fulfill({ json: {
      ...run, tasks: { one: { task_id: 'one', ...task, evidence_ids: [] } },
    } }))
    const event = {
      event_id: 1, run_id: run.run_id, node: 'writer', event_type: 'report_drafted',
      timestamp: '2026-12-19T00:00:00Z', public_summary: '仅整理检索记录', details: { model_skipped: true },
    }
    await page.route(path + '/events?**', route => route.fulfill({
      contentType: 'text/event-stream', body: 'data: ' + JSON.stringify(event) + '\n\nevent: settled\ndata: {}\n\n',
    }))
    await page.route(path + '/report', route => route.fulfill({ json: {
      title: '检索记录', status: run.status, question: run.question, mode: 'live', leads,
      references: [], sections: [], summary_claims: [], stop_reason: run.status,
      limitations: [{ claim_id: 'topic-retrieval', kind: 'limitation', text: '仅整理检索记录。', evidence_ids: [] }],
    } }))
    await report(page, index)
    await expect(notice).toContainText(expected[index])
    await expect(notice).toContainText('已跳过模型写作和核验')
    await expect(page.getByRole('button', { name: '追问报告' })).toContainText('追问不会补检')
    await expect(page.getByRole('button', { name: '查看选读建议' })).toHaveCount(leads.length)
    if (!leads.length) await expect(page.getByRole('button', { name: '找回上次引用' })).toBeVisible()
    await page.getByRole('button', { name: '研究进度', exact: true }).click()
    await expect(notice).toContainText(expected[index])
    await expect(notice).toContainText('已跳过模型写作和核验')
    if (!index) await expect(notice).toContainText('等待限流解除')
  }
  expect(reads).toEqual([])
  await page.getByRole('button', { name: '打开报告', exact: true }).click()
  await page.getByRole('button', { name: '查看选读建议' }).click()
  await expect(page.getByRole('checkbox', { name: 'Gamma' })).toBeVisible()
  expect(reads).toEqual([runs[2].run_id])
  expect(writes).toEqual([])
})
