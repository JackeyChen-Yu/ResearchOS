import { expect, test, type Page } from '@playwright/test'

// UI contract fixtures only. All supplement requests are intercepted before navigation.
async function openComparison(page: Page, count: 2 | 3, citationPage = 2, readOnly = false) {
  const parent = 'comparison-fixture'
  const child = 'supplement-fixture'
  const references = ['Atlas', 'Delta', 'Sigma'].slice(0, count).map((title, i) => ({
    number: i + 1,
    evidence: {
      evidence_id: 'ev-' + i, snapshot_id: 'snap-' + i, exact_span: title + ' evidence',
      scope: 'full_text', locator: { page: citationPage, start: 0, end: 14 },
    },
    source: {
      source_id: 'source-' + i, library_id: 'paper-' + i, source_type: 'paper', title,
      content_hash: String(i + 1).repeat(64), retrieved_at: '2026-01-01T12:00:00Z',
    },
  }))
  const papers = references.map(({ source, evidence }, i) => {
    const claim = (text: string) => ({ claim_id: text + i, kind: 'fact', text, evidence_ids: [evidence.evidence_id] })
    return {
      library_id: source.library_id, title: source.title, sha256: source.content_hash,
      additional_claims: count === 3 && i === 0 ? {
        method: [claim('第二项机制'), claim('第三项机制')],
      } : undefined,
      cells: {
        method: claim('方法 ' + source.title), dataset: claim('数据集 ' + i), metric: claim('指标 ' + i),
        budget: i === 0 ? undefined : claim('预算 ' + i), result: claim('实验结果 ' + i),
        limitation: i === 2 ? undefined : claim('局限 ' + i),
      },
    }
  })
  const conditions = count === 2
    ? { claim_id: 'limits', kind: 'inference', text: '数据集不同，结果不可直接比较。', evidence_ids: ['ev-0', 'ev-1'] }
    : null
  const state = { deleted: false, requests: [] as unknown[] }
  await page.route('**/api/preferences', route => route.fulfill({ json: {
    provider: 'compatible', model: 'fixture-model', has_key: true, editable: true,
  } }))
  await page.route('**/api/runs/*', route => {
    const original = route.request().url().endsWith('/' + parent)
    if (original && state.deleted) return route.fulfill({ status: 404, json: { detail: '未找到运行' } })
    return route.fulfill({ json: {
      run_id: original ? parent : child, parent_run_id: original ? null : parent,
      question: original ? '比较论文方法' : '单篇补查任务', mode: 'live',
      status: 'completed', report_ready: true, plans: [], remaining: null,
    } })
  })
  await page.route('**/api/runs/*/events?**', route => route.fulfill({
    contentType: 'text/event-stream', body: 'event: settled\ndata: {}\n\n',
  }))
  await page.route('**/api/runs/comparison-fixture/report', route => route.fulfill({
    headers: readOnly ? { 'X-ResearchOS-Citations': 'checked', 'X-ResearchOS-Report-Access': 'read-only' } : undefined,
    json: {
      title: '原始对比报告', mode: 'live', status: 'completed', question: '比较论文方法',
      summary_claims: [], sections: [], limitations: [], references, comparison: { papers, conditions },
    },
  }))
  for (const reference of references) {
    await page.route('**/api/runs/comparison-fixture/evidence/' + reference.evidence.evidence_id, route =>
      route.fulfill({ json: { ...reference, verified: true } }))
  }
  await page.route('**/api/runs/comparison-fixture/supplement', route => {
    expect(route.request().method()).toBe('POST')
    const body = route.request().postDataJSON()
    state.requests.push(body)
    if (body.field === 'budget') return route.fulfill({ status: 409, json: { detail: '原 PDF 版本已更换' } })
    return route.fulfill({ status: 202, json: { run_id: child, status: 'queued' } })
  })
  await page.addInitScript(id => sessionStorage.setItem('researchos.run', id), parent)
  await page.goto('/')
  await page.getByRole('button', { name: '打开报告' }).click()
  await expect(page.getByRole('heading', { name: '原始对比报告' })).toBeVisible()
  return state
}

