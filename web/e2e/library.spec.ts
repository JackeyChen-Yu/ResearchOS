import { test, expect, type Page } from '@playwright/test'

async function openLibrary(page: Page) {
  await page.goto('/')
  await page.getByRole('button', { name: '论文库' }).click()
  await expect(page.getByRole('button', { name: '添加论文' })).toBeEnabled()
}

test('local reading, selection, scoped explanation, progress, export and removal', async ({ page }) => {
  // Chromium prints a real two-page PDF. No remote fixture, PDF service or model is used.
  await page.setContent('<h1>ResearchOS fixture</h1><p style="break-before: page">Secondpage evidence</p>')
  const file = await page.pdf()
  await page.setViewportSize({ width: 1380, height: 920 })
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  const input = (name: string) => page.getByLabel(name, { exact: true })
  const reader = page.getByTestId('pdf-reader')
  let explains = 0
  await page.route('**/api/library/*/explain', async route => {
    const data = route.request().postDataJSON()
    expect(data.allow_external).toBe(true)
    expect(data.page).toBe(2)
    expect(data.text).toBe('Secondpage')
    explains++
    await route.fulfill({ json: { model: 'fixture', answer: '解读结果示例' } })
  })
  await openLibrary(page)
  await input('导入 PDF').setInputFiles({ name: '测试论文.pdf', mimeType: 'application/pdf', buffer: file })
  await expect(input('论文标题')).toHaveValue('测试论文')
  await page.getByText('添加作者', { exact: true }).click()
  await input('作者（每行一位）').fill('李明\nLee, Alex')
  await input('标签').fill('样本, 跨页')
  await expect(button('导出清单')).toBeDisabled()
  await expect(button('导出笔记')).toBeDisabled()
  await input('阅读状态').selectOption('reading')
  await button('保存修改').click()
  await expect(button('保存修改')).toBeDisabled()
  await button('阅读 PDF').click()
  const stage = reader.getByLabel('连续阅读 PDF')
  const position = reader.getByLabel('阅读页码')
  const fit = button('适合宽度')
  await expect(reader.locator('[data-page="1"] canvas')).toBeVisible()
  await expect(reader.locator('[data-page="1"] .textLayer')).toContainText('ResearchOS')
  await expect(button('下一页')).toHaveCount(0)
  await stage.hover()
  await page.mouse.wheel(0, 2000)
  await expect(position).toHaveText('第 2 / 2 页')
  await stage.evaluate(element => { element.scrollTop = 0 })
  await expect(position).toHaveText('第 1 / 2 页')
  await stage.evaluate(element => {
    element.dispatchEvent(new Event('gesturestart', { cancelable: true }))
    element.dispatchEvent(Object.assign(new Event('gesturechange', { cancelable: true }), { scale: 1.5 }))
    element.dispatchEvent(new Event('gestureend', { cancelable: true }))
  })
  await expect(fit).toHaveText('150%')
  await fit.click()
  await stage.evaluate(element => {
    const bounds = element.getBoundingClientRect()
    window.dispatchEvent(new CustomEvent('researchos:pdf-magnify', {
      detail: { x: bounds.left + bounds.width / 2, y: bounds.top + 90, delta: 0.2 },
    }))
  })
  await expect(fit).toHaveText('120%')
  await fit.click()
  await stage.dispatchEvent('wheel', { ctrlKey: true, deltaY: -20, cancelable: true })
  await expect(fit).toHaveText('127%')
  await fit.click()
  await button('搜索全文').click()
  await input('搜索关键词').fill('Secondpage')
  await button('查找').click()
  await expect(reader.locator('.match').first()).toBeVisible()
  await expect(position).toHaveText('第 2 / 2 页')
  await button('关闭搜索').click()
  // The PDF renderer may replace spans while Playwright resolves a locator. Find
  // and select the live text in the same browser task, using the stable sheet.
  const sheet = reader.locator('[data-page="2"]')
  await expect(sheet.locator('.textLayer')).toContainText('Secondpage')
  const selected = await sheet.evaluate(page => {
    const element = Array.from(page.querySelectorAll('.textLayer span'))
      .find(span => span.textContent?.startsWith('Secondpage'))
    if (!element?.firstChild || !element.isConnected) throw new Error('Missing rendered page text')
    const range = document.createRange()
    range.setStart(element.firstChild, 0)
    range.setEnd(element.firstChild, 10)
    const selection = window.getSelection()!
    selection.removeAllRanges()
    selection.addRange(range)
    return selection.toString()
  })
  expect(selected).toBe('Secondpage')
  await expect(reader.getByText('已选 10 字')).toBeVisible()
  await button('摘录选区').click()
  await expect(input('阅读笔记')).toHaveValue(/第 2 页.*\nSecondpage$/)
  // A deferred resize must not discard the selected span or switch to whole-page disclosure.
  const frame = reader.locator('[data-page="2"] .page-frame')
  const width = await frame.evaluate(element => element.getBoundingClientRect().width)
  await page.setViewportSize({ width: 1300, height: 920 })
  await expect.poll(() => frame.evaluate(element => element.getBoundingClientRect().width)).not.toBe(width)
  await button('解读选区').click()
  await expect(button('开始解读')).toBeEnabled()
  expect(explains).toBe(0)
  await expect(page.getByRole('checkbox', { name: /允许将上述原文/ })).toHaveCount(0)
  await button('开始解读').click()
  await button('解读加入笔记').click()
  expect(explains).toBe(1)
  await expect(input('阅读笔记')).toHaveValue(/解读结果示例/)
  await button('保存修改').click()
  await expect(button('保存修改')).toBeDisabled()
  await openLibrary(page)
  await input('搜索论文').fill('解读结果示例')
  await input('按阅读状态筛选').selectOption('reading')
  await input('按标签筛选').selectOption('跨页')
  await button('测试论文').click()
  await expect(page.getByText('作者 · 李明、Lee, Alex')).toBeVisible()
  await button('阅读 PDF').click()
  await expect(position).toHaveText('第 2 / 2 页')
  await expect(reader.locator('[data-page="2"] .textLayer')).toContainText('Secondpage')
  await page.setViewportSize({ width: 390, height: 844 })
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await button('返回列表').click()
  const download = page.waitForEvent('download')
  await page.getByRole('link', { name: '导出 PDF' }).click()
  const exported = await download
  expect(exported.suggestedFilename()).toBe('测试论文.pdf')
  expect(await exported.failure()).toBeNull()
  for (const [name, ext] of [['导出清单', 'ris'], ['导出笔记', 'md']]) {
    const event = page.waitForEvent('download')
    await button(name).click()
    await expect(page.getByRole('dialog')).toContainText('已保存的阅读笔记')
    await button('确认导出').click()
    const file = await event
    expect(file.suggestedFilename()).toBe('ResearchOS-library.' + ext)
    expect(await file.failure()).toBeNull()
  }
  await button('移除 PDF').click()
  await button('确认移除').click()
  await expect(button('关联 PDF')).toBeVisible()
  await expect(input('阅读笔记')).toHaveValue(/解读结果示例/)
  await button('删除论文').click()
  await button('确认删除').click()
  await expect(button('测试论文')).toHaveCount(0)
})

