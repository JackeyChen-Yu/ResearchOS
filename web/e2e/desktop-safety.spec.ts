import { test, expect, type Page } from '@playwright/test'

const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })
const canQuit = (page: Page) => page.evaluate(() =>
  window.dispatchEvent(new Event('researchos:query-close', { cancelable: true })))
const save = (page: Page) => page.evaluate(() =>
  window.dispatchEvent(new Event('researchos:save')))
const closeState = (page: Page) => page.evaluate(() => window.researchOSCloseState?.())
const disconnect = (page: Page) => page.evaluate(() =>
  window.dispatchEvent(new Event('researchos:disconnected')))

async function newRecord(page: Page, id: string) {
  const result = await page.request.post('/api/library', {
    data: { identifier: '10.1000/' + id, title: id },
  })
  expect(result.ok()).toBeTruthy()
  return '/api/library/' + (await result.json()).id
}

async function open(page: Page, name: string) {
  await page.goto('/')
  await button(page, '论文库').click()
  await button(page, name).click()
  await expect(page.getByLabel('论文标题', { exact: true })).toHaveValue(name)
}

test('local PDF work remains available when the initial connection has not loaded', async ({ page }) => {
  const path = await newRecord(page, 'WaitingForProfile')
  await page.setContent('<p>Offline reading fixture</p>')
  const pdf = await page.pdf()
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  let pending = true
  await page.route('**/api/preferences', async route => {
    if (pending) {
      await gate
      return route.fulfill({ status: 500, json: { detail: '服务暂不可用' } })
    }
    return route.fulfill({ json: { has_key: true, model: 'local-fixture', revision: 'a'.repeat(32) } })
  })
  const external: string[] = []
  for (const action of ['download', 'explain']) await page.route('**' + path + '/' + action, route => {
    external.push(action)
    return route.abort()
  })
  await open(page, 'WaitingForProfile')
  await expect(button(page, '联网下载 PDF')).toBeDisabled()
  await page.getByLabel('关联 PDF', { exact: true }).setInputFiles({
    name: 'fixture.pdf', mimeType: 'application/pdf', buffer: pdf,
  })
  await button(page, '阅读 PDF').click()
  await expect(page.locator('.textLayer').first()).toContainText('Offline')
  await expect(button(page, '解读本页')).toBeDisabled()
  pending = false
  release()
  await expect(page.getByText(/联网操作已暂停/)).toBeVisible()
  await button(page, '摘录本页').click()
  await save(page)
  await expect.poll(async () => (await (await page.request.get(path)).json()).notes).toContain('Offline')
  await expect(button(page, '解读本页')).toBeDisabled()
  await button(page, '重新载入配置').click()
  await expect(button(page, '解读本页')).toBeEnabled()
  expect(external).toEqual([])
  await page.request.delete(path)
})

test('catalog exports require confirmation of all papers and reject a later note from another window', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 820 })
  await page.emulateMedia({ colorScheme: 'dark' })
  const first = await newRecord(page, 'VisibleExport')
  const second = await newRecord(page, 'HiddenExport')
  const count = (await (await page.request.get('/api/library')).json()).length
  const downloads: URL[] = []
  page.on('download', download => downloads.push(new URL(download.url())))
  await open(page, 'VisibleExport')
  await page.getByLabel('搜索论文').fill('VisibleExport')
  await expect(button(page, 'HiddenExport')).toHaveCount(0)
  const review = page.getByRole('dialog', { name: '导出 RIS 清单' })
  await button(page, '导出清单').click()
  await expect(review).toContainText('全部 ' + count + ' 篇论文')
  await expect(review).toContainText('已保存的阅读笔记')
  await expect(review).toContainText('筛选范围外')
  expect(await review.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true)
  await page.keyboard.press('Escape')
  await button(page, '导出清单').click()
  expect((await page.request.patch(second, { data: { notes: 'Newer hidden observation' } })).ok()).toBe(true)
  await button(page, '确认导出').click()
  await expect(review.getByRole('alert')).toContainText('论文库已变化')
  await expect(review).not.toContainText('Newer hidden observation')
  expect(downloads).toHaveLength(0)
  await review.getByRole('button', { name: '刷新论文库' }).click()
  await button(page, '导出笔记').click()
  const next = page.waitForEvent('download')
  await button(page, '确认导出').click()
  expect(await (await next).failure()).toBeNull()
  expect(downloads).toHaveLength(1)
  expect(downloads[0].searchParams.get('revision')).toMatch(/^[a-f0-9]{64}$/)
  expect(downloads[0].searchParams.get('format')).toBe('md')
  for (const path of [first, second]) await page.request.delete(path)
  await page.route('**/api/library', route => route.fulfill({ json: [] }))
  await button(page, '刷新论文库').click()
  await expect(page.getByRole('heading', { name: '添加第一篇论文' })).toBeVisible()
  await expect(button(page, '导出清单')).toBeDisabled()
  await expect(button(page, '导出笔记')).toBeDisabled()
})

