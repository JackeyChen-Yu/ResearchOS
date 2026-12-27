import { expect, test, type Page } from '@playwright/test'

const question = '比较方法甲和方法乙。请检查实验条件是否一致，并说明有依据的结论。'
const profile = {
  provider: 'deepseek', base_url: 'https://api.deepseek.com', model: 'fixture-model',
  has_key: true, arxiv_enabled: true, openalex_enabled: false, has_openalex_key: false,
  legacy_available: false, editable: true, storage_error: null,
}

async function researchFixture(page: Page, approve = false) {
  await page.route('**/api/preferences', route => route.fulfill({ json: profile }))
  await page.route('**/api/runs', async route => {
    const request = route.request()
    if (request.method() !== 'POST') return route.continue()
    const body = request.postDataJSON()
    expect(body.mode).toBe('live')
    expect(body.max_rounds).toBe(4)
    expect(body.max_tools).toBe(12)
    expect(body.max_model_calls).toBe(24)
    expect(body.allow_external).toBe(true)
    expect(body.paper_sources).toBeUndefined()
    await route.fulfill({
      response: await route.fetch({ postData: { ...body, mode: 'offline', require_approval: approve } }),
    })
  })
}

test('first launch opens settings, saves a masked key and reads models', async ({ page }) => {
  await page.route('**/api/preferences', async route => {
    if (route.request().method() === 'PUT') {
      const update = route.request().postDataJSON()
      if (!update.model) expect(update.api_key).toBe('fixture-secret')
      else expect(update.model).toBe(profile.model)
      return route.fulfill({ json: {
        ...profile, model: update.model, arxiv_enabled: update.arxiv_enabled, openalex_enabled: update.openalex_enabled,
      } })
    }
    await route.fulfill({ json: { ...profile, model: '', has_key: false } })
  })
  await page.route('**/api/preferences/check/models', route => route.fulfill({
    json: { message: '模型接口已连接', models: [profile.model] },
  }))
  let checks = 0
  await page.route('**/api/preferences/check/research', route => route.fulfill(++checks === 1 ? {
    status: 422,
    json: { detail: '模型已连接，但这次结构化输出为空，可以重新验证' },
  } : {
    json: { message: '模型已通过结构化响应检查' },
  }))
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '设置', exact: true })).toBeVisible()
  const model = page.getByLabel('默认模型')
  await expect(model).toHaveValue('')
  await page.getByLabel('API Key', { exact: true }).fill('fixture-secret')
  await page.getByRole('button', { name: '保存设置' }).click()
  await expect(page.getByLabel('API Key', { exact: true })).toHaveValue('')
  await page.getByRole('button', { name: '测试连接并读取模型' }).click()
  await expect(page.getByText('模型接口已连接')).toBeVisible()
  await expect(page.getByRole('button', { name: '验证模型输出' })).toBeDisabled()
  await expect(page.locator('#provider-models option')).toHaveAttribute('value', profile.model)
  await model.fill(profile.model)
  await page.getByRole('button', { name: '保存设置' }).click()
  await page.getByRole('button', { name: '测试连接并读取模型' }).click()
  await page.getByRole('button', { name: '验证模型输出' }).click()
  await expect(page.getByRole('alert')).toContainText('结构化输出为空')
  await expect(page.getByText('模型接口已连接')).toBeVisible()
  await page.getByRole('button', { name: '验证模型输出' }).click()
  await expect(page.getByText('模型已通过结构化响应检查')).toBeVisible()
  await page.getByLabel('启用 arXiv').uncheck()
  await expect(page.getByRole('button', { name: '保存设置' })).toBeDisabled()
  await page.getByLabel('启用 OpenAlex').check()
  await page.getByRole('button', { name: '保存设置' }).click()
  await expect(page.getByText('设置已保存')).toBeVisible()
  await expect(page.getByLabel('启用 arXiv')).not.toBeChecked()
  await expect(page.getByLabel('启用 OpenAlex')).toBeChecked()
})