test('an unlisted cell can open an existing paper citation by keyboard in a read-only report', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 810 })
  const state = await openComparison(page, 3, 2, true)
  const table = page.getByRole('table', { name: '跨论文对比' })
  const toggle = table.getByRole('button', { name: '看本篇引文 · Atlas · 实验预算' })
  await expect(table.getByRole('button', { name: /补查/ })).toHaveCount(0)
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await toggle.press('Enter')
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
  const group = table.getByRole('group', { name: 'Atlas 的本篇引文' })
  await expect(group.getByRole('button')).toHaveCount(1)
  await expect(group).toContainText('未按对比项筛选')
  const link = group.getByRole('button', { name: '[1] 第 2 页' })
  await page.keyboard.press('Tab')
  await expect(link).toBeFocused()
  await link.press('Enter')
  const drawer = page.getByRole('dialog', { name: '引用证据' })
  await expect(drawer).toContainText('Atlas evidence')
  await page.keyboard.press('Escape')
  await expect(link).toBeFocused()
  await toggle.press('Space')
  await expect(group).toHaveCount(0)
  await expect(page.getByRole('dialog', { name: '定向补查' })).toHaveCount(0)
  expect(state.requests).toEqual([])
})

test('two-paper comparison links each fact to its snapshot and versioned PDF page', async ({ page }) => {
  await page.setContent('<p>Atlas evidence</p><div style="break-before: page; padding-top: 7in">Atlas evidence</div>')
  const file = await page.pdf()
  await page.setContent('<p>First page</p><p style="break-before: page">Delta evidence</p><p>Delta evidence</p>')
  const repeated = await page.pdf()
  await page.route('**/api/library/paper-1/pdf?**', route =>
    route.fulfill({ contentType: 'application/pdf', body: repeated }))
  let replaced = false
  await page.route('**/api/library/paper-0/pdf?**', route => {
    expect(new URL(route.request().url()).searchParams.get('sha256')).toBe('1'.repeat(64))
    if (replaced) return route.fulfill({ status: 409 })
    return route.fulfill({ contentType: 'application/pdf', body: file })
  })
  await openComparison(page, 2)
  const table = page.getByRole('table', { name: '跨论文对比' })
  await expect(table.getByRole('columnheader')).toHaveText(['对比项', 'Atlas', 'Delta'])
  await expect(table.getByRole('rowheader')).toHaveText(['研究方法', '数据集', '指标', '实验预算', '主要结果', '局限'])
  await expect(table.getByRole('button', { name: /查看引用/ })).toHaveCount(11)
  await expect(table.getByRole('button', { name: /补查/ })).toHaveCount(1)
  const conditions = page.getByText(/数据集不同，结果不可直接比较/).locator('..')
  await expect(conditions.getByRole('button', { name: /查看引用/ })).toHaveCount(2)
  const method = table.getByRole('cell').filter({ hasText: '方法 Atlas' })
  await method.getByRole('button', { name: '查看引用 1' }).click()
  const drawer = page.getByRole('dialog', { name: '引用证据' })
  await expect(drawer).toContainText('Atlas evidence')
  await drawer.getByRole('button', { name: '关闭证据' }).click()
  const jump = method.getByRole('button', { name: '打开引用 1 第 2 页' })
  await jump.click()
  const preview = page.getByRole('dialog', { name: '查看 PDF 原页' })
  await expect(preview.getByLabel('阅读页码')).toHaveText('第 2 / 2 页')
  const line = preview.locator('[data-page="2"] .citation-line').first()
  await expect(line).toBeInViewport()
  await expect(preview.getByText(/第 2 页引文所在行/)).toBeVisible()
  await expect(preview.locator('[data-page="1"] .citation-line')).toHaveCount(0)
  await expect(preview.locator('.match')).toHaveCount(0)
  await preview.getByRole('button', { name: '搜索全文' }).click()
  await preview.getByLabel('搜索关键词').fill('Atlas')
  await preview.getByRole('button', { name: '查找', exact: true }).click()
  await expect(preview.getByText(/2 页匹配/)).toBeVisible()
  await preview.getByRole('button', { name: '关闭搜索' }).click()
  await expect(preview.locator('.match')).toHaveCount(0)
  await expect(preview.locator('[data-page="1"] .citation-line')).toHaveCount(0)
  await preview.getByRole('button', { name: '关闭原页' }).click()
  await expect(preview).toHaveCount(0)
  await table.getByRole('button', { name: '打开引用 2 第 2 页' }).first().click()
  await expect(preview.getByText(/未能唯一定位完整引文/)).toBeVisible()
  await expect(preview.locator('.citation-line')).toHaveCount(0)
  await preview.getByText('原文片段 · 第 2 页').click()
  await expect(preview.locator('details p')).toHaveText('Delta evidence')
  await preview.getByRole('button', { name: '关闭原页' }).click()
  await expect(preview).toHaveCount(0)
  replaced = true
  await jump.click()
  await expect(preview.getByRole('alert')).toContainText('已移除、更换或无法打开')
  await preview.getByText('原文片段 · 第 2 页').click()
  await expect(preview.locator('details p')).toHaveText('Atlas evidence')
})