test('two editors merge independent updates, protect conflicting notes and require a new delete decision', async ({ page, context }, info) => {
  const path = await newRecord(page, 'TwoWindows')
  const second = await context.newPage()
  await Promise.all([open(page, 'TwoWindows'), open(second, 'TwoWindows')])
  const notes = (p: Page) => p.getByLabel('阅读笔记')
  const read = async () => (await page.request.get(path)).json()
  await expect.poll(() => canQuit(page)).toBe(true)
  await notes(page).fill('Window one')
  expect(await canQuit(page)).toBe(false)
  await save(page)
  await expect(button(page, '保存修改')).toBeDisabled()
  await expect.poll(() => canQuit(page)).toBe(true)
  await second.getByLabel('标签', { exact: true }).fill('evidence')
  await second.keyboard.press('Control+s')
  await expect(notes(second)).toHaveValue('Window one')
  await expect.poll(() => canQuit(second)).toBe(true)
  expect((await read()).tags).toEqual(['evidence'])
  await notes(second).fill('New text from the second window')
  await save(second)
  await expect.poll(() => canQuit(second)).toBe(true)
  await notes(page).fill('My unsaved observation')
  await button(page, '研究历史').click()
  const panel = page.getByRole('region', { name: '核对修改' })
  await expect(panel).toBeVisible()
  await expect(panel).toContainText('My unsaved observation')
  await expect(panel).toContainText('New text from the second window')
  await expect(button(page, '保存修改')).toBeDisabled()
  expect((await read()).notes).toBe('New text from the second window')
  await page.screenshot({ path: info.outputPath('notes-conflict.png'), fullPage: true })
  await button(page, '保留我的修改').click()
  expect(await canQuit(page)).toBe(false)
  await save(page)
  await expect(button(page, '保存修改')).toBeDisabled()
  await expect.poll(() => canQuit(page)).toBe(true)
  expect((await read()).notes).toBe('My unsaved observation')
  await notes(second).fill('Other changes')
  await button(second, '保存修改').click()
  await button(second, '采用已存版本').click()
  await expect(notes(second)).toHaveValue('My unsaved observation')
  await expect.poll(() => canQuit(second)).toBe(true)
  await button(page, '删除论文').click()
  await notes(second).fill('A newer note')
  await save(second)
  await expect.poll(() => canQuit(second)).toBe(true)
  await button(page, '确认删除').click()
  await expect(page.getByRole('alert')).toContainText('未删除')
  await expect(notes(page)).toHaveValue('A newer note')
  expect((await read()).notes).toBe('A newer note')
  await second.close()
  await page.request.delete(path)
})

test('an edit to a removed entry is recoverable in the open editor', async ({ page }) => {
  const path = await newRecord(page, 'DeletedWhileEditing')
  await open(page, 'DeletedWhileEditing')
  await page.getByLabel('阅读笔记').fill('Copy before discarding')
  expect((await page.request.delete(path)).ok()).toBeTruthy()
  await button(page, '刷新论文库').click()
  await expect(page.getByRole('alert')).toContainText('已在其他窗口删除')
  await expect(page.getByLabel('阅读笔记')).toHaveValue('Copy before discarding')
  expect(await canQuit(page)).toBe(false)
  await button(page, '撤销修改').click()
  await button(page, '刷新论文库').click()
  await expect(button(page, 'DeletedWhileEditing')).toHaveCount(0)
  await expect.poll(() => canQuit(page)).toBe(true)
})