test('paper research opens the report and exports a cited result', async ({ page }, info) => {
  await researchFixture(page)
  await page.setViewportSize({ width: 1440, height: 960 })
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '新建研究' })).toBeVisible()
  await expect(page.getByText('资料范围', { exact: true })).toHaveCount(0)
  await expect(page.getByText(/开始研究后，模型服务会接收/)).toHaveCount(0)
  await expect(page.getByText('离线语料', { exact: true })).toHaveCount(0)
  await expect(page.getByText('两种任务均用模型规划检索并分析论文。', { exact: true })).toHaveCount(0)
  await page.getByLabel('研究问题').fill(question)
  await page.getByRole('button', { name: '论文检索' }).click()
  await expect(page.getByRole('button', { name: '论文检索' })).toHaveAttribute('aria-pressed', 'true')
  await page.getByRole('button', { name: '开始研究' }).click()
  await expect(page.getByRole('button', { name: '打开报告' })).toBeVisible()
  await page.getByRole('button', { name: '打开报告' }).click()
  await expect(page.getByRole('heading', { name: '离线研究报告' })).toBeVisible()
  await expect(page.getByRole('table', { name: '跨论文对比' })).toHaveCount(0)
  await page.getByRole('button', { name: '查看引用 1', exact: true }).first().click()
  const dialog = page.getByRole('dialog', { name: '引用证据' })
  await expect(dialog.getByText('原文可定位')).toBeVisible()
  await page.screenshot({ path: info.outputPath('desktop-evidence.png'), fullPage: true })
  await page.keyboard.press('Escape')
  await expect(dialog).not.toBeVisible()
  const download = page.waitForEvent('download')
  await page.getByRole('link', { name: 'Markdown' }).click()
  const exported = await download
  expect(exported.suggestedFilename()).toMatch(/researchos-.*\.md$/)
  expect(await exported.failure()).toBeNull()
})

test('real history filters open the corresponding report and recover an unsent question', async ({ page }) => {
  await researchFixture(page)
  await page.goto('/')
  const subject = 'historydraft54'
  await page.getByLabel('研究问题').fill(question + ' ' + subject)
  await page.getByRole('button', { name: '开始研究' }).click()
  await expect(page.getByRole('button', { name: '打开报告', exact: true })).toBeVisible()
  const history = () => page.getByRole('navigation', { name: '主导航' }).getByText('研究历史').click()
  await history()
  await page.getByLabel('按研究来源筛选').selectOption('offline')
  const query = page.getByRole('searchbox', { name: '搜索研究问题' })
  await query.fill(subject.toUpperCase())
  const row = page.locator('.history-row')
  await expect(row).toHaveCount(1)
  await expect(row).toContainText(subject)
  const direct = async () => {
    await row.getByRole('button', { name: '直接打开报告' }).click()
    await expect(page.getByRole('heading', { name: '离线研究报告' })).toBeVisible()
    await page.getByRole('button', { name: '追问报告' }).click()
  }
  await direct()
  const field = page.getByLabel('追问内容')
  const limit = page.getByLabel('对话上下文')
  await limit.selectOption('0')
  await field.fill('This followup stays in this window only')
  await history()
  await expect(row).toContainText('追问草稿')
  await expect(query).toHaveValue(subject.toUpperCase())
  await direct()
  await expect(field).toHaveValue('This followup stays in this window only')
  await expect(limit).toHaveValue('0')
  await field.fill('')
  await history()
  await expect(row).toHaveCount(1)
  await expect(row).not.toContainText('追问草稿')
})

test('a paper from a report opens in the library and can be found by author', async ({ page }) => {
  await researchFixture(page)
  const title = '合成论文 · 来源收藏'
  // The offline corpus only contains local documents. Substitute one paper and its saved record.
  let run = ''
  await page.route('**/api/runs/*/report', async route => {
    const response = await route.fetch()
    run = new URL(route.request().url()).pathname.split('/')[3]
    const data = await response.json()
    Object.assign(data.references[0].source, { source_id: 'paper-1', title, source_type: 'paper' })
    await route.fulfill({ json: data })
  })
  const saved = {
    id: 'saved-1', title, authors: ['王晓明', 'Alex Lee'], tags: [], notes: '', page: 1,
    arxiv_id: '2401.00001', status: 'unread', has_pdf: false, pdf_bytes: 0,
  }
  await page.route('**/api/library', async route => {
    if (route.request().method() === 'POST') {
      expect(route.request().postDataJSON()).toEqual({ run_id: run, source_id: 'paper-1' })
      return route.fulfill({ json: saved })
    }
    await route.fulfill({ json: [saved] })
  })
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await page.goto('/')
  await page.getByLabel('研究问题').fill(question)
  await button('开始研究').click()
  await button('打开报告').click()
  await button('加入论文库').click()
  await button('在论文库中打开').click()
  await expect(page.getByLabel('论文标题', { exact: true })).toHaveValue(title)
  const search = page.getByLabel('搜索论文')
  await search.fill('unknown')
  await expect(button(title)).toHaveCount(0)
  await search.fill('王晓明 lee')
  await expect(button(title)).toBeVisible()
  await button('返回报告').click()
  await expect(page.getByRole('heading', { name: '离线研究报告' })).toBeVisible()
})

