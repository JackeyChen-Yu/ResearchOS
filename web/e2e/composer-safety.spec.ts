import { expect, test, type Page } from '@playwright/test'

const topic = {
  run_id: 'test-topic', question: '研究样本', mode: 'live', topic_study: true, status: 'partial',
  topic_options: { max_tools: 10, max_rounds: 3, max_model_calls: 7, report_language: 'zh', require_approval: false },
  paper_sources: ['search_arxiv'], tasks: {}, plans: [], report_ready: false, remaining: null,
}
const paper = {
  id: 'b'.repeat(32), title: '标题草稿测试', authors: [], abstract: '', tags: [], notes: '原始笔记',
  status: 'unread', has_pdf: true, pdf_sha256: 'a'.repeat(64), pdf_bytes: 70, page: 1, added_at: '2024-03-01', updated_at: '2024-03-01',
}
const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })

async function setup(page: Page, maxModels = 8) {
  await page.setViewportSize({ width: 360, height: 720 })
  const writes: string[] = []
  await page.route('**/api/**', route => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (request.method() !== 'GET') writes.push(path)
    if (path === '/api/config') return route.fulfill({ json: {
      mode: 'live', default_tools: 12, max_tools: 18, default_rounds: 4,
      max_rounds: 3, round_limit: 6, max_model_calls: maxModels,
    } })
    if (path === '/api/preferences') return route.fulfill({ json: {
      provider: 'compatible', base_url: 'https://example.invalid', model: 'fixture',
      has_key: true, arxiv_enabled: true, openalex_enabled: false, editable: true,
    } })
    if (path === '/api/runs' && request.method() === 'POST') {
      expect(request.postDataJSON().paper_study).toBeUndefined()
      expect(request.postDataJSON().library_ids).toBeUndefined()
      return route.fulfill({ status: 202, json: { run_id: topic.run_id } })
    }
    if (path === '/api/runs') return route.fulfill({ json: [topic] })
    if (path === '/api/runs/test-topic') return route.fulfill({ json: topic })
    if (path.endsWith('/events')) return route.fulfill({ status: 204 })
    if (path === '/api/library') return route.fulfill({ json: [paper] })
    if (path === '/api/library/' + paper.id) return route.fulfill({ status: 503, json: { detail: '保存失败，请重试' } })
    return route.fulfill({ status: 404 })
  })
  await page.goto('/')
  await expect(page.getByText('fixture', { exact: true })).toBeVisible()
  return writes
}

test('a library selection survives switching tabs and never leaks into an unrelated report', async ({ page }) => {
  const writes = await setup(page)
  const study = button(page, '指定论文全文研究')
  await study.click()
  await button(page, '从论文库选择').click()
  await page.getByRole('checkbox', { name: paper.title }).check()
  await button(page, '确认选择').click()
  await button(page, '设置').click()
  await button(page, '新建研究').click()
  await expect(button(page, '移除 ' + paper.title)).toBeVisible()
  await button(page, '研究报告').click()
  await page.getByLabel('研究问题').fill(topic.question)
  await button(page, '开始研究').click()
  await expect(button(page, '沿用条件新建')).toBeDisabled()
  await expect(page.getByText(/请到「新建研究」查看已选论文/)).toBeVisible()
  await button(page, '新建研究').click()
  await page.getByLabel('研究问题').fill('保留新问题')
  await study.click()
  await button(page, '移除 ' + paper.title).click()
  await expect(page.getByLabel('研究问题')).toHaveValue('保留新问题')
  await expect(button(page, '开始研究')).toBeDisabled()
  expect(writes).toEqual(['/api/runs'])
})

