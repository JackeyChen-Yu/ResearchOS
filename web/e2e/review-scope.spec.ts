import { expect, test } from '@playwright/test'
import { createHash } from 'node:crypto'

test('a PDF report shows its own verification input counts and clears them after navigation', async ({ page }) => {
  const runs = ['indexed', 'legacy', 'stale'].map((name, i) => ({
    run_id: 'eda09c39-fdc7-4275-a67c-052c0fd01f1' + i, question: 'Scope ' + name,
    mode: 'live', status: 'partial', report_ready: true, plans: [], tasks: {}, remaining: null,
    cancel_requested: false,
  }))
  const claim = { claim_id: 'c1', text: '带引文的主张', kind: 'fact', evidence_ids: ['e1'] }
  const digest = createHash('sha256').update(JSON.stringify([['c1', 'fact', claim.text, ['e1']]])).digest('hex')
  await page.setViewportSize({ width: 375, height: 820 })
  await page.route('**/api/runs?**', route => route.fulfill({ json: runs }))
  for (const [i, run] of runs.entries()) {
    const path = '**/api/runs/' + run.run_id
    const events = [
      ['verify', 'pdf_context_selected', { candidate_count: 9, claim_count: 6 }],
      ['writer', 'report_drafted', { repairs: 1 }],
      ['verify', 'pdf_context_selected', i === 0
        ? { indexed_pdf: true, original_fit: 1, candidate_count: 2, claim_count: 2 }
        : { candidate_count: 2, claim_count: 1 }],
      ['verify', 'model_finished', {}],
      ['verify', 'semantic_reviewed', {}],
      ['verify', 'citations_checked', { draft: { attempt: 2 }, cited_claims_sha256: digest }],
      ['publish', 'report_validated', { references: 1, dropped_claims: 1 }],
      ['publish', 'artifacts_saved', {}],
    ].map(([node, event_type, details], index) => 'data: ' + JSON.stringify({
      node, event_type, details, event_id: index + 1, run_id: run.run_id, public_summary: 'ok',
    }) + '\n\n')
    await page.route(path, route => route.fulfill({ json: run }))
    await page.route(path + '/events?**', route => route.fulfill({
      contentType: 'text/event-stream', body: events.join('') + 'event: settled\ndata: {}\n\n',
    }))
    await page.route(path + '/report', route => route.fulfill({ json: {
      title: 'PDF report', mode: run.mode, status: run.status, question: run.question, stop_reason: 'round_limit',
      library_titles: ['Paper'], dropped_claims: 1, sections: [], limitations: [],
      summary_claims: [i === 2 ? { ...claim, text: '另一版主张' } : claim],
      references: [{ number: 1, source: { library_id: 'paper', title: 'Paper' },
        evidence: { evidence_id: 'e1', locator: { page: 1 } } }],
    } }))
  }
  await page.goto('/')
  for (const [i, run] of runs.entries()) {
    await page.getByRole('navigation', { name: '主导航' }).getByText('研究历史').click()
    await page.locator('.history-row').filter({ hasText: run.question }).getByLabel('直接打开报告').click()
    const report = page.getByRole('region', { name: '研究报告' })
    await expect(report).toContainText(run.question)
    if (i === 2) {
      await expect(report).toContainText('另一版主张')
      await expect(report.getByLabel('主张送审范围')).toHaveCount(0)
      continue
    }
    const scope = report.getByLabel('主张送审范围')
    await expect(scope).toContainText(i === 0 ? '本次送审 2 / 2' : '本次送审 1 / 2')
    await expect(scope).toContainText(i === 0 ? '合并重复题名前可容纳 1 条' : '1 条未送审')
    await expect(scope).toContainText('送审数量不代表核验通过数或报告完整度')
    expect(await scope.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  }
})