test('add by identifier, recover from an unavailable PDF and attach a local copy', async ({ page }) => {
  await page.setContent('<p>Local copy after an unavailable download</p>')
  const file = await page.pdf()
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await page.route('**/api/library/*/download', async route => {
    expect(route.request().postDataJSON()).toEqual({ allow_external: true })
    await route.fulfill({ status: 422, json: { detail: '没有开放版本，请手动导入' } })
  })
  await openLibrary(page)
  await button('添加论文').click()
  await page.getByLabel('论文标识').fill('10.1234/fixture')
  await page.getByLabel('论文标题（可选）').fill('本地替代文件')
  await button('确认添加').click()
  await button('联网下载 PDF').click()
  await expect(page.getByRole('alert')).toContainText('请手动导入')
  await page.getByLabel('关联 PDF', { exact: true }).setInputFiles({
    name: 'alternate.pdf', mimeType: 'application/pdf', buffer: file,
  })
  await button('阅读 PDF').click()
  await expect(page.locator('.textLayer')).toContainText('Local copy')
  await button('返回列表').click()
  await button('删除论文').click()
  await button('确认删除').click()
  await expect(button('本地替代文件')).toHaveCount(0)
})

test('full text lookup, PDF page preview and a scoped research request', async ({ page }) => {
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  const ids: string[] = []
  for (const title of ['Atlas', 'Delta', 'Sigma', 'Echo']) {
    await page.setContent('<p>' + title + '</p><p style="break-before: page">feedback ' + title + '</p>')
    const response = await page.request.post('/api/library/import?title=' + title, {
      data: await page.pdf(), headers: { 'Content-Type': 'application/pdf' },
    })
    expect(response.ok()).toBe(true)
    ids.push((await response.json()).id)
  }
  await page.route('**/api/preferences', route => route.fulfill({ json: {
    provider: 'compatible', model: 'test', has_key: true, editable: true,
    arxiv_enabled: false, openalex_enabled: false,
  } }))
  let starts = 0
  await page.route('**/api/runs', async route => {
    if (route.request().method() !== 'POST') return route.continue()
    const data = route.request().postDataJSON()
    expect(data.library_ids.sort()).toEqual(ids.slice(0, 2).sort())
    expect(data.library_titles).toEqual({ [ids[0]]: 'Atlas', [ids[1]]: 'Delta' })
    expect(Object.keys(data.pdf_versions).sort()).toEqual(ids.slice(0, 2).sort())
    expect(data.pdf_versions[ids[0]]).toMatch(/^[a-f0-9]{64}$/)
    expect(data).toMatchObject({
      mode: 'live', allow_external: true, question: 'compare feedback',
      max_model_calls: 8, max_tools: 8, max_rounds: 3,
    })
    expect(data.paper_sources).toBeUndefined()
    expect(data.retrieval).toBeUndefined()
    starts++
    // Exercise the launch error state without starting a paid run.
    await route.fulfill({ status: 409, json: { detail: '测试中止提交' } })
  })
  await openLibrary(page)
  await button('Atlas').click()
  await button('全文研究').click()
  await expect(button('Atlas')).toHaveAttribute('aria-pressed', 'true')
  await button('Delta').click()
  await button('Sigma').click()
  await expect(button('Echo')).toBeDisabled()
  await button('取消选择 Sigma').click()
  await expect(page.getByRole('heading', { name: '跨论文对比' })).toBeVisible()
  const search = page.getByLabel('全文关键词')
  await search.fill('feedback')
  await button('查找').click()
  await expect(page.getByText('4 页中有 4 页可检索', { exact: false })).toBeVisible()
  expect(starts).toBe(0)
  await page.getByRole('button', { name: /Atlas · 第 2 页/ }).click()
  const preview = page.getByRole('dialog', { name: '查看 PDF 原页' })
  await expect(preview.getByLabel('阅读页码')).toHaveText('第 2 / 2 页')
  await expect(preview.locator('[data-page="2"] .textLayer')).toContainText('feedback Atlas')
  await expect(preview.getByText('解读本页')).toHaveCount(0)
  await button('关闭原页').click()
  await expect(preview).toHaveCount(0)
  // A stale hit must never jump to a different document at the same library ID.
  const delta = '/api/library/' + ids[1] + '/pdf'
  expect((await page.request.delete(delta)).ok()).toBe(true)
  const replacement = await page.request.post(delta, {
    data: await page.pdf({ pageRanges: '1' }), headers: { 'Content-Type': 'application/pdf' },
  })
  expect(replacement.ok()).toBe(true)
  await page.getByRole('button', { name: /Delta · 第 2 页/ }).click()
  await expect(preview.getByRole('alert')).toContainText('已移除、更换或无法打开')
  await preview.getByText('原文片段 · 第 2 页').click()
  await expect(preview.locator('details p')).toContainText('feedback Delta')
  await button('关闭原页').click()
  await page.getByLabel('研究问题', { exact: true }).fill('compare feedback')
  const review = page.getByRole('dialog', { name: '确认全文研究' })
  await button('开始研究').click()
  await expect(review).toContainText('最多 8 次模型请求')
  await expect(review).toContainText('最多 3 轮，最多 8 次本机检索')
  await expect(review).toContainText('可能产生费用')
  await expect(review).toContainText('compare feedback')
  await expect(review.getByRole('listitem')).toHaveCount(2)
  await expect(review).toContainText('Atlas')
  await expect(review).toContainText('Delta')
  await expect(review).not.toContainText('Sigma')
  const cancel = review.getByRole('button', { name: '取消' })
  await expect(cancel).toBeFocused()
  await cancel.click()
  await expect(button('开始研究')).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(review).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(review).not.toBeVisible()
  await expect(button('开始研究')).toBeFocused()
  await expect(page.getByLabel('研究问题', { exact: true })).toHaveValue('compare feedback')
  expect(starts).toBe(0)
  await button('开始研究').click()
  await review.getByRole('button', { name: '确认开始研究' }).click()
  await expect(page.getByRole('alert')).toHaveText('测试中止提交')
  expect(starts).toBe(1)
  await button('Delta').click()
  await expect(page.getByText('Atlas · 第 2 页')).toHaveCount(0)
  await search.fill('nomatchingtext')
  await button('查找').click()
  await expect(page.getByText(/没有匹配的片段/)).toBeVisible()
  await page.setViewportSize({ width: 390, height: 844 })
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await button('返回论文详情').click()
  await expect(page.getByLabel('论文标题', { exact: true })).toHaveValue('Atlas')
  for (const id of ids) await page.request.delete('/api/library/' + id)
})