test('desktop exit guard and explicit save work without exposing key material or auto-saving settings', async ({ page }) => {
  let writes = 0
  const profile = {
    base_url: 'https://example.invalid', provider: 'compatible',
    model: 'demo', has_key: true, editable: true, arxiv_enabled: true, openalex_enabled: false,
    has_openalex_key: false, storage_error: null, legacy_available: false,
  }
  await page.route('**/api/preferences', async route => {
    if (route.request().method() === 'PUT') writes++
    await route.fulfill({ json: profile })
  })
  await page.goto('/')
  await button(page, '设置').click()
  const secret = page.getByLabel('API Key', { exact: true })
  await secret.fill('synthetic-input')
  expect(await canQuit(page)).toBe(false)
  await button(page, '研究历史').click()
  const dialog = page.getByRole('dialog', { name: '放弃未保存的设置？' })
  await expect(dialog).toBeVisible()
  await expect(dialog).not.toContainText('synthetic-input')
  await button(page, '继续编辑').click()
  await expect(secret).toHaveValue('synthetic-input')
  expect(writes).toBe(0)
  await save(page)
  await expect(secret).toHaveValue('')
  await expect.poll(() => canQuit(page)).toBe(true)
  await secret.fill('discard-this')
  await button(page, '新建研究').click()
  await button(page, '放弃修改').click()
  await page.getByLabel('研究问题').fill('Keep this draft')
  await button(page, '设置').click()
  await expect(secret).toHaveValue('')
  expect(writes).toBe(1)
  expect(await canQuit(page)).toBe(false)
  await button(page, '新建研究').click()
  await expect(page.getByLabel('研究问题')).toHaveValue('Keep this draft')
})

test('switching endpoints clears only the pending model key and stale test results', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark' })
  await page.setViewportSize({ width: 390, height: 844 })
  let profile = {
    base_url: 'https://first.invalid/v1', provider: 'compatible', model: 'model-one',
    has_key: true, editable: true, arxiv_enabled: true, openalex_enabled: true,
    has_openalex_key: false, storage_error: null, legacy_available: false,
  }
  const writes: Record<string, unknown>[] = []
  await page.route('**/api/preferences', async route => {
    const request = route.request()
    if (request.method() === 'PUT') {
      const { api_key, openalex_key, ...settings } = request.postDataJSON()
      writes.push(request.postDataJSON())
      profile = { ...profile, ...settings, has_key: !!api_key, has_openalex_key: !!openalex_key }
    }
    await route.fulfill({ json: profile })
  })
  await page.route('**/api/preferences/check/models', route => route.fulfill({
    json: { message: '旧地址测试成功', models: ['first-only'] },
  }))
  await page.goto('/')
  await button(page, '设置').click()
  await button(page, '测试连接并读取模型').click()
  await expect(page.getByText('旧地址测试成功', { exact: false })).toBeVisible()
  const input = (name: string) => page.getByLabel(name, { exact: true })
  const key = input('API Key')
  await input('OpenAlex API Key').fill('separate-fixture')
  await key.fill('first-fixture')
  await input('API 地址').fill(profile.base_url + '/')
  await expect(key).toHaveValue('first-fixture')
  await input('API 地址').fill('https://second.invalid/v1')
  await expect(key).toHaveValue('')
  await expect(page.getByText(/已清空未保存的模型密钥/)).toBeVisible()
  await expect(page.getByText(/旧地址测试成功/)).toHaveCount(0)
  await expect(page.locator('#provider-models option')).toHaveCount(0)
  await expect(input('OpenAlex API Key')).toHaveValue('separate-fixture')
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await save(page)
  await expect(page.getByText('设置已保存')).toBeVisible()
  expect(writes).toHaveLength(1)
  expect(writes[0]).not.toHaveProperty('api_key')
  expect(writes[0]).toMatchObject({ base_url: 'https://second.invalid/v1', openalex_key: 'separate-fixture' })
  await key.fill('second-fixture')
  await page.getByLabel('服务商').selectOption('deepseek')
  await expect(key).toHaveValue('')
  await key.fill('fresh-fixture')
  await button(page, '保存设置').click()
  await expect.poll(() => writes.length).toBe(2)
  expect(writes[1]).toMatchObject({ provider: 'deepseek', api_key: 'fresh-fixture' })
})

