import { spawnSync } from 'node:child_process'
import { readFileSync, writeFileSync } from 'node:fs'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { expect, test } from '@playwright/test'

function python(args: string[], status = 0) {
  const result = spawnSync('uv', ['run', '--frozen', 'python', ...args], {
    cwd: fileURLToPath(new URL('../../', import.meta.url)),
    env: { ...process.env, UV_OFFLINE: '1', UV_NO_SYNC: '1', PYTHONUTF8: '1', LLM_API_KEY: '' },
    encoding: 'utf8',
  })
  if (result.error) throw result.error
  expect(result.status, result.stderr).toBe(status)
  return result.stdout
}

test('local PDF annotations preserve exact anchors and only reviewed exports pass the checker', async ({ page }, info) => {
  const source = info.outputPath('case.json')
  const alpha = info.outputPath('Alpha.pdf')
  const beta = info.outputPath('Beta.pdf')
  const workspace = info.outputPath('标注 测试.local.html')
  python(['-c', String.raw`
import json, sys
from hashlib import sha256
from pathlib import Path
sys.path.insert(0, "tests")
from test_pdf_research import pdf
papers = []
for i, title in enumerate(("Alpha", "Beta")):
    raw = pdf(f"Intro {title}  feedback\nContext end")
    Path(sys.argv[i + 2]).write_bytes(raw)
    papers.append(dict(title=title, arxiv=f"0000.000{i}v2", sha256=sha256(raw).hexdigest()))
case = dict(id="browser-test", question="合成样例能否直接比较？", papers=papers)
Path(sys.argv[1]).write_text(json.dumps(case, ensure_ascii=False), encoding="utf-8")
`, source, alpha, beta])
  const checker = ['benchmarks/check_pdf_annotations.py', '--case', source, '--pdf', alpha, '--pdf', beta]
  python([...checker, '--workspace', workspace])

  const outbound: string[] = []
  await page.context().setOffline(true)
  page.on('request', request => {
    if (/^https?:/i.test(request.url())) outbound.push(request.method() + ' ' + request.url())
  })
  page.on('websocket', socket => outbound.push(socket.url()))
  await page.goto(pathToFileURL(workspace).href)
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  const content = page.getByLabel('标注内容', { exact: true })
  const confirm = page.getByLabel('已逐条人工核对')
  const submit = button('导出人工标注')
  const excerpt = (name: string) => `${name}  feedback\nContext`
  async function cite(name: string) {
    const text = page.locator('#page-text')
    await expect(text).toHaveJSProperty('textContent', `Intro ${excerpt(name)} end`)
    await text.focus()
    await text.evaluate((element, quote) => {
      const node = element.firstChild!
      const start = node.textContent!.indexOf(quote)
      window.getSelection()!.setBaseAndExtent(node, start, node, start + quote.length)
    }, excerpt(name))
    await button('收录选区').click()
  }
  async function download(name: string, path: string) {
    const pending = page.waitForEvent('download')
    await button(name).click()
    await (await pending).saveAs(path)
    return JSON.parse(readFileSync(path, 'utf8'))
  }

  await expect(submit).toBeDisabled()
  await content.fill('甲文的反馈')
  await cite('Alpha')
  await button('标注第 2 条事实').click()
  await content.fill('乙文的反馈')
  await cite('Beta')
  await button('标注第 1 条条件').click()
  await content.fill('合成样例的条件不同')
  await page.getByLabel('能否直接比较').selectOption('false')
  await button('论文 A').click()
  await cite('Alpha')
  await page.getByLabel('复核人代号').fill('browser-test-only')
  await expect(confirm).toBeDisabled()
  await button('论文 B').click()
  await cite('Beta')
  await expect(confirm).toBeEnabled()
  await expect(submit).toBeDisabled()
  const draft = info.outputPath('draft.json')
  expect((await download('保存草稿', draft)).status).toBe('draft')
  python([...checker, '--annotations', draft], 2)

  await page.reload()
  await page.getByLabel('载入草稿').setInputFiles(draft)
  await expect(content).toHaveValue('甲文的反馈')
  await expect(submit).toBeDisabled()
  await confirm.check()
  const reviewed = info.outputPath('reviewed.json')
  const data = await download('导出人工标注', reviewed)
  const anchor = (name: string) => ({ page: 1, start: 6, end: 6 + excerpt(name).length, quote: excerpt(name) })
  expect(data).toMatchObject({
    case: { question: '合成样例能否直接比较？' }, status: 'human_reviewed', reviewer_id: 'browser-test-only',
    facts: [
      { text: '甲文的反馈', evidence: [anchor('Alpha')] },
      { text: '乙文的反馈', evidence: [anchor('Beta')] },
    ],
    conditions: [{ text: '合成样例的条件不同', comparable: false }],
  })
  const receipt = JSON.parse(python([...checker, '--annotations', reviewed]))
  expect(receipt).toMatchObject({
    scope: 'anchors_only', papers: 2, facts: 2, conditions: 1, anchors: 4, unique_excerpts: 2,
  })
  expect(outbound).toEqual([])
})

test('local annotation uses code point offsets and rejects a stale draft without editing current work', async ({ page }, info) => {
  const workspace = info.outputPath('unicode.local.html')
  const ui = readFileSync(new URL('../../benchmarks/pdf_annotation.html', import.meta.url), 'utf8')
  const payload = {
    template: {
      extraction_version: 1,
      case: { id: 'test', question: 'Test', papers: [
        { title: 'One', arxiv: 'a' }, { title: 'Two', arxiv: 'b' }, { title: 'Three', arxiv: 'c' },
      ] },
    },
    pages: { a: ['', '📄 A🧪样例'], b: ['Two'], c: ['Three'] },
  }
  writeFileSync(workspace, ui.replace('__RESEARCHOS_ANNOTATION_DATA__', JSON.stringify(payload)))
  await page.context().setOffline(true)
  await page.goto(pathToFileURL(workspace).href)
  await expect(page.locator('#page-text')).toContainText('没有可提取')
  await page.getByLabel('在当前论文查找').fill('🧪样例')
  await page.getByRole('button', { name: '下一处' }).click()
  await expect(page.getByLabel('物理页码')).toHaveValue('2')
  await expect(page.locator('#selection')).toContainText('[3, 6)')
  await page.getByRole('button', { name: '收录选区' }).click()
  await expect(page.locator('#evidence')).toContainText('🧪样例')
  const pending = page.waitForEvent('download')
  await page.getByRole('button', { name: '保存草稿' }).click()
  const draft = info.outputPath('unicode.draft.json')
  await (await pending).saveAs(draft)
  const data = JSON.parse(readFileSync(draft, 'utf8'))
  expect(data.facts[0].evidence[0]).toEqual({ arxiv: 'a', page: 2, start: 3, end: 6, quote: '🧪样例' })
  await page.getByRole('button', { name: '标注第 3 条事实' }).click()
  await page.getByLabel('标注内容').fill('keep my work')
  data.facts[0].evidence[0].quote = 'stale'
  writeFileSync(draft, JSON.stringify(data))
  await page.getByLabel('载入草稿').setInputFiles(draft)
  await expect(page.getByRole('status')).toContainText('无法载入')
  await expect(page.getByLabel('标注内容')).toHaveValue('keep my work')
  await expect(page.getByRole('button', { name: '导出人工标注' })).toBeDisabled()
})