if (process.env.RESEARCHOS_E2E_LAB) test('optional local retrieval applies to PDF requests only and discards late hits', async ({ page }) => {
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  const mode = page.getByRole('combobox', { name: '检索方式' })
  const paper = {
    id: 'abc', title: 'Test PDF', notes: '', tags: [], status: 'unread',
    has_pdf: true, pdf_sha256: 'a'.repeat(64), page: 1, pdf_bytes: 100,
  }
  let available = ['baseline', 'embedding', 'rrf', 'rerank']
  await page.route('**/api/config', async route => {
    const config = await (await route.fetch()).json()
    await route.fulfill({ json: { ...config, retrieval_modes: available } })
  })
  await page.route('**/api/preferences', route => route.fulfill({ json: {
    provider: 'compatible', model: 'test', has_key: true, editable: true, arxiv_enabled: true,
  } }))
  await page.route('**/api/library', route => route.fulfill({ json: [paper] }))
  const searches: (string | undefined)[] = []
  let aborted = 0
  page.on('requestfailed', request => {
    if (request.url().endsWith('/api/library/search') && request.failure()?.errorText === 'net::ERR_ABORTED') aborted++
  })
  let release!: () => void
  const pending = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/library/search', async route => {
    const data = route.request().postDataJSON()
    expect(data).toMatchObject({ paper_ids: [paper.id], pdf_versions: { abc: paper.pdf_sha256 } })
    searches.push(data.retrieval)
    if (data.retrieval === 'embedding') await pending
    const encoding = data.retrieval === 'rrf' ? { queries: 1, passages: 5, scored_pairs: 0 }
      : data.retrieval === 'rerank' ? { queries: 1, passages: 0, scored_pairs: 5 } : undefined
    await route.fulfill({ json: { pages: 1, total_pages: 1, encoding, hits: [{
      paper_id: paper.id, page: 1, start: 0, title: paper.title, excerpt: data.retrieval ?? 'default',
    }] } })
  })
  const runs: { library_ids?: string[]; retrieval?: string }[] = []
  await page.route('**/api/runs', async route => {
    if (route.request().method() !== 'POST') return route.continue()
    runs.push(route.request().postDataJSON())
    await route.fulfill({ status: 409, json: { detail: '测试中止提交' } })
  })
  await openLibrary(page)
  await button('全文研究').click()
  await expect(mode).toHaveValue('baseline')
  await page.getByLabel('全文关键词').fill('feedback')
  await button('查找').click()
  await expect(page.getByText('default', { exact: true })).toBeVisible()
  await mode.selectOption('embedding')
  await expect(page.getByText('default', { exact: true })).toHaveCount(0)
  await button('查找').click()
  await expect.poll(() => searches).toEqual([undefined, 'embedding'])
  await button('取消查找').click()
  await expect(page.getByLabel('全文关键词')).toHaveValue('feedback')
  await expect(page.getByRole('alert')).toHaveCount(0)
  await button('查找').click()
  await expect.poll(() => searches).toEqual([undefined, 'embedding', 'embedding'])
  await mode.selectOption('rrf')
  await expect(button('取消查找')).toHaveCount(0)
  await button('查找').click()
  const current = page.getByText('rrf', { exact: true })
  await expect(current).toBeVisible()
  await expect(page.getByText(/本机编码 5 段/)).toBeVisible()
  release()
  await expect.poll(() => aborted).toBe(2)
  await page.getByLabel('研究问题', { exact: true }).fill('PDF feedback')
  const review = page.getByRole('dialog', { name: '确认全文研究' })
  await button('开始研究').click()
  await expect(review).toContainText('混合 · BM25 + 向量（RRF）')
  await review.getByRole('button', { name: '确认开始研究' }).click()
  await expect(page.getByRole('alert')).toHaveText('测试中止提交')
  await expect(current).toBeVisible()
  expect(runs[0]).toMatchObject({ library_ids: [paper.id], retrieval: 'rrf' })
  await mode.selectOption({ label: '混合 + 重排序' })
  await expect(current).toHaveCount(0)
  await expect(page.getByText(/本机 CPU/)).toBeVisible()
  await page.setViewportSize({ width: 390, height: 844 })
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await button('查找').click()
  await expect(page.getByText('rerank', { exact: true })).toBeVisible()
  await expect(page.getByText(/已复用段落向量.*重排 5 段/)).toBeVisible()
  expect(searches).toEqual([undefined, 'embedding', 'embedding', 'rrf', 'rerank'])
  await button('开始研究').click()
  await expect(review).toContainText('混合 + 重排序')
  await review.getByRole('button', { name: '确认开始研究' }).click()
  await expect(page.getByRole('alert')).toHaveText('测试中止提交')
  expect(runs[1]).toMatchObject({ library_ids: [paper.id], retrieval: 'rerank' })
  await page.setViewportSize({ width: 1280, height: 800 })
  await button('新建研究').click()
  await page.getByLabel('研究问题', { exact: true }).fill('general feedback')
  await button('开始研究').click()
  await expect(page.getByRole('alert')).toHaveText('测试中止提交')
  expect(runs).toHaveLength(3)
  expect(runs[2].retrieval).toBeUndefined()
  expect(runs[2].library_ids).toBeUndefined()

  available = ['baseline', 'embedding', 'rrf']
  await openLibrary(page)
  await button('全文研究').click()
  await expect(mode).toHaveValue('baseline')
  await expect(mode.locator('option[value="rerank"]')).toHaveCount(0)
  available = ['baseline']
  await openLibrary(page)
  await button('全文研究').click()
  await expect(mode).toHaveCount(0)
  available = ['baseline', 'embedding', 'rrf']
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(mode).toHaveValue('baseline')
  await mode.selectOption('rrf')
  await page.getByLabel('研究问题', { exact: true }).fill('Check current mode')
  await button('开始研究').click()
  await expect(review).toBeVisible()
  available = ['baseline']
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(mode).toHaveCount(0)
  await expect(review).not.toBeVisible()
  await expect(page.getByRole('alert')).toContainText('重新确认')
  expect(runs).toHaveLength(3)
})