test('a connection conflict never automatically resends credentials or replaces an edited setting', async ({ page }) => {
  let profile = {
    base_url: 'https://example.invalid', provider: 'compatible', model: 'model-one',
    has_key: true, editable: true, arxiv_enabled: true, openalex_enabled: false,
    has_openalex_key: false, storage_error: null, legacy_available: false, revision: 'a'.repeat(32),
  }
  const writes: string[] = []
  await page.route('**/api/preferences', async route => {
    const req = route.request()
    if (req.method() === 'PUT') {
      const revision = req.headers()['x-researchos-connection']
      writes.push(revision)
      if (revision !== profile.revision) {
        return route.fulfill({ status: 409, headers: { 'X-ResearchOS-Connection-Stale': '1' },
          json: { detail: '连接设置已变化，请重新载入设置后再确认。' } })
      }
      profile = { ...profile, revision: 'c'.repeat(32) }
    }
    await route.fulfill({ json: profile })
  })
  await page.goto('/')
  await button(page, '设置').click()
  const secret = page.getByLabel('API Key', { exact: true })
  await secret.fill('window-one-input')
  profile = { ...profile, model: 'model-two', revision: 'b'.repeat(32) }
  await save(page)
  await expect(page.getByRole('alert')).toContainText('连接设置已变化')
  const reload = button(page, '重新载入设置')
  await reload.click()
  await button(page, '继续编辑').click()
  await expect(secret).toHaveValue('window-one-input')
  await reload.click()
  await button(page, '放弃修改').click()
  await expect(secret).toHaveValue('')
  await expect(page.getByPlaceholder('手动输入或读取模型列表')).toHaveValue('model-two')
  expect(writes).toEqual(['a'.repeat(32)])
  await secret.fill('window-one-reentered')
  await save(page)
  await expect(secret).toHaveValue('')
  expect(writes).toEqual(['a'.repeat(32), 'b'.repeat(32)])
  await expect(reload).toHaveCount(0)
})

test('desktop close checks all engine jobs and refuses to assume silence on errors', async ({ page }) => {
  await page.goto('/')
  await expect.poll(() => closeState(page)).toBe('safe')
  const field = page.getByLabel('研究问题')
  await field.fill('Do not close on my draft')
  expect(await closeState(page)).toBe('edits')
  let pending = 1
  await page.route('**/api/activity', route => route.fulfill({ json: { pending_runs: pending } }))
  await button(page, '研究历史').click()
  expect(await closeState(page)).toBe('both')
  await button(page, '新建研究').click()
  await field.fill('')
  expect(await closeState(page)).toBe('active')
  pending = -1
  expect(await closeState(page)).toBe('unknown')
  await page.route('**/api/activity', route => route.abort())
  expect(await closeState(page)).toBe('unknown')
})

test('an older idle reply cannot close a newly accepted run after the composer has cleared', async ({ page }) => {
  const id = 'close-fixture'
  let pending = 0, checks = 0, submissions = 0
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  let captured!: () => void
  const snapshot = new Promise<void>(resolve => { captured = resolve })
  await page.route('**/api/preferences', route => route.fulfill({ json: {
    model: 'test-only', has_key: true, editable: false, arxiv_enabled: true,
  } }))
  await page.route('**/api/activity', async route => {
    const count = pending
    if (++checks === 1) {
      captured()
      await gate
    }
    await route.fulfill({ json: { pending_runs: count } })
  })
  await page.route('**/api/runs', async route => {
    expect(route.request().method()).toBe('POST')
    submissions++
    pending = 1
    await route.fulfill({ status: 202, json: { run_id: id, status: 'queued' } })
  })
  await page.route('**/api/runs/' + id, route => route.fulfill({ json: {
    run_id: id, status: 'running', report_ready: false, mode: 'offline',
    question: 'Local acceptance fixture', plans: [], remaining: null,
  } }))
  await page.route('**/api/runs/' + id + '/events?**', route => route.fulfill({
    contentType: 'text/event-stream', body: 'event: settled\ndata: {}\n\n',
  }))
  await page.goto('/')
  await page.getByLabel('研究问题').fill('Local acceptance fixture')
  const start = button(page, '开始研究')
  await expect(start).toBeEnabled()
  const first = closeState(page)
  await snapshot
  await start.click()
  await expect(button(page, '停止后续调用')).toBeEnabled()
  expect(await canQuit(page)).toBe(true) // The composer is empty and no request is in flight.
  release()
  expect(await first).toBe('active')
  expect(checks).toBe(1)
  expect(await closeState(page)).toBe('active')
  pending = 0
  expect(await closeState(page)).toBe('safe')
  expect(submissions).toBe(1)
})

