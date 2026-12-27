import { expect, test } from '@playwright/test'

test('citation context is opt-in, version-bound and isolated across quick drawer changes', async ({ page }) => {
  const run = 'context-fixture'
  const references = ['Alpha', 'Beta', 'Legacy', 'Unverified', 'Abstract'].map((title, index) => ({
    number: index + 1,
    source: {
      title, source_type: 'paper', source_id: 'src-' + index, content_hash: String(index).repeat(64),
      library_id: index === 4 ? null : 'pdf-' + index, retrieved_at: '2026-01-01T00:00:00Z',
    },
    evidence: {
      evidence_id: 'ev-' + index, snapshot_id: 'snap-' + index, exact_span: title,
      scope: index === 4 ? 'abstract' : 'full_text',
      locator: { page: index === 4 ? null : 2, start: 3, end: 3 + title.length },
    },
  }))
  const requests: string[] = []
  const unexpected: string[] = []
  let wrongPage = false
  let release!: () => void
  const delayed = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/**', route => {
    const request = route.request()
    if (request.method() === 'GET' && !request.url().includes('/api/library')) return route.continue()
    unexpected.push(request.url())
    return route.abort()
  })
  await page.route('**/api/runs/' + run, route => route.fulfill({ json: {
    run_id: run, question: '核对证据', mode: 'live', status: 'completed', report_ready: true, plans: [],
  } }))
  await page.route('**/api/runs/' + run + '/events?**', route => route.fulfill({
    contentType: 'text/event-stream', body: 'event: settled\ndata: {}\n\n',
  }))
  await page.route('**/api/runs/' + run + '/report', route => route.fulfill({ json: {
    title: '证据核对', mode: 'live', status: 'completed', question: '核对证据', references,
    sections: [], limitations: [], summary_claims: [{
      claim_id: 'summary', kind: 'fact', text: '合成界面样例',
      evidence_ids: references.map(item => item.evidence.evidence_id),
    }],
  } }))
  await page.route('**/api/runs/' + run + '/evidence/**', async route => {
    expect(route.request().method()).toBe('GET')
    const url = new URL(route.request().url())
    const index = Number(url.pathname.split('-').at(-1))
    const card = { ...references[index], verified: index !== 3, context_available: index === 2 ? undefined : true }
    if (wrongPage) return route.fulfill({ json: {
      ...card, evidence: { ...card.evidence, locator: { ...card.evidence.locator, page: 3 } },
    } })
    if (!url.searchParams.has('context')) return route.fulfill({ json: card })
    requests.push(card.source.title)
    if (index === 0) await delayed
    const context = { before: '甲\n ', after: '  <b>乙</b>' }
    if (requests.length === 3) {
      return route.fulfill({ json: { ...card, source: { ...card.source, content_hash: 'f'.repeat(64) }, context } })
    }
    return route.fulfill({ json: { ...card, context } })
  })
  await page.addInitScript(id => sessionStorage.setItem('researchos.run', id), run)
  await page.goto('/')
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  const drawer = page.getByRole('dialog', { name: '引用证据' })
  const quote = drawer.locator('blockquote')
  await button('打开报告').click()
  await button('查看引用 1').click()
  await expect(quote).toHaveText('Alpha')
  expect(requests).toEqual([])
  await button('查看上下文').click()
  await expect.poll(() => requests).toEqual(['Alpha'])
  await page.keyboard.press('Escape')
  await button('查看引用 2').click()
  await button('查看上下文').click()
  await expect(quote.locator('mark')).toHaveText('Beta')
  const late = page.waitForResponse(response => response.url().endsWith('/ev-0?context=true'))
  release()
  await (await late).finished()
  await expect(quote).toHaveJSProperty('textContent', '甲\n Beta  <b>乙</b>')
  await expect(quote.locator('b')).toHaveCount(0)
  await expect(drawer).toContainText('仅供核对')
  await button('收起上下文').click()
  await expect(quote).toHaveText('Beta')
  await button('查看上下文').click()
  await expect(drawer.getByRole('alert')).toContainText('版本不一致')
  await expect(quote).toHaveText('Beta')
  await button('关闭证据').click()
  for (const number of [3, 4, 5]) {
    await button('查看引用 ' + number).click()
    await expect(quote).toHaveText(references[number - 1].source.title)
    await expect(button('查看上下文')).toHaveCount(0)
    await expect(button('打开 PDF 第 2 页')).toHaveCount(number === 3 ? 1 : 0)
    await button('关闭证据').click()
  }
  wrongPage = true
  for (const action of ['查看引用 1', '打开引用 1 第 2 页']) {
    await button(action).click()
    await expect(drawer.getByRole('alert')).toContainText('与报告引用不一致')
    await expect(quote).toHaveCount(0)
    await expect(drawer.getByText('原文可定位')).toHaveCount(0)
    await expect(drawer.getByRole('button', { name: /打开 PDF|查看上下文/ })).toHaveCount(0)
    await button('关闭证据').click()
  }
  expect(requests).toEqual(['Alpha', 'Beta', 'Beta'])
  expect(unexpected).toEqual([])
})