test('a service below the live minimum gives a visible reason without an impossible input range', async ({ page }) => {
  const writes = await setup(page, 3)
  await page.getByLabel('研究问题').fill('预算不足')
  const start = button(page, '开始研究')
  await expect(start).toBeDisabled()
  await expect(start).toHaveAccessibleDescription(/3 次模型请求.*至少需要 4 次/)
  await page.getByText('高级选项', { exact: true }).click()
  const limit = page.getByLabel('模型请求上限')
  await expect(limit).toBeDisabled()
  await expect(limit).toHaveAttribute('max', '3')
  await expect(limit).toHaveAttribute('min', '3')
  expect(writes).toEqual([])
})

test('collapsed invalid budget and publication controls can be found and corrected', async ({ page }) => {
  const writes = await setup(page)
  const advanced = page.getByText('高级选项', { exact: true })
  const fix = button(page, '修改高级选项')
  await page.getByLabel('研究问题').fill('可修改的限制')
  await advanced.click()
  for (const [name, bad, good] of [['模型请求上限', '9', '8'], ['总轮次', '7', '6'], ['检索上限', '0', '1']]) {
    const field = page.getByLabel(name, { exact: true })
    await field.fill(bad)
    await advanced.click()
    await expect(button(page, '开始研究')).toBeDisabled()
    await fix.click()
    await expect(field).toBeFocused()
    await field.fill(good)
    await expect(button(page, '开始研究')).toBeEnabled()
  }
  await page.getByLabel('起始日期').fill('2025-06-01')
  await page.getByLabel('结束日期').fill('2025-05-01')
  await advanced.click()
  await fix.click()
  await expect(page.getByLabel('结束日期')).toBeFocused()
  await page.getByLabel('结束日期').fill('2025-06-01')
  await expect(button(page, '开始研究')).toBeEnabled()
  expect(writes).toEqual([])
})

test('leaving a narrow paper editor locates invalid titles and failed saves without losing notes', async ({ page }) => {
  const writes = await setup(page)
  await button(page, '论文库').click()
  const title = page.getByLabel('论文标题', { exact: true })
  const notes = page.getByLabel('阅读笔记', { exact: true })
  await notes.fill('修改保留')
  await title.fill('  ')
  await button(page, '新建研究').click()
  await expect(title).toBeFocused()
  await expect(title).toHaveAccessibleDescription(/请填写论文标题/)
  await expect(page.getByRole('alert')).toBeInViewport()
  await expect(notes).toHaveValue('修改保留')
  expect(writes).toEqual([])
  await title.fill('修订标题')
  await button(page, '设置').click()
  await expect(page.getByRole('alert')).toBeFocused()
  await expect(page.getByRole('alert')).toBeInViewport()
  await expect(notes).toHaveValue('修改保留')
  await button(page, '撤销修改').click()
  await expect(notes).toHaveValue('原始笔记')
  await button(page, '新建研究').click()
  await expect(page.getByLabel('研究问题')).toBeVisible()
  expect(writes).toEqual(['/api/library/' + paper.id])
})

test('all three composer modes stay compact without changing advanced limits', async ({ page }) => {
  const writes = await setup(page)
  const question = page.getByLabel('研究问题', { exact: true })
  await expect(button(page, '开始研究')).toBeDisabled()
  await question.fill('论文中的实验如何设计？')
  for (const mode of ['研究报告', '论文检索', '指定论文全文研究']) {
    await button(page, mode).click()
    await expect(page.locator('#composer-cost, #topic-scope')).toHaveCount(0)
    await expect(page.locator('.composer')).not.toContainText(/可能产生费用|允许自动补检|Token 估算上限|接收问题|接收检索词|不下载 PDF/)
    await expect(page.getByLabel('模型请求上限')).toHaveValue('8')
  }
  await expect(page.getByLabel('论文来源')).toHaveCount(0)
  await expect(page.getByLabel('允许获取缺失的开放 PDF')).toHaveCount(0)
  await button(page, 'fixture').click()
  await expect(page.getByLabel('默认模型')).toHaveValue('fixture')
  await button(page, '新建研究').click()
  await expect(question).toHaveValue('论文中的实验如何设计？')
  expect(writes).toEqual([])
})