test('a disconnected engine preserves notes and other drafts for copying without new network attempts', async ({ page }, info) => {
  const path = await newRecord(page, 'RecoverText')
  await page.goto('/')
  await page.getByLabel('研究问题').fill('Recover this question')
  await button(page, '论文库').click()
  await button(page, 'RecoverText').click()
  await page.getByLabel('阅读笔记').fill('Keep these unsaved notes')
  let requests = 0
  page.on('request', request => { if (request.url().includes('/api/')) requests++ })
  await disconnect(page)
  await expect(page.getByRole('heading', { name: '本机服务已断开' })).toBeVisible()
  const notes = page.getByLabel('阅读笔记')
  await expect(notes).toHaveValue('Keep these unsaved notes')
  await expect(notes).not.toBeEditable()
  await expect(page.getByLabel('研究问题')).toHaveValue('Recover this question')
  await notes.focus()
  expect(await notes.evaluate((node: HTMLTextAreaElement) => node.selectionEnd)).toBe('Keep these unsaved notes'.length)
  expect(await closeState(page)).toBe('edits')
  await save(page)
  await disconnect(page)
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await page.screenshot({ path: info.outputPath('recovery.png') })
  expect(requests).toBe(0)
  expect((await (await page.request.get(path)).json()).notes).toBe('')
  await page.request.delete(path)
})

test('recovery never copies an API credential or attempts to save it', async ({ page }) => {
  let writes = 0
  await page.route('**/api/preferences', async route => {
    if (route.request().method() === 'PUT') writes++
    await route.fulfill({ json: {
      provider: 'compatible', base_url: 'https://example.invalid', model: 'test', editable: true,
      has_key: true, arxiv_enabled: true, openalex_enabled: false,
    } })
  })
  await page.goto('/')
  await button(page, '设置').click()
  await page.getByLabel('API Key', { exact: true }).fill('dummy-settings-input')
  await disconnect(page)
  await expect(page.getByText(/未保存的连接设置已清除/)).toBeVisible()
  await expect(page.locator('input,textarea')).toHaveCount(0)
  expect(await page.content()).not.toContain('dummy-settings-input')
  expect(await closeState(page)).toBe('safe')
  expect(writes).toBe(0)
})

test('history search guards stale results, hides an empty next page and remembers filters', async ({ page }, info) => {
  const rows = Array.from({ length: 31 }, (_, index) => ({
    run_id: 'history-' + index, report_ready: true, source: 'library',
    library_count: 2, status: 'partial', model: 'fixture',
    question: '检验训练与推理条件是否可比 · ' + String(index + 1).padStart(2, '0'),
  }))
  let delayed = false
  await page.route('**/api/runs?*', async route => {
    const params = new URL(route.request().url()).searchParams
    expect(params.get('limit')).toBe('31')
    if (params.get('q') === 'older') {
      delayed = true
      await new Promise(resolve => setTimeout(resolve, 550))
      return route.fulfill({ json: [] })
    }
    const size = params.get('q') === 'exactly' ? 30 : 31
    const offset = Number(params.get('offset'))
    const result = params.get('source') === 'online' || params.get('status') === 'failed'
      ? [] : rows.slice(offset, size)
    await route.fulfill({ json: result })
  })
  await page.goto('/')
  await button(page, '研究历史').click()
  const query = page.getByRole('searchbox', { name: '搜索研究问题' })
  const status = page.getByLabel('按研究状态筛选')
  const source = page.getByLabel('按研究来源筛选')
  const list = page.locator('.history-row')
  await expect(list).toHaveCount(30)
  await button(page, '下一页').click()
  await expect(list).toHaveCount(1)
  await expect(list).toContainText('31')
  await expect(button(page, '下一页')).toBeDisabled()
  await source.selectOption('online')
  await expect(page.getByText('暂无匹配的研究记录。')).toBeVisible()
  await source.selectOption('library')
  await status.selectOption('failed')
  await expect(list).toHaveCount(0)
  await status.selectOption('partial')
  await query.fill('older')
  await expect.poll(() => delayed).toBe(true)
  await query.fill('exactly')
  await expect(list).toHaveCount(30)
  await expect(button(page, '下一页')).toHaveCount(0)
  await expect(list.first()).toContainText('2 篇 PDF')
  await page.getByRole('heading', { name: '研究历史' }).click()
  await page.keyboard.press('Control+f')
  await expect(query).toBeFocused()
  await button(page, '设置').click()
  await button(page, '研究历史').click()
  await expect(query).toHaveValue('exactly')
  await expect(status).toHaveValue('partial')
  await expect(source).toHaveValue('library')
  await expect(list).toHaveCount(30)
  await page.screenshot({ path: info.outputPath('history-desktop.png') })
  await page.setViewportSize({ width: 390, height: 820 })
  await page.emulateMedia({ colorScheme: 'dark' })
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({ path: info.outputPath('history-small.png') })
  await button(page, '清除筛选').click()
  await expect(query).toHaveValue('')
  await expect(button(page, '下一页')).toBeVisible()
})

