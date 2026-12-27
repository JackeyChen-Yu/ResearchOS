import { expect, test, type Page, type Route } from '@playwright/test'

const id = 'usage-fixture'
const path = '**/api/runs/' + id
const inactive = 'event: settled\ndata: {}\n\n'
const usage = {
  model_calls: 4, local_tool_calls: 1, external_tool_calls: 2,
  input_tokens: 32, output_tokens: 14, model_calls_without_usage: 0,
  unknown_operations: 0, pending_operations: 0, pending_model_calls: 0, cost: null,
}
const run = {
  run_id: id, mode: 'live', model: 'test-model', question: '检查运行状态和费用提示',
  status: 'completed', plans: [], tasks: {}, cancel_requested: false, report_ready: true,
  remaining: { rounds: 4, tools: 5, models: 2 }, usage,
}

function gate() {
  let release!: () => void
  const ready = new Promise<void>(resolve => { release = resolve })
  return { ready, release }
}

async function open(page: Page, details: (route: Route) => Promise<void>,
  events: (route: Route) => Promise<void> = route => route.fulfill({ contentType: 'text/event-stream', body: inactive })) {
  await page.route('**/api/preferences', route => route.fulfill({ json: {
    editable: false, has_key: false, model: '', arxiv_enabled: false, openalex_enabled: false,
  } }))
  await page.route(path, details)
  await page.route(path + '/events?**', events)
  await page.route(path + '/report', route => route.fulfill({ json: {
    title: '用量测试报告', question: run.question, mode: 'live', status: 'partial', stop_reason: 'verify_unconfirmed',
    summary_claims: [], sections: [], limitations: [], references: [],
  } }))
  await page.addInitScript(key => sessionStorage.setItem('researchos.run', key), id)
  await page.goto('/')
}

test('unbound approval cannot resume live work but still offers a stop action', async ({ page }) => {
  await page.route('**/api/config', route => route.fulfill({ status: 503, json: { detail: '暂不可用' } }))
  await open(page, route => route.fulfill({ json: {
    ...run, status: 'awaiting_approval', report_ready: false,
  } }))
  for (const name of ['批准补检', '拒绝补检']) await expect(page.getByRole('button', { name })).toBeDisabled()
  await expect(page.getByRole('button', { name: '停止后续调用' })).toBeEnabled()
  await page.unroute('**/api/config')
  await page.getByRole('button', { name: '重新载入配置' }).click()
  await expect(page.getByRole('button', { name: '批准补检' })).toBeEnabled()
})

test('a slow poll cannot undo settlement or hide uncertain charges on the report', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 820 })
  await page.emulateMedia({ colorScheme: 'dark' })
  let polls = 0, streams = 0
  const slow = gate(), settle = gate(), release = gate()
  const final = { ...run, status: 'partial', stop_reason: 'verify_unconfirmed',
    model_audit: { status: 'conflict', attempts: [
      { role: 'writer', outcome: 'ok', input_tokens: 147, output_tokens: 35, duration_ms: 1200, event_id: 1 },
      { role: 'verify', outcome: 'unknown', input_tokens: null, output_tokens: null, duration_ms: null, event_id: 3 },
    ] },
    usage: { ...usage, model_calls: 2, unknown_operations: 1, model_calls_without_usage: 1, input_tokens: null, output_tokens: null } }
  const active = { ...run, status: 'running', report_ready: false,
    usage: { ...final.usage, unknown_operations: 0, pending_operations: 2, pending_model_calls: 1 } }
  const event = (event_id: number, event_type: string, public_summary: string) =>
    'data: ' + JSON.stringify({ event_id, node: 'verify', event_type, public_summary, details: {},
      timestamp: '2026-01-01T14:14:00Z' }) + '\n\n'
  await open(page, async route => {
    const request = ++polls
    if (request === 2) {
      slow.release()
      await release.ready
      return route.fulfill({ json: active, headers: { 'x-late-poll': 'yes' } })
    }
    return route.fulfill({ json: request === 1 ? active : final })
  }, async route => {
    if (++streams === 1) return route.fulfill({ contentType: 'text/event-stream',
      body: 'retry: 220\n\n' + event(1, 'model_finished', 'ok') + event(2, 'model_retry', 'connection_error') })
    await settle.ready
    await route.fulfill({ contentType: 'text/event-stream',
      body: event(3, 'model_finished', 'unknown_operation') + event(4, 'semantic_review_unavailable', 'unknown_operation') +
        event(5, 'repair_skipped', '停止重写') + inactive })
  })
  const progress = page.getByRole('region', { name: '研究进度' })
  await expect(progress).toContainText('暂未完成 2 次请求（模型 1 次、外部检索 1 次）')
  await expect(progress).toContainText('模型请求 2')
  await expect(progress).not.toContainText('缺少完整')
  await slow.ready
  settle.release()
  const report = page.getByRole('button', { name: '打开报告' })
  await expect(report).toBeVisible()
  const late = page.waitForResponse(response => response.headers()['x-late-poll'] === 'yes')
  release.release()
  await (await late).finished()
  await page.evaluate(() => new Promise<void>(done => requestAnimationFrame(() => requestAnimationFrame(() => done()))))
  await expect(report).toBeVisible()
  await expect(progress).toContainText('核验请求结果未确认，已停止自动重写与重验')
  await expect(progress).not.toContainText('暂未完成 2 次')
  const timeline = page.getByRole('list', { name: '事件记录' })
  await expect(timeline).toContainText('请求结果未确认')
  await expect(timeline).toContainText('模型重试')
  await expect(timeline).toContainText('未重写报告')
  await expect(timeline).not.toContainText('unknown_operation')
  await expect(progress).toContainText('合计以本机账本为准')
  await progress.getByText(/模型请求明细.*记录有冲突/).click()
  const attempts = page.getByRole('list', { name: '逐次模型请求' }).getByRole('listitem')
  await expect(attempts).toHaveCount(2)
  await expect(attempts.first()).toContainText('输入 147 · 输出 35')
  await expect(attempts.first()).toContainText('1.20 s')
  await expect(attempts.last()).toContainText('Token 未知')
  await expect(attempts.last()).toContainText('结果未确认')
  await expect(progress).toContainText('下方按账本列出')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await report.click()
  await expect(page.getByRole('heading', { name: '用量测试报告' })).toBeVisible()
  await expect(page.getByRole('status')).toContainText('1 次模型请求缺少完整的 Token 记录')
  await expect(page.getByRole('status')).toContainText('核对服务商账单')
  await expect(page.getByRole('status')).toContainText('合计以本机账本为准')
})

