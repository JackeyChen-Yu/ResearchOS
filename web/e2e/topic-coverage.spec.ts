import { expect, test } from '@playwright/test'

test('topic coverage distinguishes body citations, candidates and gaps with local reads only', async ({ page }) => {
  const id = '7dd9008b-1fbb-4cbf-8cce-9da59ad734b2'
  const source = {
    source_id: 's1', source_type: 'paper', content_hash: 'hash', title: 'Original source',
    retrieved_at: '2026-01-01T00:00:00Z', canonical_url: null,
  }
  const evidence = {
    evidence_id: 'e1', source_id: 's1', scope: 'abstract', exact_span: 'Used text',
    snapshot_id: 'snap', locator: { start: 0, end: 9 },
  }
  const run = {
    run_id: id, question: 'Retrieval gaps', status: 'partial', mode: 'live', report_ready: true,
    topic_study: true, remaining: null, cancel_requested: false, tasks: {
      found: { task_id: 'found', status: 'completed', evidence_ids: ['e1'], source_ids: ['s1'] },
      more: { task_id: 'more', status: 'completed', evidence_ids: ['e2', 'e3'], source_ids: ['s2'] },
      title: { task_id: 'title', status: 'empty', evidence_ids: [], source_ids: ['s3'] },
      none: { task_id: 'none', status: 'empty', evidence_ids: [], source_ids: [] },
      failed: { task_id: 'failed', status: 'failed', reason: 'timeout' },
    },
    plans: [{ version: 1, tasks: ['found', 'more', 'title', 'none', 'failed'].map(key => ({
      id: key, objective: 'Question ' + key, acceptance: 'Verify claim',
      search_intent: key === 'found' ? 'counterexample' : 'explore', query: { terms: [key] }, depends_on: [],
    })) }],
  }
  const report = {
    question: run.question, mode: run.mode, status: run.status, title: 'Topic report', stop_reason: 'round_limit',
    summary_claims: [{ claim_id: 'claim', text: 'Conclusion', kind: 'fact', evidence_ids: ['e1'] }],
    limitations: [], sections: [], references: [{ number: 1, evidence, source }],
    leads: [{ ...source, title: 'Candidate paper', source_id: 's3' }],
  }
  const reads: string[] = []
  const writes: string[] = []
  await page.route('**/*', route => {
    const url = new URL(route.request().url())
    if (route.request().method() !== 'GET') writes.push(url.pathname)
    if (url.hostname !== '127.0.0.1' || route.request().method() !== 'GET') return route.abort()
    return route.continue()
  })
  const root = '**/api/runs/' + id
  await page.route('**/api/runs?**', route => route.fulfill({ json: [run] }))
  await page.route(root, route => route.fulfill({ json: run }))
  await page.route(root + '/events?**', route => route.fulfill({
    contentType: 'text/event-stream', body: 'event: settled\ndata: {}\n\n',
  }))
  await page.route(root + '/report', route => route.fulfill({ json: report }))
  await page.route(root + '/evidence/*', route => {
    const key = new URL(route.request().url()).pathname.split('/').pop()!
    expect(route.request().method()).toBe('GET')
    reads.push(key)
    if (key === 'e1') return route.fulfill({ json: { source, evidence, verified: true } })
    return route.fulfill({ json: {
      evidence: { ...evidence, evidence_id: key, source_id: 's2', exact_span: 'More text' },
      source: { ...source, source_id: 's2', title: key === 'e2' ? 'Candidate' : 'Unverified' },
      verified: key === 'e2',
    } })
  })
  await page.setViewportSize({ width: 375, height: 820 })
  await page.goto('/')
  await page.getByRole('navigation', { name: '主导航' }).getByText('研究历史').click()
  await page.locator('.history-row').filter({ hasText: run.question }).getByLabel('直接打开报告').click()
  const region = page.getByRole('region', { name: '问题覆盖与缺口' })
  await expect(region).toContainText('1 / 5 项检索有正文引用')
  await expect(region).toContainText('2 条摘要未引用')
  await region.getByRole('button', { name: '逐项核对' }).click()
  for (const text of ['仅题录', '未命中', '有摘要未引用', '检索失败', '正文已引用']) {
    await expect(region.getByText(text, { exact: true })).toBeVisible()
  }
  await expect(region).toContainText('检索意图不代表论文支持或反驳')
  expect(reads).toEqual([])
  await region.getByRole('button', { name: '正文引用 [1]' }).click()
  await expect(page.getByRole('dialog', { name: '引用证据' })).toContainText('Used text')
  await page.keyboard.press('Escape')
  await region.getByRole('button', { name: '未引用摘要 1' }).click()
  await expect(region.getByRole('status')).toContainText('More text')
  await region.getByRole('button', { name: '未引用摘要 2' }).click()
  await expect(region.getByRole('status')).toContainText('无法核对')
  await expect(region).not.toContainText('Unverified')
  await region.getByRole('button', { name: '定位候选论文 · Candidate paper' }).click()
  await expect(page.locator('.paper-row').filter({ hasText: 'Candidate paper' })).toBeFocused()
  expect(await region.evaluate(element => element.scrollWidth <= element.clientWidth)).toBe(true)
  await region.getByRole('button', { name: '收起详情' }).click()
  await expect(region.getByRole('status')).toHaveCount(0)
  expect(reads).toEqual(['e1', 'e2', 'e3'])
  expect(writes).toEqual([])
})