test('report keyboard navigation closes the search, preview and evidence drawer one at a time', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 810 })
  await page.emulateMedia({ colorScheme: 'dark' })
  await page.setContent('<p>Intro</p><p style="break-before: page">Atlas evidence</p>')
  const file = await page.pdf()
  await page.route('**/api/library/paper-0/pdf?**', route =>
    route.fulfill({ contentType: 'application/pdf', body: file }))
  await openComparison(page, 2)
  const cite = page.getByRole('table').getByRole('button', { name: '查看引用 1' }).first()
  await cite.press('Enter')
  const drawer = page.getByRole('dialog', { name: '引用证据' })
  const original = drawer.getByRole('button', { name: '打开 PDF 第 2 页' })
  await original.press('Enter')
  const dialog = page.getByRole('dialog', { name: '查看 PDF 原页' })
  await expect(dialog.getByLabel('阅读页码')).toHaveText('第 2 / 2 页')
  await expect(dialog.getByRole('button', { name: '关闭原页' })).toBeFocused()
  await page.keyboard.press('Control+f')
  const box = dialog.getByLabel('搜索关键词')
  await expect(box).toBeFocused()
  await box.fill('Atlas')
  await box.press('Enter')
  await expect(dialog.getByText(/1 页匹配/)).toBeVisible()
  await box.dispatchEvent('keydown', { key: 'Escape', isComposing: true })
  await expect(box).toBeFocused()
  await box.press('Escape')
  await expect(dialog.getByRole('button', { name: '搜索全文' })).toBeFocused()
  const jump = dialog.getByRole('button', { name: /跳至指定页/ })
  await jump.press('Enter')
  await dialog.getByLabel('目标页码').fill('1')
  await page.keyboard.press('Escape')
  await expect(jump).toBeFocused()
  await expect(dialog.getByLabel('阅读页码')).toHaveText('第 2 / 2 页')
  expect(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true)
  await page.keyboard.press('Escape')
  await expect(original).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(cite).toBeFocused()
})

for (const anchor of ['none', 'auto']) {
  test('mixed-height PDF keeps the cited page with scroll anchoring ' + anchor, async ({ page }) => {
    await page.setViewportSize({ width: 960, height: 800 })
    await page.setContent(`<style>
      @page { size: 8in 8in; }
      @page tall { size: 8in 20in; }
      div + div { break-before: page; }
      .tall { page: tall; }
    </style>
    <div>Cover</div><div class="tall">Tall chart</div><div>Atlas evidence</div>
    <div>Fourth</div><div>Final</div>`)
    const file = await page.pdf({ preferCSSPageSize: true })
    await page.route('**/api/library/paper-0/pdf?**', route =>
      route.fulfill({ contentType: 'application/pdf', body: file }))
    await openComparison(page, 2, 3)
    await page.addStyleTag({ content: '.stage { overflow-anchor: ' + anchor + ' !important }' })
    await page.getByRole('table').getByRole('button', { name: '打开引用 1 第 3 页' }).first().click()
    const preview = page.getByRole('dialog', { name: '查看 PDF 原页' })
    const stage = preview.getByLabel('连续阅读 PDF')
    const position = preview.getByLabel('阅读页码')
    const cited = preview.locator('[data-page="3"] .citation-line').first()
    await expect.poll(() => stage.evaluate(panel => {
      const sheets = panel.querySelectorAll<HTMLElement>('.sheet')
      return sheets.length === 5 && sheets[1].offsetHeight > sheets[2].offsetHeight * 2
    })).toBe(true)
    await expect(cited).toBeInViewport()
    await expect(position).toHaveText('第 3 / 5 页')
    await preview.getByRole('button', { name: '放大', exact: true }).click()
    await expect(preview.getByRole('button', { name: '适合宽度' })).toHaveText('125%')
    await expect(cited).toBeInViewport()
    await stage.evaluate(panel => { panel.scrollTop = panel.scrollHeight })
    await expect(position).toHaveText('第 5 / 5 页')
    await preview.getByRole('button', { name: /跳至指定页/ }).click()
    await preview.getByLabel('目标页码').fill('3')
    await preview.getByLabel('目标页码').press('Enter')
    await expect(cited).toBeInViewport()
    await expect(position).toHaveText('第 3 / 5 页')
  })
}

