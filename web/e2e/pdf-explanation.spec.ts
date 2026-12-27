import { expect, test } from '@playwright/test'

test('an overlong note keeps the paid answer for local insertion after reopening', async ({ page }) => {
  await page.setContent('<p>Test-only note overflow</p>')
  const data = await page.pdf()
  const result = await page.request.post('/api/library/import?title=LongNotes', {
    data, headers: { 'Content-Type': 'application/pdf' },
  })
  expect(result.ok()).toBe(true)
  const path = '/api/library/' + (await result.json()).id
  let calls = 0
  await page.route('**/api/library/*/explain', route => {
    calls++
    return route.fulfill({ json: {
      model: 'fixture', answer: '仅用于本次回归的回答', input_tokens: 78, output_tokens: 12,
    } })
  })
  await page.setViewportSize({ width: 375, height: 812 })
  await page.emulateMedia({ colorScheme: 'dark' })
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  const notes = page.getByLabel('阅读笔记')
  const dialog = page.getByRole('dialog', { name: '解读第 1 页' })
  await page.goto('/')
  await button('论文库').click()
  await button('LongNotes').click()
  await button('阅读 PDF').click()
  const existing = '甲'.repeat(19990)
  await notes.fill(existing)
  await button('解读本页').click()
  await dialog.getByLabel('向模型提问').fill('本次合成问题')
  await button('开始解读').click()
  await button('解读加入笔记').click()
  await expect(dialog.getByRole('alert')).toContainText('超过 20000 字')
  await expect(dialog).toContainText('仅用于本次回归的回答')
  expect(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true)
  await page.keyboard.press('Escape')
  expect(await notes.inputValue()).toBe(existing)
  await button('返回列表').click()
  await button('阅读 PDF').click()
  await button('查看解读结果').click()
  await expect(dialog).toContainText('输入 78 · 输出 12 Token')
  await button('收起并编辑笔记').click()
  await expect(notes).toBeFocused()
  await notes.fill('缩短的笔记')
  // A later invalid selection can block new disclosures but not the earlier reply.
  const text = page.getByTestId('pdf-reader').locator('.textLayer').first()
  await expect(text).toContainText('Test-only')
  await text.evaluate(layer => {
    const first = layer.querySelector('span')!.firstChild!
    window.getSelection()!.setBaseAndExtent(first, 0, document.querySelector('.editor h2')!.firstChild!, 1)
  })
  await expect(button('摘录选区')).toBeDisabled()
  await button('查看解读结果').click()
  await button('解读加入笔记').click()
  await expect(dialog).not.toBeVisible()
  const saved = '缩短的笔记\n\n第 1 页 · 模型解读\n本次合成问题\n仅用于本次回归的回答'
  await expect(notes).toHaveValue(saved)
  await expect(button('查看解读结果')).toHaveCount(0)
  await button('保存修改').click()
  await expect.poll(async () => (await (await page.request.get(path)).json()).notes).toBe(saved)
  expect(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]))).not.toMatch(/本次合成问题|本次回归的回答/)
  expect(calls).toBe(1)
  await page.request.delete(path)
})

