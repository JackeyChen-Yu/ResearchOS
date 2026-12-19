import { expect, test, type Page } from '@playwright/test'

const question = '比较方法甲和方法乙。请检查实验条件是否一致，并说明有依据的结论。'
const profile = {
  provider: 'deepseek', base_url: 'https://api.deepseek.com', model: 'deepseek-flash',
  has_key: true, openalex_enabled: false, has_openalex_key: false,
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
    await route.fulfill({
      response: await route.fetch({ postData: { ...body, mode: 'offline', require_approval: approve } }),
    })
  })
}

test('first launch opens settings, saves a masked key and reads models', async ({ page }) => {
  await page.route('**/api/preferences', async route => {
    if (route.request().method() === 'PUT') {
      expect(route.request().postDataJSON().api_key).toBe('fixture-secret')
      return route.fulfill({ json: profile })
    }
    await route.fulfill({ json: { ...profile, has_key: false } })
  })
  await page.route('**/api/preferences/check/models', route => route.fulfill({
    json: { message: '模型接口已连接', models: ['deepseek-flash'] },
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
  await page.getByLabel('API Key', { exact: true }).fill('fixture-secret')
  await page.getByRole('button', { name: '保存设置' }).click()
  await expect(page.getByLabel('API Key', { exact: true })).toHaveValue('')
  await page.getByRole('button', { name: '测试连接并读取模型' }).click()
  await expect(page.getByText('模型接口已连接')).toBeVisible()
  await page.getByRole('button', { name: '验证模型输出' }).click()
  await expect(page.getByRole('alert')).toContainText('结构化输出为空')
  await expect(page.getByText('模型接口已连接')).toBeVisible()
  await page.getByRole('button', { name: '验证模型输出' }).click()
  await expect(page.getByText('模型已通过结构化响应检查')).toBeVisible()
})

test('paper research opens the report and exports a cited result', async ({ page }, info) => {
  await researchFixture(page)
  await page.setViewportSize({ width: 1440, height: 960 })
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '新建研究' })).toBeVisible()
  await expect(page.getByText('离线语料', { exact: true })).toHaveCount(0)
  await page.getByLabel('研究问题').fill(question)
  await page.getByRole('button', { name: '论文检索' }).click()
  await expect(page.getByRole('button', { name: '论文检索' })).toHaveAttribute('aria-pressed', 'true')
  await page.getByRole('button', { name: '开始研究' }).click()
  await expect(page.getByRole('button', { name: '打开报告' })).toBeVisible()
  await page.getByRole('button', { name: '打开报告' }).click()
  await expect(page.getByRole('heading', { name: '离线研究报告' })).toBeVisible()
  await page.getByRole('button', { name: '查看引用 1', exact: true }).first().click()
  const dialog = page.getByRole('dialog', { name: '引用证据' })
  await expect(dialog.getByText('原文可定位')).toBeVisible()
  await page.screenshot({ path: info.outputPath('desktop-evidence.png'), fullPage: true })
  await page.keyboard.press('Escape')
  await expect(dialog).not.toBeVisible()
  const download = page.waitForEvent('download')
  await page.getByRole('link', { name: 'Markdown' }).click()
  expect((await download).suggestedFilename()).toMatch(/researchos-.*\.md$/)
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