test('rapid PDF reopen keeps the latest page while its progress write is in flight', async ({ page }) => {
  const path = await newRecord(page, 'ReopenProgress')
  await page.setContent('<style>div + div { break-before: page }</style>' +
    Array.from({ length: 7 }, (_, i) => '<div>Page ' + (i + 1) + '</div>').join(''))
  expect((await page.request.post(path + '/pdf', {
    data: await page.pdf(), headers: { 'Content-Type': 'application/pdf' },
  })).ok()).toBe(true)
  expect((await page.request.patch(path, { data: { page: 2 } })).ok()).toBe(true)
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  const writes: number[] = []
  await page.route('**' + path, async route => {
    if (route.request().method() === 'PATCH') {
      const pageNumber = route.request().postDataJSON().page
      writes.push(pageNumber)
      if (pageNumber === 6) await gate
    }
    await route.continue()
  })
  try {
    await open(page, 'ReopenProgress')
    await button(page, '阅读 PDF').click()
    const position = page.getByLabel('阅读页码')
    await expect(position).toHaveText('第 2 / 7 页')
    await page.getByRole('button', { name: /跳至指定页/ }).click()
    await page.getByLabel('目标页码').fill('6')
    await page.getByLabel('目标页码').press('Enter')
    await expect.poll(() => writes).toEqual([6])
    await button(page, '返回列表').click()
    await button(page, '阅读 PDF').click()
    await expect(position).toHaveText('第 6 / 7 页')
    await expect(page.locator('[data-page="6"] canvas')).toBeInViewport()
    release()
    await button(page, '返回列表').click()
    await button(page, '全文研究').click()
    await expect(page.getByLabel('全文关键词')).toBeVisible()
    expect((await (await page.request.get(path)).json()).page).toBe(6)
    expect(writes).toEqual([6])
  } finally {
    release()
    await page.request.delete(path)
  }
})

test('a delayed reading position cannot navigate away from a newly filtered draft', async ({ page }) => {
  const first = await newRecord(page, 'DelayedProgress')
  const second = await newRecord(page, 'FilteredDraft')
  const third = await newRecord(page, 'OldDestination')
  await page.setContent('<p>First</p><p style="break-before:page">Second</p>')
  expect((await page.request.post(first + '/pdf', {
    data: await page.pdf(), headers: { 'Content-Type': 'application/pdf' },
  })).ok()).toBe(true)
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  let waiting = false
  await page.route('**' + first, async route => {
    if (route.request().method() === 'PATCH' && route.request().postDataJSON().page === 2) {
      waiting = true
      await gate
    }
    await route.continue()
  })
  await open(page, 'DelayedProgress')
  await button(page, '阅读 PDF').click()
  await expect(page.locator('[data-page="1"] canvas')).toBeVisible()
  await page.getByLabel('连续阅读 PDF').evaluate(node => { node.scrollTop = node.scrollHeight })
  await expect.poll(() => waiting).toBe(true)
  await button(page, '返回列表').click()
  await button(page, 'OldDestination').click()
  await page.getByLabel('搜索论文').fill('FilteredDraft')
  const title = page.getByLabel('论文标题', { exact: true })
  await expect(title).toHaveValue('FilteredDraft')
  const notes = page.getByLabel('阅读笔记')
  await notes.fill('Keep this observation')
  const saved = page.waitForResponse(r => r.url().endsWith(first) && r.request().method() === 'PATCH')
  release()
  await (await saved).finished()
  await page.evaluate(() => new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))))
  await expect(title).toHaveValue('FilteredDraft')
  await expect(notes).toHaveValue('Keep this observation')
  await save(page)
  await expect(button(page, '保存修改')).toBeDisabled()
  await expect.poll(async () => (await (await page.request.get(second)).json()).notes).toBe('Keep this observation')
  expect((await (await page.request.get(first)).json()).page).toBe(2)
  expect((await (await page.request.get(third)).json()).notes).toBe('')
  for (const path of [first, second, third]) await page.request.delete(path)
})

