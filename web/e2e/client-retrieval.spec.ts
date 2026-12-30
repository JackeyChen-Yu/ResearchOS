import { expect, test } from '@playwright/test'

if (!process.env.RESEARCHOS_E2E_LAB) test('one local search with no strategy selector uses installed weights only', async ({ page }) => {
  test.setTimeout(90000)
  await page.setContent('<p>Retrieval evidence and grounding</p><p style="break-before:page">Feedback method and evaluation</p>')
  const saved = await page.request.post('/api/library/import?title=AutomaticLookup', {
    headers: { 'Content-Type': 'application/pdf' }, data: await page.pdf(),
  })
  expect(saved.ok()).toBe(true)
  const id = (await saved.json()).id
  const writes: string[] = []
  await page.route('**/*', route => {
    const req = route.request()
    const url = new URL(req.url())
    if (url.hostname !== '127.0.0.1') return route.abort()
    if (req.method() !== 'GET') {
      writes.push(url.pathname)
      if (url.pathname !== '/api/library/search') return route.abort()
    }
    return route.continue()
  })
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  try {
    await page.goto('/')
    await button('论文库').click()
    await button('AutomaticLookup').click()
    await button('全文研究').click()
    await expect(page.getByRole('combobox', { name: '检索方式' })).toHaveCount(0)
    await page.getByLabel('全文关键词').fill('feedback')
    const received = page.waitForResponse(res => res.url().endsWith('/api/library/search'), { timeout: 45000 })
    await button('查找').click()
    const response = await received
    expect(response.ok()).toBe(true)
    const result = await response.json()
    expect(result.hits[0].page).toBe(2)
    expect(response.request().postDataJSON().retrieval).toBe(process.env.RESEARCHOS_E2E_MODELS ? 'embedding' : undefined)
    await expect(page.getByText(/共返回.*个片段/)).toBeVisible()
    await expect(button('对照另一种检索方式')).toHaveCount(0)
    expect(writes).toEqual(['/api/library/search'])
  } finally {
    await page.request.delete('/api/library/' + id)
  }
})
