import { readFileSync, writeFileSync } from 'node:fs'
import { pathToFileURL } from 'node:url'
import { expect, test, type Page, type TestInfo } from '@playwright/test'

// Synthetic UI fixtures only. Deliberately reverse the citation and evidence orders.
const question = '比较 A & B </script><i id="raw-question">甲</i>'
const excerpt = '方法 & 限制\n  𠮷 <b>引文</b> ' + 'x'.repeat(160)
const packets = [
  {
    review_id: '1'.repeat(20), question,
    claims: [{ claim_id: 'c1', kind: 'fact', text: '样例 <em>主张</em>', evidence_ids: ['e2', 'e1', 'absent'] }],
    evidence: [
      { evidence_id: 'e1', title: '第一篇', scope: 'abstract', text: '摘要原文' },
      { evidence_id: 'e2', title: '第二篇', scope: 'full_text', text: excerpt },
    ],
  },
  {
    review_id: '2'.repeat(20), question: '问题乙',
    claims: [{ claim_id: 'c2', kind: 'limitation', text: '缺少依据', evidence_ids: [] }], evidence: [],
  },
  { review_id: '3'.repeat(20), question: '问题丙', claims: [], evidence: [] },
]

async function openReview(page: Page, info: TestInfo) {
  const html = readFileSync(new URL('../../benchmarks/blind_review.html', import.meta.url), 'utf8')
  const payload = JSON.stringify({ batch_sha256: 'a'.repeat(64), packets })
    .replaceAll('<', '\\u003c').replaceAll('>', '\\u003e').replaceAll('&', '\\u0026')
  const path = info.outputPath('本机 盲审.local.html')
  writeFileSync(path, html.replace('__REVIEW_PAYLOAD__', () => payload))
  const outbound: string[] = []
  await page.context().setOffline(true)
  page.on('request', request => {
    if (/^https?:/i.test(request.url())) outbound.push(request.url())
  })
  page.on('websocket', socket => outbound.push(socket.url()))
  await page.goto(pathToFileURL(path).href)
  async function download(id: string) {
    const pending = page.waitForEvent('download')
    await page.locator(id).click()
    const file = await pending
    const target = info.outputPath(file.suggestedFilename())
    await file.saveAs(target)
    return readFileSync(target, 'utf8')
  }
  return { download, outbound, note: page.getByLabel('复核备注') }
}

test('offline blind review follows citations and exports only explicit boolean decisions', async ({ page }, info) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const { download, outbound, note } = await openReview(page, info)
  const citation = (i: number) => page.getByRole('button', { name: '主张 1 的证据 ' + i, exact: true })
  await expect(page.locator('#question')).toHaveText(question)
  await expect(page.locator('#claims')).toContainText('样例 <em>主张</em>')
  await expect(page.locator('#raw-question, #claims em')).toHaveCount(0)
  expect(await page.locator('body').innerText()).not.toMatch(/DeepSeek|GPT-\d|Judge|模型建议|规则判定/i)
  await expect(page.locator('#progress')).toHaveText('已评 0 / 3')
  await expect(page.locator('#clear')).toHaveAttribute('aria-pressed', 'true')
  await expect(page.locator('#fail')).toHaveAttribute('aria-pressed', 'false')
  await expect(page.locator('#export')).toBeDisabled()
  await citation(1).click()
  await expect(page.locator('#source')).toContainText('第二篇')
  await expect(page.locator('#excerpt')).toHaveJSProperty('textContent', excerpt)
  await expect(page.locator('#excerpt b')).toHaveCount(0)
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await citation(2).click()
  await expect(page.locator('#excerpt')).toHaveText('摘要原文')
  await citation(3).click()
  await expect(page.locator('#excerpt')).toContainText('未提供这条证据的原文')
  await expect(page.locator('#excerpt')).not.toContainText('摘要原文')

  const first = '核对 "原文"\n第二行\u0085甲\u2028乙\u2029丙'
  await note.fill(first)
  await expect(page.locator('#export')).toBeDisabled()
  await page.locator('#pass').click()
  await page.locator('#next').click()
  await expect(page.locator('#claims')).toContainText('未关联证据')
  await expect(note).toHaveValue('')
  await page.locator('#fail').click()
  await page.locator('#clear').click()
  await expect(page.locator('#progress')).toHaveText('已评 1 / 3')
  await page.locator('#fail').click()
  await note.fill('依据不足')
  await page.locator('#unreviewed').check()
  await expect(page.locator('#question')).toHaveText('问题丙')
  await expect(page.locator('#claims')).toContainText('本报告没有可复核的主张')
  await note.fill('暂存，尚未判定')
  await expect(page.locator('#progress')).toHaveText('已评 2 / 3')
  const lines = (await download('#export')).trimEnd().split(/\r?\n/)
  expect(lines.join('')).not.toMatch(/[\u0085\u2028\u2029]/)
  expect(lines.map(line => JSON.parse(line))).toEqual([
    { review_id: packets[0].review_id, success: true, note: first },
    { review_id: packets[1].review_id, success: false, note: '依据不足' },
  ])
  expect(outbound).toEqual([])
})

test('blind review restores a draft and rejects foreign or malformed rows without partial replacement', async ({ page }, info) => {
  const { download, outbound, note } = await openReview(page, info)
  const importDraft = (data: unknown) => page.locator('#resume').setInputFiles({
    name: 'draft.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify(data)),
  })
  await note.fill('待核对')
  await page.locator('#next').click()
  await page.locator('#fail').click()
  const draft = JSON.parse(await download('#draft'))
  expect(draft.rows[0]).toEqual({ review_id: packets[0].review_id, success: null, note: '待核对' })
  await page.reload()
  await expect(page.locator('#progress')).toHaveText('已评 0 / 3')
  await importDraft(draft)
  await expect(page.locator('#notice')).toContainText('草稿已导入')
  await expect(note).toHaveValue('待核对')
  await expect(page.locator('#clear')).toHaveAttribute('aria-pressed', 'true')
  await page.locator('#next').click()
  await expect(page.locator('#fail')).toHaveAttribute('aria-pressed', 'true')
  await page.locator('#prev').click()

  const dialogs: string[] = []
  page.on('dialog', async dialog => { dialogs.push(dialog.type()); await dialog.dismiss() })
  const malformed = structuredClone(draft)
  malformed.rows[2].success = 'false'
  for (const invalid of [{ ...draft, batch_sha256: 'b'.repeat(64) }, malformed]) {
    await note.fill('保留我的修改')
    await page.locator('#pass').click()
    await importDraft(invalid)
    await expect(page.locator('#notice')).toContainText('当前复核已保留')
    await expect(note).toHaveValue('保留我的修改')
    await expect(page.locator('#pass')).toHaveAttribute('aria-pressed', 'true')
    await expect(page.locator('#progress')).toHaveText('已评 2 / 3')
    await page.locator('#clear').click()
  }
  expect(dialogs).toEqual([])
  expect(outbound).toEqual([])
})