async function openConversation(page: Page) {
  await page.getByRole('button', { name: '打开报告' }).click()
  await page.getByRole('button', { name: '追问报告' }).click()
  await expect(page.getByLabel('追问内容')).toBeVisible()
}

test('follow-ups retain evidence, selection and pins across report visits', async ({ page }, info) => {
  await researchFixture(page)
  await page.setViewportSize({ width: 1360, height: 960 })
  await page.goto('/')
  await page.getByLabel('研究问题').fill(question)
  await page.getByRole('button', { name: '开始研究' }).click()
  await openConversation(page)
  const draft = page.getByLabel('追问内容')
  const turns = page.getByRole('list', { name: '对话记录' }).getByRole('listitem')
  await draft.fill('方法甲和方法乙的对比结论是什么？')
  await draft.press('Control+Enter')
  await expect(turns).toHaveCount(1)
  await expect(turns.first()).toContainText('5 个百分点')
  await turns.first().getByRole('button', { name: '固定第 1 轮' }).click()
  await expect(page.getByRole('button', { name: '取消固定第 1 轮' })).toBeVisible()
  await page.getByLabel('对话上下文').selectOption('3')
  await draft.fill('支持这个结论的原始证据有哪些？')
  await page.getByRole('button', { name: '发送追问' }).click()
  await expect(turns).toHaveCount(2)
  await expect(turns.last()).toContainText('参考 1 轮')
  await expect(turns.last().getByRole('button', { name: /查看追问引用/ })).toHaveCount(2)
  await turns.last().getByRole('button', { name: '查看追问引用 1' }).click()
  await expect(page.getByRole('dialog', { name: '引用证据' })).toContainText('原文可定位')
  await page.keyboard.press('Escape')
  await page.getByLabel('追问内容').focus()
  await page.getByRole('region', { name: '研究报告' }).scrollIntoViewIfNeeded()
  await page.getByRole('region', { name: '报告对话' }).screenshot({ path: info.outputPath('conversation.png') })
  await page.reload()
  await openConversation(page)
  await expect(turns).toHaveCount(2)
  await expect(page.getByRole('button', { name: '取消固定第 1 轮' })).toBeVisible()
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByLabel('对话上下文').selectOption('0')
  await expect(page.getByText('本次不使用任何历史对话，包括固定轮。')).toBeVisible()
  await draft.fill('研究有哪些局限？')
  await page.getByRole('button', { name: '发送追问' }).click()
  await expect(turns).toHaveCount(3)
  await expect(turns.last()).toContainText('仅参考报告')
  await expect(page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).resolves.toBe(true)
  await page.screenshot({ path: info.outputPath('conversation-mobile.png'), fullPage: true })
  await page.getByRole('button', { name: '清空对话' }).click()
  const dialog = page.getByRole('dialog', { name: '清空本报告的对话？' })
  await dialog.getByRole('button', { name: '取消' }).click()
  await expect(turns).toHaveCount(3)
  await page.getByRole('button', { name: '清空对话' }).click()
  await dialog.getByRole('button', { name: '确认清空' }).click()
  await expect(turns).toHaveCount(0)
  await expect(page.getByRole('heading', { name: '离线研究报告' })).toBeVisible()
})