test('missing records do not look like a free run', async ({ page }) => {
  await open(page, route => route.fulfill({ json: { ...run, usage: undefined, remaining: null } }))
  const group = page.getByRole('group', { name: '研究用量' })
  for (const name of ['已用检索', '剩余检索', '模型请求', '剩余模型请求', 'Token 合计']) {
    await expect(group).toContainText(name + ' 未知')
  }
  await expect(group).not.toContainText('0')
  await expect(group).toContainText('费用未知')
  await expect(page.getByText(/用量记录不完整/)).toBeVisible()
})

test('a narrow interrupted run distinguishes tool reservations, shared calls and partial tokens', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 820 })
  await page.emulateMedia({ colorScheme: 'dark' })
  await open(page, route => route.fulfill({ json: {
    ...run, status: 'incomplete', model: 'long-model-name-'.repeat(12), report_ready: false,
    remaining: { tools: null, models: null, rounds: 4 },
    usage: { ...usage, pending_operations: 1, shared_model_calls: 2, shared_local_tool_calls: 1, output_tokens: null },
  } }))
  const progress = page.getByRole('region', { name: '研究进度' })
  await expect(progress).toContainText('Token 合计 未知')
  await expect(progress).toContainText('共享抵扣 · 模型 2 次、本机检索 1 次')
  await expect(progress).toContainText('1 次请求未确认（外部检索 1 次）')
  await expect(progress).not.toContainText('仍在更新')
  await expect(progress).toContainText('恢复后可能继续调用模型并产生费用')
  await expect(page.getByRole('button', { name: '恢复运行' })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
})

for (const stop of [false, true]) {
  test('approval explains that denial can still incur costs before ' + (stop ? 'stopping' : 'denying'), async ({ page }) => {
    const posts: unknown[] = []
    await page.setViewportSize({ width: 390, height: 844 })
    for (const action of ['resume', 'cancel']) {
      await page.route(path + '/' + action, async route => {
        posts.push([action, route.request().postDataJSON()])
        await route.fulfill({ status: 202, json: {} })
      })
    }
    await open(page, route => route.fulfill({ json: posts.length ? run : {
      ...run, status: 'awaiting_approval', report_ready: false, approval: { description: '补检缺失的实验条件。' },
    } }))
    const controls = page.getByRole('region', { name: '运行控制' })
    const deny = controls.getByRole('button', { name: '拒绝补检' })
    await expect(deny).toHaveAccessibleDescription(/只会跳过补充检索.*写作和核验.*产生费用.*停止后续调用/)
    await expect(page.getByRole('group', { name: '研究用量' })).toContainText('Token 合计 46')
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
    expect(posts).toHaveLength(0)
    await (stop ? controls.getByRole('button', { name: '停止后续调用' }) : deny).click()
    await expect(controls).not.toBeVisible()
    expect(posts).toEqual([stop ? ['cancel', {}] : ['resume', { decision: 'deny', allow_external: true }]])
  })
}
