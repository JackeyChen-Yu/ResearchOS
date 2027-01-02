import { expect, test, type Page } from '@playwright/test'

async function compose(page: Page, question: string) {
  await page.route('**/api/preferences', route => route.fulfill({ json: {
    provider: 'compatible', model: 'fixture', has_key: true, arxiv_enabled: true,
    openalex_enabled: false, has_openalex_key: false, legacy_available: false,
    editable: true, storage_error: null, revision: 'a'.repeat(32),
  } }))
  await page.goto('/')
  await page.getByLabel('研究问题').fill(question)
  await expect(page.getByRole('button', { name: '开始研究' })).toBeEnabled()
}

test('lost response survives refresh and opens the sole locally queued job with just a GET', async ({ page }) => {
  const question = 'receipt-refresh-055 这项研究已提交吗？'
  const keys: string[] = []
  let accepted = ''
  await page.route('**/api/runs', async route => {
    const request = route.request()
    if (request.method() !== 'POST') return route.continue()
    keys.push(request.headers()['x-researchos-submission'])
    // Queue a local graph with no model, then deliberately discard the 202.
    const response = await route.fetch({ postData: { ...request.postDataJSON(), mode: 'offline' } })
    expect(response.status()).toBe(202)
    accepted = (await response.json()).run_id
    await route.abort('connectionreset')
  })
  await compose(page, question)
  const start = page.getByRole('button', { name: '开始研究' })
  await start.click()
  const notice = page.getByRole('region', { name: '研究提交结果' })
  await expect(notice).toContainText('任务可能已创建')
  await expect(start).toBeDisabled()
  await expect(page.getByLabel('研究问题')).toHaveValue(question)
  expect(keys[0]).toMatch(/^[a-f0-9]{32}$/)
  const storage = await page.evaluate(() => JSON.stringify(sessionStorage))
  expect(storage).not.toContain(question)
  expect(storage).toContain(keys[0])
  await page.reload()
  await expect(notice).toBeVisible()
  const verify = page.waitForRequest('**/api/submission')
  await notice.getByText('查询提交结果').click()
  const req = await verify
  expect(req.method()).toBe('GET')
  expect(req.headers()['x-researchos-submission']).toBe(keys[0])
  await notice.getByText('打开已创建的研究').click()
  await expect(notice).toBeHidden()
  await expect(page.getByRole('heading', { name: question })).toBeVisible()
  expect(await page.evaluate(() => sessionStorage.getItem('researchos.run'))).toBe(accepted)
  expect(await page.evaluate(() => sessionStorage.getItem('researchos.submission'))).toBeNull()
  expect(keys).toHaveLength(1)
})

test('an ambiguous 500 keeps drafts and requires explicit acknowledgement without resubmitting', async ({ page }) => {
  const question = '保留这次提交的问题，并等待我核对。'
  let posts = 0
  await page.route('**/api/runs', async route => {
    if (route.request().method() !== 'POST') return route.continue()
    posts++
    await route.fulfill({ status: 500, body: 'failed after dispatch' })
  })
  await page.setViewportSize({ width: 420, height: 740 })
  await compose(page, question)
  const start = page.getByRole('button', { name: '开始研究' })
  await start.click()
  const notice = page.getByRole('region', { name: '研究提交结果' })
  await notice.getByText('查询提交结果').click()
  await expect(notice).toContainText('暂时查不到回执')
  await expect(start).toBeDisabled()
  expect(await notice.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  await notice.getByRole('button', { name: '解除提交限制', exact: true }).click()
  await page.keyboard.press('Escape')
  await expect(start).toBeDisabled()
  await notice.getByRole('button', { name: '解除提交限制', exact: true }).click()
  await page.getByRole('button', { name: '已核对，解除限制' }).click()
  await expect(start).toBeEnabled()
  await expect(page.getByLabel('研究问题')).toHaveValue(question)
  expect(posts).toBe(1)
})

test('history retries only one unfinished deletion after confirmation', async ({ page }) => {
  const id = '1ff4fc11-1ed1-42ae-9555-990182605e03'
  let attempts = 0
  await page.route('**/api/pending-deletions', route => route.fulfill({ json: attempts >= 2 ? [] : [id] }))
  await page.route('**/api/pending-deletions/*', async route => {
    expect(route.request().url()).toMatch(new RegExp('/' + id + '$'))
    expect(route.request().method()).toBe('DELETE')
    attempts++
    if (attempts === 1) return route.fulfill({ status: 500, json: { detail: '文件仍被占用' } })
    await route.fulfill({ status: 204 })
  })
  await page.goto('/')
  await page.getByRole('navigation', { name: '主导航' }).getByText('研究历史').click()
  const notice = page.getByRole('region', { name: '待清理文件' })
  await expect(notice).toContainText(id)
  await notice.getByText('重试清理').click()
  const dialog = page.getByRole('dialog', { name: '永久清理剩余文件？' })
  await dialog.getByText('取消').click()
  expect(attempts).toBe(0)
  await notice.getByText('重试清理').click()
  await dialog.getByText('确认清理').click()
  await expect(dialog.getByRole('alert')).toHaveText('文件仍被占用')
  await dialog.getByText('确认清理').click()
  await expect(notice).toBeHidden()
  expect(attempts).toBe(2)
})
