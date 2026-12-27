import { readFileSync, writeFileSync } from 'node:fs'
import { pathToFileURL } from 'node:url'
import { expect, test, type Page, type TestInfo } from '@playwright/test'

// Synthetic local UI fixtures. Never read the real QASPER questions or labels in CI.
const question = 'Fixture A </script><i id="injected">Q</i>'
const passage = 'Quoted <b>text</b> & whitespace\n  ' + 'x'.repeat(200)
const payload = {
  reviewer: 'fixture-reviewer',
  dataset_sha256: 'd'.repeat(64),
  batch_sha256: 'b'.repeat(64),
  published_holdout: false,
  questions: [question, 'Fixture B', 'Fixture C'].map((text, index) => ({
    task_sha256: String(index).repeat(64),
    question: text,
    source: {
      id: 'test-' + index, paper_id: '0000.000' + index, question_id: 'test_q_' + index,
      paragraphs: 2, category: index ? 'fact_check' : 'synthesis',
    },
    aspects: [
      { id: 'span-1', span: 'quote + value', pattern: 'test-1', evidence_ids: ['p002', 'p001'] },
      { id: 'span-2', span: '<second>', pattern: 'test-2', evidence_ids: ['p001'] },
    ],
    passages: { p001: { title: 'Title A', text: 'Paragraph A' }, p002: { title: 'Title B', text: passage } },
  })),
}

async function openPage(page: Page, info: TestInfo) {
  const template = readFileSync(new URL('../../benchmarks/qasper_labels.html', import.meta.url), 'utf8')
  const embedded = JSON.stringify(payload).replaceAll('<', '\\u003c').replaceAll('>', '\\u003e').replaceAll('&', '\\u0026')
  const path = info.outputPath('标签复核.local.html')
  writeFileSync(path, template.replace('__QASPER_LABELS__', () => embedded))
  const requests: string[] = []
  await page.context().setOffline(true)
  page.on('request', req => { if (/^https?:/i.test(req.url())) requests.push(req.url()) })
  page.on('websocket', ws => requests.push(ws.url()))
  await page.goto(pathToFileURL(path).href)
  async function download(selector: string, type: 'draft' | 'reviewed') {
    const pending = page.waitForEvent('download')
    await page.locator(selector).click()
    const file = await pending
    expect(file.suggestedFilename()).toBe('researchos.labels.' + type + '.json')
    const dest = info.outputPath(file.suggestedFilename())
    await file.saveAs(dest)
    return JSON.parse(readFileSync(dest, 'utf8'))
  }
  const restore = (data: unknown) => page.locator('#resume').setInputFiles({
    name: 'fixtures.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(data)),
  })
  return { download, restore, requests, note: page.getByLabel('复核备注') }
}

test('offline QASPER labels show exact paragraphs and require an explicit decision for every question', async ({ page }, info) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.emulateMedia({ colorScheme: 'dark' })
  const { download, requests, note } = await openPage(page, info)
  await expect(page.locator('#reviewer')).toContainText('fixture-reviewer')
  await expect(page.locator('#question')).toHaveText(question)
  await expect(page.locator('#origin')).toContainText('test_q_0')
  await expect(page.locator('#origin')).toContainText('https://arxiv.org/abs/0000.0000')
  await expect(page.locator('#aspects')).toContainText('<second>')
  await expect(page.locator('#pending')).toHaveAttribute('aria-pressed', 'true')
  await expect(page.locator('#progress')).toHaveText('已审 0 / 3')
  await expect(page.locator('#attest')).toBeDisabled()
  await expect(page.locator('#export')).toBeDisabled()
  await page.getByRole('button', { name: '方面 1 的段落 p002' }).click()
  await expect(page.locator('#title')).toHaveText('Title B')
  await expect(page.locator('#excerpt')).toHaveJSProperty('textContent', passage)
  await expect(page.locator('#injected, #excerpt b, #aspects second')).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await page.getByRole('button', { name: '方面 2 的段落 p001' }).click()
  await expect(page.locator('#excerpt')).toHaveText('Paragraph A')
  await expect(page.locator('#progress')).toHaveText('已审 0 / 3')
  await page.locator('#next').click()
  await expect(page.locator('#excerpt')).not.toContainText('Paragraph A')
  await page.locator('#issue').click()
  await note.fill('复核意见\n第二段')
  await page.locator('#remaining').click()
  await expect(page.locator('#question')).toHaveText('Fixture C')
  await page.locator('#confirmed').click()
  await page.locator('#remaining').click()
  await expect(page.locator('#question')).toHaveText(question)
  await page.locator('#confirmed').click()
  await page.locator('#attest').check()
  await page.locator('#pending').click()
  await expect(page.locator('#attest')).not.toBeChecked()
  await expect(page.locator('#attest')).toBeDisabled()
  await page.locator('#confirmed').click()
  await page.locator('#attest').check()
  await note.fill('记录')
  await expect(page.locator('#export')).toBeDisabled()
  await expect(page.locator('#hint')).toContainText('暂不能进入正式评测')
  await page.locator('#attest').check()
  const doc = await download('#export', 'reviewed')
  expect(doc).toEqual({
    schema_id: 'qasper-labels-v1', batch_sha256: payload.batch_sha256, status: 'reviewed',
    rows: [
      { task_sha256: payload.questions[0].task_sha256, decision: 'confirmed', note: '记录' },
      { task_sha256: payload.questions[1].task_sha256, decision: 'issue', note: '复核意见\n第二段' },
      { task_sha256: payload.questions[2].task_sha256, decision: 'confirmed', note: '' },
    ],
  })
  expect(requests).toEqual([])
})

test('QASPER draft import is atomic, batch-bound and restores pending notes by question', async ({ page }, info) => {
  const { download, restore, requests, note } = await openPage(page, info)
  await note.fill('未审备注')
  await page.locator('#next').click()
  await page.locator('#confirmed').click()
  const draft = await download('#draft', 'draft')
  expect(draft.status).toBe('draft')
  expect(draft.rows[0]).toEqual({ task_sha256: payload.questions[0].task_sha256, decision: 'pending', note: '未审备注' })
  await page.reload()
  await restore({ ...draft, rows: [...draft.rows].reverse() })
  await expect(page.locator('#notice')).toContainText('草稿已导入')
  await expect(note).toHaveValue('未审备注')
  await expect(page.locator('#progress')).toHaveText('已审 1 / 3')
  await expect(page.locator('#attest')).toBeDisabled()
  const dialogs: string[] = []
  page.on('dialog', async dialog => { dialogs.push(dialog.type()); await dialog.dismiss() })
  const altered = structuredClone(draft)
  altered.rows[2].decision = true
  for (const invalid of [
    { ...draft, batch_sha256: 'e'.repeat(64) },
    { ...draft, status: 'reviewed' },
    { ...draft, rows: [draft.rows[0], draft.rows[0], draft.rows[2]] },
    altered,
  ]) {
    await note.fill('本机记录')
    await restore(invalid)
    await expect(page.locator('#notice')).toContainText('当前复核已保留')
    await expect(note).toHaveValue('本机记录')
    await expect(page.locator('#progress')).toHaveText('已审 1 / 3')
  }
  expect(dialogs).toEqual([])
  await restore(draft)
  await expect.poll(() => dialogs).toEqual(['confirm'])
  await expect(note).toHaveValue('本机记录')
  expect(requests).toEqual([])
})