test('a replaced PDF invalidates stale reading, export and notes without losing text', async ({ page }) => {
  const path = await newRecord(page, 'NotesWithPdf')
  const headers = { 'Content-Type': 'application/pdf' }
  await page.setContent('<p>First edition</p>')
  const first = await page.request.post(path + '/pdf', { data: await page.pdf(), headers })
  expect(first.ok()).toBeTruthy()
  const oldDigest = (await first.json()).pdf_sha256
  await page.setContent('<p>Second edition</p>')
  const second = await page.pdf()
  await open(page, 'NotesWithPdf')
  const link = page.getByRole('link', { name: '导出 PDF' })
  const oldExport = await link.getAttribute('href')
  expect(oldExport).toContain(oldDigest)
  await page.request.delete(path + '/pdf')
  const updated = await page.request.post(path + '/pdf', { data: second, headers })
  expect(updated.ok()).toBeTruthy()
  const nextDigest = (await updated.json()).pdf_sha256
  expect(nextDigest).not.toBe(oldDigest)
  expect((await page.request.get(oldExport!)).status()).toBe(409)
  await button(page, '阅读 PDF').click()
  await expect(page.getByRole('alert')).toContainText('返回论文列表并刷新')
  await button(page, '返回列表').click()
  await page.getByLabel('阅读笔记').fill('Based on page one in the original')
  await save(page)
  await expect(page.getByRole('region', { name: '核对修改' })).toContainText('原 PDF 已更换')
  expect((await (await page.request.get(path)).json()).notes).toBe('')
  await expect(link).toHaveAttribute('href', new RegExp(nextDigest))
  await button(page, '保留我的修改').click()
  await save(page)
  await expect.poll(() => canQuit(page)).toBe(true)
  expect((await (await page.request.get(path)).json()).notes).toContain('original')
  await page.request.delete(path)
})

test('reimporting the active PDF cannot roll back a newer note on navigation', async ({ page }) => {
  const path = await newRecord(page, 'DuplicateImport')
  await page.setContent('<p>One shared file for a duplicate import</p>')
  const data = await page.pdf()
  const headers = { 'Content-Type': 'application/pdf' }
  expect((await page.request.post(path + '/pdf', { data, headers })).ok()).toBe(true)
  await open(page, 'DuplicateImport')
  const newer = 'Saved in the other window'
  expect((await page.request.patch(path, { data: { notes: newer } })).ok()).toBe(true)
  let writes = 0
  page.on('request', request => {
    if (request.method() === 'PATCH' && request.url().endsWith(path)) writes++
  })
  await page.locator('input[type=file][aria-label="导入 PDF"]').setInputFiles({
    name: 'copy.pdf', mimeType: 'application/pdf', buffer: data,
  })
  await expect(page.getByLabel('阅读笔记')).toHaveValue(newer)
  await expect.poll(() => canQuit(page)).toBe(true)
  await button(page, '设置').click()
  await expect(page.getByRole('heading', { name: '设置', exact: true })).toBeVisible()
  expect(writes).toBe(0)
  expect((await (await page.request.get(path)).json()).notes).toBe(newer)
  await page.request.delete(path)
})

test('full text drafts survive switching views but never silently bind to changed files', async ({ page }) => {
  const path = await newRecord(page, 'DraftWithPdf')
  await page.setContent('<p>Original file for the draft</p>')
  const attached = await page.request.post(path + '/pdf', {
    data: await page.pdf(), headers: { 'Content-Type': 'application/pdf' },
  })
  expect(attached.ok()).toBeTruthy()
  await open(page, 'DraftWithPdf')
  await button(page, '全文研究').click()
  const field = page.getByLabel('研究问题', { exact: true })
  await field.fill('Only with these specific documents')
  await button(page, '设置').click()
  expect(await canQuit(page)).toBe(false)
  const resume = async () => {
    await button(page, '论文库').click()
    await button(page, '全文研究').click()
    await expect(field).toHaveValue('Only with these specific documents')
  }
  await resume()
  await expect(button(page, '取消选择 DraftWithPdf')).toBeVisible()
  await button(page, '研究历史').click()
  await page.request.delete(path)
  await resume()
  await expect(page.getByText(/问题已保留，请重新选择论文/)).toBeVisible()
  await expect(page.getByText(/已选 0 篇/)).toBeVisible()
  await button(page, '清空问题').click()
  await expect.poll(() => canQuit(page)).toBe(true)
})