test('live follow-ups submit directly and keep the draft after conflicts', async ({ page }) => {
  await researchFixture(page)
  await page.route('**/api/runs/*/report', async route => {
    const response = await route.fetch()
    await route.fulfill({ json: { ...await response.json(), mode: 'live' } })
  })
  let requests = 0
  await page.route('**/api/runs/*/conversation', async route => {
    if (route.request().method() === 'GET') {
      return route.fulfill({ json: { revision: String(requests), turns: [], pinned_turn: null } })
    }
    const body = route.request().postDataJSON()
    expect(body.allow_external).toBe(true)
    expect(body.revision).toBe(String(requests))
    if (++requests === 1) return route.fulfill({ status: 409, json: { detail: '对话已更新' } })
    await route.fulfill({ json: { revision: '2', pinned_turn: null, turns: [{
      question: body.question, answer: '有待复现', model: 'fixture', citations: [], context_turns: 0,
    }] } })
  })
  await page.goto('/')
  await page.getByLabel('研究问题').fill(question)
  await page.getByRole('button', { name: '开始研究' }).click()
  await openConversation(page)
  const send = page.getByRole('button', { name: '发送追问' })
  await page.getByLabel('追问内容').fill('能复现吗？')
  await expect(send).toBeEnabled()
  await expect(page.getByRole('checkbox', { name: /允许发送/ })).toHaveCount(0)
  await send.click()
  await expect(page.getByRole('alert')).toContainText('对话已更新')
  await expect(page.getByLabel('追问内容')).toHaveValue('能复现吗？')
  expect(requests).toBe(1)
  await send.click()
  await expect(page.getByText('有待复现')).toBeVisible()
  await expect(page.getByLabel('追问内容')).toHaveValue('')
  expect(requests).toBe(2)
})

test('approval and stop remain available in the research detail', async ({ page }) => {
  await researchFixture(page, true)
  await page.goto('/')
  await page.getByLabel('研究问题').fill(question)
  await page.getByRole('button', { name: '开始研究' }).click()
  await page.getByRole('button', { name: '拒绝补检' }).click()
  await expect(page.getByText('停止原因 · 已拒绝补检')).toBeVisible()
  await page.getByRole('button', { name: '新建研究' }).click()
  await page.getByLabel('研究问题').fill(question)
  await page.getByRole('button', { name: '开始研究' }).click()
  await expect(page.getByRole('button', { name: '批准补检' })).toBeVisible()
  await page.getByRole('button', { name: '停止后续调用' }).click()
  await page.getByRole('button', { name: '恢复运行' }).click()
  await expect(page.getByText('停止原因 · 已取消')).toBeVisible()
})

test('small dark window can navigate settings and searchable history', async ({ page }, info) => {
  await researchFixture(page)
  await page.emulateMedia({ colorScheme: 'dark' })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/')
  await page.getByLabel('研究问题').fill(question)
  await expect(page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).resolves.toBe(true)
  await page.screenshot({ path: info.outputPath('desktop-workbench-dark.png'), fullPage: true })
  await page.getByRole('button', { name: '研究历史' }).click()
  await page.getByRole('searchbox', { name: '搜索研究问题' }).fill('不存在的关键词')
  await expect(page.getByText('暂无匹配的研究记录。')).toBeVisible()
  await page.getByRole('button', { name: '设置', exact: true }).click()
  await expect(page.getByRole('heading', { name: '模型连接' })).toBeVisible()
})

test('history deletion requires confirmation and removes the selected run', async ({ page }) => {
  await researchFixture(page)
  await page.goto('/')
  const uniqueQuestion = question + ' 删除检验'
  await page.getByLabel('研究问题').fill(uniqueQuestion)
  await page.getByRole('button', { name: '开始研究' }).click()
  await expect(page.getByRole('button', { name: '打开报告' })).toBeVisible()
  await page.getByRole('main').getByRole('button', { name: '研究历史' }).click()
  await page.getByRole('searchbox', { name: '搜索研究问题' }).fill('删除检验')
  const row = page.locator('.history-row').filter({ hasText: uniqueQuestion })
  await row.getByRole('button', { name: '删除记录' }).click()
  const dialog = page.getByRole('dialog', { name: '删除这条研究记录？' })
  await dialog.getByRole('button', { name: '取消' }).click()
  await expect(row).toBeVisible()
  await row.getByRole('button', { name: '删除记录' }).click()
  await dialog.getByRole('button', { name: '确认删除' }).click()
  await expect(dialog).not.toBeVisible()
  await expect(row).toHaveCount(0)
})
