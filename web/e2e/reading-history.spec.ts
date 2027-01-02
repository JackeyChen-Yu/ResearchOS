import { createHash } from 'node:crypto'
import { expect, test, type Page } from '@playwright/test'

function candidate(n: number) {
  const identifier = 'arxiv:2401.1234' + n + 'v2'
  return {
    work_id: 'w' + n, title: '文献 ' + n, identifiers: [identifier], identifier,
    material: 'abstract', version_status: 'pinned', warning: null, reason: '需核对全文',
    can_prefill: true, pinned: false, conflict: false, cited: true,
  }
}

async function setup(page: Page, empty = false) {
  const run = {
    run_id: '0e9ac34e-76fb-4743-beb3-19174b20b54d', question: '同一研究问题',
    status: empty ? 'insufficient_evidence' : 'completed', topic_study: true,
    mode: 'live', report_ready: true, tasks: {}, plans: [], remaining: null,
  }
  const activity = { reads: 0, suggestions: 0, writes: 0, fingerprint: 'a'.repeat(64) }
  const papers = empty ? [] : [candidate(1)]
  const context = createHash('sha256').update(JSON.stringify([
    run.run_id, run.question, papers.map(row => [row.work_id, row.title, row.identifiers]),
  ])).digest('hex')
  await page.route('**/*', route => {
    const req = route.request(), { hostname, pathname } = new URL(req.url())
    if (req.method() !== 'GET') {
      activity.writes++
      return route.abort()
    }
    if (hostname !== '127.0.0.1') return route.abort()
    if (pathname === '/api/preferences') return route.fulfill({ json: {
      provider: 'compatible', base_url: 'https://example.invalid', model: 'fixture', has_key: true,
      arxiv_enabled: true, openalex_enabled: true, editable: true, revision: 'a'.repeat(32),
    } })
    const path = '/api/runs/' + run.run_id
    if (pathname === '/api/library') return route.fulfill({ json: [] })
    if (pathname === '/api/runs') return route.fulfill({ json: [run] })
    if (pathname === path) return route.fulfill({ json: run })
    if (pathname === path + '/events') return route.fulfill({
      contentType: 'text/event-stream', body: 'event: settled\ndata: {}\n\n',
    })
    if (pathname === path + '/report') return route.fulfill({ json: {
      title: '报告', status: run.status, question: run.question, mode: 'live', leads: [],
      references: [], sections: [], summary_claims: [], limitations: [], stop_reason: 'round_limit',
    } })
    if (pathname === path + '/reading-suggestions') {
      activity.suggestions++
      return route.fulfill({ json: { ...run, suggestions: papers } })
    }
    if (pathname === path + '/reading-history') {
      activity.reads++
      return route.fulfill({ json: {
        run_id: run.run_id, context, suggestions: [2, 3, 4].map(candidate), limited: false, warnings: [],
        fingerprint: activity.fingerprint, unbound: 0, previous_finished_at: '2026-01-01T00:00:00Z',
        previous_policy: 'topic-search-v1', current_policy: 'topic-search-v2',
      } })
    }
    return route.continue()
  })
  await page.goto('/')
  await page.getByRole('navigation', { name: '主导航' }).getByText('研究历史').click()
  await page.locator('.history-row').filter({ hasText: run.question }).getByLabel('直接打开报告').click()
  await expect(page.getByRole('region', { name: '全文选读' })).toBeVisible()
  expect(activity.reads).toBe(0)
  return activity
}

test('a missing citation shares the cap and cannot be drafted after the archive changes', async ({ page }) => {
  const activity = await setup(page)
  await page.getByRole('button', { name: '查看选读建议' }).click()
  await page.getByRole('checkbox', { name: '文献 1' }).check()
  const initial = page.getByLabel('精读标识 · 文献 1')
  await initial.fill('2401.12341v1')
  expect(activity.reads).toBe(0)
  await page.getByRole('button', { name: '找回上次引用' }).click()
  await page.getByRole('checkbox', { name: '文献 2' }).check()
  await expect(page.getByLabel('精读标识 · 文献 2')).not.toBeEditable()
  await page.getByRole('checkbox', { name: '文献 3' }).check()
  await expect(page.getByRole('checkbox', { name: '文献 4' })).toBeDisabled()
  await expect(initial).toHaveValue('2401.12341v1')
  activity.fingerprint = 'b'.repeat(64)
  await page.getByRole('button', { name: '确认并填入研究草稿' }).click()
  await expect(page.getByRole('alert')).toContainText('未能核对同题归档')
  expect(activity.reads).toBe(2)
  await page.getByRole('button', { name: '移除历史候选' }).click()
  await expect(initial).toHaveValue('2401.12341v1')
  await expect(page.getByRole('checkbox', { name: '文献 2' })).toHaveCount(0)
  expect(activity.writes).toBe(0)
})

test('an empty current report offers the previous citations directly without downloading', async ({ page }) => {
  await page.setViewportSize({ width: 475, height: 930 })
  const activity = await setup(page, true)
  await expect(page.getByRole('button', { name: '查看选读建议' })).toHaveCount(0)
  await page.getByRole('button', { name: '找回上次引用' }).click()
  await page.getByRole('checkbox', { name: '文献 2' }).check()
  await page.getByRole('button', { name: '确认并填入研究草稿' }).click()
  const picker = page.getByRole('dialog', { name: '从论文库选择' })
  await expect(picker).toContainText('arxiv:2401.12342v2')
  await expect(picker.getByRole('button', { name: '确认选择' })).toBeDisabled()
  await picker.getByRole('button', { name: '取消选择' }).click()
  await expect(page.getByRole('button', { name: '开始研究' })).toBeDisabled()
  expect(activity).toMatchObject({ reads: 2, suggestions: 0, writes: 0 })
})