test('cross-page, out-of-bounds and blank PDF selections never fall back to a whole page', async ({ page }) => {
  await page.setContent('<p>Alpha text</p><p style="break-before: page">Beta text</p>')
  const data = await page.pdf({ width: '10in', height: '4in' })
  const result = await page.request.post('/api/library/import?title=SelectionBounds', {
    data, headers: { 'Content-Type': 'application/pdf' },
  })
  expect(result.ok()).toBe(true)
  const path = '/api/library/' + (await result.json()).id
  const calls: unknown[] = []
  await page.route('**/api/library/*/explain', route => {
    calls.push(route.request().postDataJSON())
    return route.fulfill({ json: { answer: '测试解读', model: 'fixture' } })
  })
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await page.goto('/')
  await button('论文库').click()
  await button('SelectionBounds').click()
  await button('阅读 PDF').click()
  const reader = page.getByTestId('pdf-reader')
  const notes = page.getByLabel('阅读笔记')
  await expect(reader.locator('[data-page="1"] .textLayer')).toContainText('Alpha text')
  await expect(reader.locator('[data-page="2"] .textLayer')).toContainText('Beta text')
  const select = (kind: string) => reader.evaluate((root, kind) => {
    const text = (prefix: string) => Array.from(root.querySelectorAll('.textLayer span'))
      .find(item => item.textContent?.startsWith(prefix))!.firstChild!
    const first = text('Alpha')
    const second = text('Beta')
    const title = document.querySelector('.reader-header strong')!.firstChild!
    const editor = document.querySelector('.editor h2')!.firstChild!
    const range = window.getSelection()!
    if (kind === 'outside') range.setBaseAndExtent(title, 0, first, 3)
    else if (kind === 'across') range.setBaseAndExtent(title, 0, editor, 1)
    else if (kind === 'blank') range.setBaseAndExtent(first, 5, first, 6)
    else if (kind === 'valid') range.setBaseAndExtent(second, 4, second, 0)
    else {
      range.setBaseAndExtent(first, 2, second, 2)
      // Trigger both actions before the asynchronous selectionchange event.
      root.querySelectorAll<HTMLButtonElement>('.extract .tools button').forEach(node => node.click())
    }
  }, kind)
  for (const kind of ['cross-page', 'outside', 'across', 'blank']) {
    await select(kind)
    await expect(reader.getByText(/跨页、越界或空白选区/)).toBeVisible()
    await expect(button('摘录选区')).toBeDisabled()
    await expect(button('解读选区')).toBeDisabled()
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(notes).toHaveValue('')
    if (kind !== 'blank') {
      await button('清除选区').click()
      await expect(button('解读本页')).toBeEnabled()
    }
  }
  expect(calls).toEqual([])
  await select('valid')
  await expect(reader.getByText('已选 4 字')).toBeVisible()
  await button('摘录选区').click()
  await expect(notes).toHaveValue('第 2 页 · 原文摘录\nBeta')
  await button('解读选区').click()
  await page.getByLabel('向模型提问').fill('只解读这一段')
  await button('开始解读').click()
  await expect(page.getByRole('dialog')).toContainText('测试解读')
  expect(calls).toEqual([{ text: 'Beta', page: 2, question: '只解读这一段', allow_external: true }])
  await page.request.delete(path)
})

