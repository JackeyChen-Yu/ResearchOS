import { expect, test } from '@playwright/test'

test('open-topic reports explicitly opt in, show budgets and retain discovery paths', async ({ page }) => {
  const id = 'e9e19bf5-acbc-4c41-bc3b-5cf8c16bf456'
  const question = 'What are the limitations of long-term agent memory?'
  const submissions: Record<string, unknown>[] = []
  await page.route('**/api/preferences', route => route.fulfill({ json: {
    provider: 'compatible', base_url: 'https://fixture.invalid', model: 'fixture', has_key: true,
    arxiv_enabled: true, openalex_enabled: true, has_openalex_key: false, editable: true, revision: 'a'.repeat(32),
  } }))
  await page.route('**/api/runs', route => {
    if (route.request().method() !== 'POST') return route.continue()
    submissions.push(route.request().postDataJSON())
    return route.fulfill({ status: 202, json: { run_id: id } })
  })
  const root = '**/api/runs/' + id
  await page.route(root, route => route.fulfill({ json: {
    run_id: id, question, mode: 'live', status: 'awaiting_approval', topic_study: true,
    paper_sources: ['search_openalex'], paper_sort: 'citations', report_ready: false, cancel_requested: false,
    tasks: { original: { task_id: 'original', status: 'empty', source_ids: ['catalog'], evidence_ids: [] } },
    gap: { description: 'Contrary findings', gap_id: 'g1', suggested_query: { terms: ['retrieval', 'bias'] } },
    approval: { description: 'Look for evidence' }, remaining: null,
    plans: ['explore', 'original', 'counterexample'].map((intent, i) => ({
      version: i + 1,
      tasks: [{ id: intent, objective: intent, search_intent: intent, depends_on: [],
        acceptance: 'abstract', query: { terms: [intent, 'fixture'] } }],
    })),
  } }))
  await page.route(root + '/events?**', route => route.fulfill({
    contentType: 'text/event-stream', body: 'event: settled\ndata: {}\n\n',
  }))
  await page.setViewportSize({ width: 475, height: 930 })
  await page.goto('/')
  const toggle = page.getByRole('checkbox', { name: '开放主题研究（实验）' })
  await expect(toggle).not.toBeChecked()
  await toggle.check()
  await page.getByRole('button', { name: '论文检索', exact: true }).click()
  await expect(toggle).toHaveCount(0)
  await page.getByRole('button', { name: '指定论文全文研究', exact: true }).click()
  await expect(toggle).toHaveCount(0)
  await page.getByRole('button', { name: '研究报告', exact: true }).click()
  await expect(toggle).not.toBeChecked()
  await toggle.check()
  await page.getByText('高级选项', { exact: true }).click()
  await page.getByLabel('检索上限').fill('5')
  await page.getByLabel('总轮次').fill('4')
  await page.getByLabel('模型请求上限').fill('7')
  await page.getByLabel('补检前等待我的批准').check()
  await page.getByLabel('研究问题', { exact: true }).fill(question)
  await expect(page.locator('#topic-scope')).toContainText('不下载 PDF')
  await expect(page.locator('#topic-scope')).toContainText('arXiv、OpenAlex 可接收检索词')
  await page.getByLabel('论文排序').selectOption('citations')
  await expect(page.locator('#topic-scope')).toContainText('按引用次数排序时仅查 OpenAlex')
  await expect(page.locator('#topic-scope')).not.toContainText('arXiv')
  await expect(page.locator('#topic-scope')).toContainText('最多检索 5 次，共 4 轮')
  await expect(page.getByText('最多 7 次模型请求，可能产生费用。')).toBeVisible()
  await page.getByRole('button', { name: '开始研究' }).click()
  await expect(page.getByText('开放主题研究 · 索引与摘要 · OpenAlex · OpenAlex 引用次数排序')).toBeVisible()
  expect(submissions).toHaveLength(1)
  expect(submissions[0]).toMatchObject({
    mode: 'live', output: 'report', topic_study: true, paper_sort: 'citations', allow_external: true,
    require_approval: true, max_rounds: 4, max_tools: 5, max_model_calls: 7,
  })
  expect(submissions[0]).not.toHaveProperty('paper_study')
  await expect(page.locator('#approval-scope')).toContainText('retrieval bias')
  const plans = page.locator('details.plan-region')
  await expect(plans).toHaveCount(3)
  await plans.nth(1).locator('summary').click()
  await expect(plans.nth(1).locator('.tag')).toHaveText('仅题录')
  await expect(plans.nth(1)).toContainText('1 条来源记录 · 0 条摘要证据')
  await plans.last().locator('summary').click()
  await expect(plans.last()).toContainText('寻找反例 · counterexample fixture')
  await page.getByRole('button', { name: '新建研究', exact: true }).click()
  await expect(toggle).not.toBeChecked()
})