test('narrow landscape preview keeps citation and search jumps until the reader scrolls', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const slides = ['Cover', 'Atlas evidence', 'Methods', 'Results', 'Atlas appendix', 'References']
  await page.setContent('<style>div + div { break-before: page }</style>' +
    slides.map(text => '<div>' + text + '</div>').join(''))
  const file = await page.pdf({ width: '10in', height: '5in' })
  await page.route('**/api/library/paper-0/pdf?**', route =>
    route.fulfill({ contentType: 'application/pdf', body: file }))
  await openComparison(page, 2)
  await page.getByRole('table').getByRole('button', { name: '打开引用 1 第 2 页' }).first().click()
  const preview = page.getByRole('dialog', { name: '查看 PDF 原页' })
  const stage = preview.getByLabel('连续阅读 PDF')
  const position = preview.getByLabel('阅读页码')
  const button = (name: string) => preview.getByRole('button', { name, exact: true })
  await expect(preview.locator('[data-page="2"] .citation-line').first()).toBeInViewport()
  // Let the asynchronous scroll handler run. The viewport center is past slide two.
  const pastTarget = await stage.evaluate(async element => {
    await new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())))
    const slide = element.querySelector<HTMLElement>('[data-page="2"]')!
    return element.scrollTop + element.clientHeight / 2 > slide.offsetTop + slide.offsetHeight
  })
  expect(pastTarget).toBe(true)
  await expect(position).toHaveText('第 2 / 6 页')
  await button('放大').click()
  await expect(button('适合宽度')).toHaveText('125%')
  await expect(position).toHaveText('第 2 / 6 页')
  await button('搜索全文').click()
  await preview.getByLabel('搜索关键词').fill('Atlas')
  await button('查找').click()
  await expect(preview.getByText(/2 页匹配/)).toBeVisible()
  await button('下一个匹配页').click()
  await expect(position).toHaveText('第 5 / 6 页')
  await button('上一个匹配页').click()
  await expect(position).toHaveText('第 2 / 6 页')
  await stage.evaluate(element => { element.scrollTop = 0 })
  await expect(position).toHaveText('第 1 / 6 页')
})

test('three-paper comparison confirms each gap, keeps failures local and returns to the original', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const state = await openComparison(page, 3)
  const table = page.getByRole('table', { name: '跨论文对比' })
  await expect(table.getByRole('columnheader')).toHaveCount(4)
  const group = table.getByRole('cell').filter({ hasText: '方法 Atlas' })
  await expect(group).toContainText('第二项机制')
  await expect(group).toContainText('第三项机制')
  await expect(group.getByRole('button', { name: '查看引用 1' })).toHaveCount(3)
  await group.getByRole('button', { name: '查看引用 1' }).last().click()
  await expect(page.getByRole('dialog', { name: '引用证据' })).toContainText('Atlas evidence')
  await page.getByRole('button', { name: '关闭证据' }).click()
  await expect(table.getByText('未单列', { exact: true })).toHaveCount(2)
  await expect(page.getByText('本表只列单独归类的陈述，正文或引文中可能还有相关信息。')).toBeVisible()
  await expect(page.getByText('未单列', { exact: true })).toHaveCount(3)
  await expect(page.getByRole('heading', { name: '实验条件与可比性' })).toBeVisible()
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  const dialog = page.getByRole('dialog', { name: '定向补查' })
  const budget = table.getByRole('button', { name: '补查 Atlas 的实验预算' })
  await budget.click()
  await expect(dialog).toContainText('最多 4 次模型请求')
  await expect(dialog).toContainText('最多 2 次本机检索')
  await expect(dialog).toContainText('fixture-model')
  await dialog.getByRole('button', { name: '取消' }).click()
  expect(state.requests).toHaveLength(0)
  await budget.click()
  await dialog.getByRole('button', { name: '确认补查' }).click()
  await expect(dialog.getByRole('alert')).toHaveText('原 PDF 版本已更换')
  expect(state.requests).toEqual([{ library_id: 'paper-0', field: 'budget', allow_external: true }])
  await dialog.getByRole('button', { name: '取消' }).click()
  const supplement = table.getByRole('button', { name: '补查 Sigma 的局限' })
  await supplement.click()
  await expect(dialog.getByRole('alert')).toHaveCount(0)
  await dialog.getByRole('button', { name: '确认补查' }).click()
  const back = page.getByRole('button', { name: '返回原报告' })
  await expect(back).toBeVisible()
  expect(state.requests[1]).toEqual({ library_id: 'paper-2', field: 'limitation', allow_external: true })
  state.deleted = true
  await back.click()
  await expect(page.getByRole('alert')).toContainText('未找到原报告')
  await expect(page.getByRole('heading', { name: '单篇补查任务' })).toBeVisible()
  state.deleted = false
  await back.click()
  await expect(page.getByRole('heading', { name: '原始对比报告' })).toBeVisible()
  await expect(supplement).toBeVisible()
  expect(state.requests).toHaveLength(2)
})