test('PDF approval binds the current model and effective limits, and cannot be submitted twice', async ({ page }) => {
  const paper = {
    id: 'a'.repeat(32), title: 'Research'.repeat(30), notes: 'private note', tags: [], status: 'unread',
    has_pdf: true, pdf_sha256: 'b'.repeat(64), page: 1, pdf_bytes: 100,
  }
  let limits: Record<string, number> = { max_model_calls: 5, max_tools: 3, max_rounds: 2, round_limit: 6 }
  let model = 'model-one'
  const runs: Record<string, unknown>[] = []
  await page.route('**/api/config', route => route.fulfill({ json: { mode: 'live', ...limits } }))
  await page.route('**/api/preferences', route => route.fulfill({ json: {
    provider: 'compatible', base_url: 'https://provider.example/v1', model, has_key: true, editable: true,
  } }))
  await page.route('**/api/library', route => route.fulfill({ json: [paper] }))
  await page.route('**/api/library/search', route => route.fulfill({ json: { pages: 1, total_pages: 1, hits: [] } }))
  await page.route('**/api/runs', async route => {
    runs.push(route.request().postDataJSON())
    await route.fulfill({ status: 409, json: { detail: '测试中止提交' } })
  })
  await page.emulateMedia({ colorScheme: 'dark' })
  await page.setViewportSize({ width: 390, height: 844 })
  await openLibrary(page)
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  const review = page.getByRole('dialog', { name: '确认全文研究' })
  const refresh = () => page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await button('全文研究').click()
  await page.getByLabel('研究问题', { exact: true }).fill('What did the authors find?')
  await button('开始研究').click()
  await expect(review).toContainText('model-one')
  await expect(review).toContainText('provider.example')
  await expect(review).toContainText('最多 5 次模型请求')
  await expect(review).toContainText('最多 2 轮，最多 3 次本机检索')
  await expect(review).toContainText('不发送 PDF 文件和笔记')
  await expect(review).not.toContainText(paper.notes)
  expect(await review.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true)
  await review.getByRole('button', { name: '确认开始研究' }).evaluate(element => {
    const button = element as HTMLButtonElement
    button.click()
    button.click()
  })
  await expect(page.getByRole('alert')).toHaveText('测试中止提交')
  expect(runs).toEqual([{
    mode: 'live', question: 'What did the authors find?', library_ids: [paper.id],
    library_titles: { [paper.id]: paper.title },
    pdf_versions: { [paper.id]: paper.pdf_sha256 }, allow_external: true,
    max_model_calls: 5, max_tools: 3, max_rounds: 2,
  }])

  await button('开始研究').click()
  model = 'model-two'
  await refresh()
  await expect(review).toBeHidden()
  await expect(page.getByRole('alert')).toContainText('重新确认')
  await button('开始研究').click()
  await expect(review).toContainText(model)
  limits = { round_limit: 1 }
  await refresh()
  await expect(review).toBeHidden()
  await button('开始研究').click()
  await expect(review).toContainText('最多 8 次模型请求')
  await expect(review).toContainText('最多 1 轮，最多 8 次本机检索')
  limits = { max_model_calls: 3 }
  await refresh()
  await expect(review).toBeHidden()
  await expect(button('开始研究')).toBeDisabled()
  await expect(page.getByText(/至少需要 4 次模型请求额度/)).toBeVisible()
  await page.getByLabel('全文关键词').fill('evidence')
  await button('查找').click()
  await expect(page.getByText(/没有匹配的片段/)).toBeVisible()
  expect(runs).toHaveLength(1)
})