test('a PDF explanation survives closing, reopening and a lost response without replay', async ({ page }) => {
  await page.setContent('<p>Private page for explanation test</p>')
  const file = await page.pdf()
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  const dialog = page.getByRole('dialog', { name: '解读第 1 页' })
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  let requests = 0
  await page.route('**/api/library/*/explain', async route => {
    const request = route.request()
    expect(request.headers()['x-researchos-usage']).toBe('1')
    expect(request.headers()['x-researchos-pdf']).toMatch(/^[a-f0-9]{64}$/)
    expect(request.postDataJSON()).toEqual({
      question: '私有测试问题', text: 'Private page for explanation test', page: 1, allow_external: true,
    })
    if (++requests === 1) {
      await gate
      return route.abort()
    }
    return route.fulfill({ json: { answer: '本次回答', model: 'fixture', input_tokens: 12, output_tokens: 0 } })
  })
  await page.goto('/')
  await button('论文库').click()
  await expect(button('添加论文')).toBeEnabled()
  await page.getByLabel('导入 PDF').setInputFiles({ name: '解读重开测试.pdf', mimeType: 'application/pdf', buffer: file })
  await expect(page.getByLabel('论文标题', { exact: true })).toHaveValue('解读重开测试')
  await button('阅读 PDF').click()
  await button('解读本页').click()
  await expect(button('开始解读')).toHaveAccessibleDescription(/最多 1 次模型请求.*单独计费.*页码.*原文.*问题/)
  await dialog.getByLabel('向模型提问').fill('私有测试问题')
  await button('开始解读').evaluate(node => {
    const button = node as HTMLButtonElement
    button.click()
    button.click()
  })
  await expect.poll(() => requests).toBe(1)
  await expect(dialog).toContainText('关闭')
  await page.keyboard.press('Escape')
  await button('查看解读进度').click()
  await expect(dialog.getByLabel('向模型提问')).toHaveValue('私有测试问题')
  await expect(button('正在解读…')).toBeDisabled()
  await button('关闭解读').click()
  await button('返回列表').click()
  await button('阅读 PDF').click()
  await expect(button('查看解读进度')).toBeVisible()
  await button('返回列表').click()
  release()
  await button('阅读 PDF').click()
  await button('核对上次解读').click()
  await expect(dialog.getByRole('alert')).toContainText('可能已计费')
  await expect(button('开始解读')).toHaveCount(0)
  await button('关闭解读').click()
  await button('核对上次解读').click()
  await button('我已了解，重新准备').click()
  expect(requests).toBe(1)
  await expect(dialog.getByLabel('向模型提问')).toHaveValue('私有测试问题')
  await button('开始解读').click()
  await expect(dialog).toContainText('输入 12 · 输出 0 Token')
  await expect(dialog).toContainText('本次回答')
  expect(requests).toBe(2)
  expect(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]))).not.toMatch(/私有测试问题|Private page/)
  await button('关闭解读').click()
  await button('返回列表').click()
  await button('删除论文').click()
  await expect(page.getByRole('dialog')).toContainText('解读记录也会清除')
  await button('取消').click()
  await button('阅读 PDF').click()
  await button('查看解读结果').click()
  await expect(dialog).toContainText('本次回答')
  await button('关闭解读').click()
  await button('返回列表').click()
  await button('删除论文').click()
  await button('确认删除').click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect.poll(() => page.evaluate(() => window.researchOSCloseState?.())).toBe('safe')
  expect(requests).toBe(2)
})

test('an unconsumed explanation protects exit and is recoverable without the selected page', async ({ page }) => {
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await page.setContent('<p>PRIVATE SOURCE PAGE</p>')
  const saved = await page.request.post('/api/library/import?title=RecoverExplanation', {
    headers: { 'Content-Type': 'application/pdf' }, data: await page.pdf(),
  })
  const path = '/api/library/' + (await saved.json()).id
  let calls = 0
  try {
    await page.route('**/api/library/*/explain', route => {
      calls++
      return route.fulfill({ json: { answer: 'Answer for recovery', model: 'PRIVATE MODEL', input_tokens: 8, output_tokens: 2 } })
    })
    await page.goto('/')
    await button('论文库').click()
    await button('RecoverExplanation').click()
    await page.getByLabel('阅读笔记').fill('甲'.repeat(19990))
    await button('保存修改').click()
    const state = () => page.evaluate(() => window.researchOSCloseState?.())
    await expect.poll(state).toBe('safe')
    await button('阅读 PDF').click()
    await button('解读本页').click()
    await page.getByLabel('向模型提问').fill('Temporary question')
    await button('开始解读').click()
    await button('解读加入笔记').click()
    await expect(page.getByRole('dialog')).toContainText('超过 20000 字')
    await page.keyboard.press('Escape')
    await button('返回列表').click()
    await expect.poll(state).toBe('edits')
    await page.evaluate(() => window.dispatchEvent(new Event('researchos:disconnected')))
    const copy = page.getByLabel('PDF 解读 1 · 第 1 页')
    await expect(copy).toHaveValue('Temporary question\nAnswer for recovery\n输入 8 · 输出 2 Token')
    await expect(page.locator('textarea')).toHaveCount(1)
    await expect(page.locator('body')).not.toContainText('PRIVATE')
    expect(await state()).toBe('edits')
    expect(calls).toBe(1)
  } finally {
    await page.request.delete(path)
  }
})
