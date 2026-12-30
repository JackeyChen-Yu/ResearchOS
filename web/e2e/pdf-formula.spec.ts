import { createHash } from 'node:crypto'
import { expect, test } from '@playwright/test'

const record = '<latexit sha1_base64="' + 'A'.repeat(27) + '=">' + 'abcd'.repeat(90) + '</latexit>'

// A real PDF content stream with a microscopic hidden record between printed
// lines. Browser print-to-PDF can discard subpixel glyphs entirely.
function fixture() {
  const stream = [
    'BT /F 16 Tf 72 720 Td (Visible equation x = y) Tj ET',
    'BT /F 0.000001 Tf 72 700 Td (' + record + ') Tj ET',
    'BT /F 16 Tf 72 680 Td (Second line) Tj ET',
  ].join('\n')
  const objects = [
    '<< /Type /Catalog /Pages 2 0 R >>',
    '<< /Type /Pages /Count 1 /Kids [3 0 R] >>',
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F 5 0 R >> >> >>',
    '<< /Length ' + stream.length + ' >>\nstream\n' + stream + '\nendstream',
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
  ]
  let file = '%PDF-1.4\n'
  let index = 'xref\n0 6\n0000000000 65535 f \n'
  objects.forEach((object, i) => {
    index += String(file.length).padStart(10, '0') + ' 00000 n \n'
    file += (i + 1) + ' 0 obj\n' + object + '\nendobj\n'
  })
  return Buffer.from(file + index + 'trailer\n<< /Root 1 0 R /Size 6 >>\nstartxref\n' + file.length + '\n%%EOF\n')
}

test('formula metadata stays available without changing visible PDF text, selection, search or citation anchors', async ({ page }) => {
  const pdf = fixture()
  const digest = createHash('sha256').update(pdf).digest('hex')
  const paper = { id: 'b'.repeat(32), title: 'Formula test', has_pdf: true, pdf_sha256: digest,
    page: 1, notes: '', tags: [], status: 'reading', pdf_bytes: pdf.length }
  const excerpt = 'Visible equation x = y\n' + record + '\nSecond line'
  const writes: string[] = []
  await page.route('**/*', route => {
    const request = route.request(), url = new URL(request.url())
    if (url.hostname !== '127.0.0.1') return route.abort()
    if (url.pathname === '/api/library/search') {
      return route.fulfill({ json: { pages: 1, total_pages: 1, hits: [{ paper_id: paper.id, sha256: digest,
        title: paper.title, page: 1, start: 0, end: excerpt.length, excerpt, matched_terms: [] }] } })
    }
    if (request.method() !== 'GET') {
      writes.push(url.pathname)
      return route.abort()
    }
    if (url.pathname === '/api/library') return route.fulfill({ json: [paper] })
    if (url.pathname === '/api/library/' + paper.id + '/pdf') {
      expect(url.searchParams.get('sha256')).toBe(digest)
      return route.fulfill({ body: pdf, contentType: 'application/pdf' })
    }
    return route.continue()
  })
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await page.goto('/')
  await button('论文库').click()
  await button(paper.title).click()
  await button('全文研究').click()
  await page.getByLabel('全文关键词').fill('equation')
  await button('查找').click()
  const hit = page.locator('.hit')
  await expect(hit).toContainText('〔公式编码〕')
  await expect(hit).not.toContainText('sha1_base64')
  await hit.click()
  const preview = page.getByRole('dialog', { name: '查看 PDF 原页' })
  await expect(preview).toContainText('跳过本页 1 段 LaTeXiT')
  await expect(preview).toContainText('蓝色标出第 1 页')
  const lines = preview.locator('.citation-line')
  expect((await lines.allTextContents()).join('')).not.toContain('latexit')
  const visible = lines.filter({ hasText: /equation/ }).first()
  await visible.evaluate(el => window.getSelection()?.selectAllChildren(el))
  const raw = button('查看原始文本')
  await expect(raw).toBeDisabled()
  expect(await page.evaluate(() => window.getSelection()?.toString())).toContain('equation')
  await page.evaluate(() => window.getSelection()?.removeAllRanges())
  await raw.click()
  const original = page.getByRole('dialog', { name: 'PDF 原始文本' })
  await expect(original.locator('pre')).toContainText(record)
  await button('关闭原始文本').click()
  await button('搜索全文').click()
  const field = page.getByLabel('搜索关键词')
  await field.fill('sha1_base64')
  await field.press('Enter')
  await expect(page.getByRole('search')).toContainText('无匹配页')
  await field.fill('Second line')
  await field.press('Enter')
  await expect(preview.locator('.current-match').first()).toBeInViewport()
  await field.press('Escape')
  await preview.locator('summary').first().click()
  const passage = preview.locator('details p').first()
  await expect(passage).not.toContainText('sha1_base64')
  await passage.evaluate(el => window.getSelection()?.selectAllChildren(el))
  const show = preview.getByRole('button', { name: /显示原始片段/ })
  await expect(show).toBeDisabled()
  await page.evaluate(() => window.getSelection()?.removeAllRanges())
  await show.click()
  await expect(passage).toHaveJSProperty('textContent', excerpt)
  expect(writes).toEqual([])
})
