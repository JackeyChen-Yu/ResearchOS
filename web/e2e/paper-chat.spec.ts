import { expect, test } from '@playwright/test'

test('reader navigates by thumbnail, outline and chat citations, and keeps notes private', async ({ page }, info) => {
  const title = 'Evaluating Retrieval Across Long Documents'
  await page.setViewportSize({ width: 1440, height: 928 })
  await page.setContent(`
    <style>
      @page { margin: .77in .8in; }
      body { font: 11pt/1.46 Georgia,serif; color: #172033; }
      h1 { font-size: 23pt; line-height: 1.2; margin: 36px 0 16px; }
      header { font: 10pt Arial; letter-spacing: 2px; border-bottom: 1px solid; padding-bottom: 8px; }
      section + section { break-before: page; }
      p { text-align: justify; }
      h2 { font-size: 15pt }
      main { column-count: 2; column-gap: 28px; }
    </style>
    ${[title, 'Experimental Design', 'Results and Discussion'].map((heading, i) => `
      <section>
        <header>INFORMATION RETRIEVAL &nbsp; / &nbsp; RESEARCH NOTE &nbsp; 0${i+1}</header>
        <h1>${heading}</h1>
        <i>Reading Systems Group</i>
        <h2>${i ? 'Analysis' : 'Abstract'}</h2>
        <p>How does the position of a passage affect its retrieval? We compare a fixed context
        window with a page-aware retrieval method on documents of varying lengths. Preserving
        page references allows readers to check the evidence for each answer in context.</p>
        <h2>${i+1} &nbsp; ${['Introduction', 'Methods', 'Findings'][i]}</h2>
        <main>${Array(3).fill(`<p>A reader looking for a specific result may need to consult several
          parts of the document. The opening sections describe the hypothesis, while the final
          pages often contain the measurements required to evaluate it.</p>
          <p>We divide each paper into individual pages and record the original location of
          each passage. We then compare the retrieved results across three groups.</p>`).join('')}</main>
      </section>`).join('')}`)
  const file = await page.pdf({ outline: true, tagged: true })
  const imported = await page.request.post('/api/library/import?title=' + encodeURIComponent(title), {
    data: file, headers: { 'Content-Type': 'application/pdf' },
  })
  const paper = await imported.json()
  const revision = 'a'.repeat(32)
  const requests: unknown[] = []
  await page.route('**/api/preferences', async route => {
    const profile = await (await route.fetch()).json()
    return route.fulfill({ json: { ...profile, model: 'deepseek-chat', revision, has_key: true } })
  })
  const question = '这篇论文解决了什么问题？'
  const answer = '作者研究了段落在长文中的位置如何影响检索效果。[p.1]\n\n论文比较了固定窗口和按页检索两种方法，并保留页码，方便读者核对证据。[p.3]'
  await page.route('**/api/library/*/chat', route => {
    const request = route.request()
    expect(request.headers()['x-researchos-pdf']).toBe(paper.pdf_sha256)
    expect(request.headers()['x-researchos-connection']).toBe(revision)
    requests.push(request.postDataJSON())
    return route.fulfill({ json: {
      model: 'deepseek-chat', answer, pages: [1, 3], sampled: false, readable_pages: 3, total_pages: 3,
    } })
  })
  const btn = (name: string) => page.getByRole('button', { name, exact: true })
  const number = page.getByLabel('阅读页码')
  await page.goto('/')
  await btn('论文库').click()
  await btn(title).click()
  await btn('阅读 PDF').click()
  await expect(number).toHaveText('第 1 / 3 页')
  await btn('转到第 2 页').click()
  await expect(number).toHaveText('第 2 / 3 页')
  await btn('目录').click()
  await btn('Abstract').click()
  await expect(number).toHaveText('第 1 / 3 页')
  await btn('页缩略图').click()
  await btn('阅读侧栏').click()
  await expect(btn('转到第 2 页')).toBeVisible()
  await expect(btn('对话')).toBeHidden()
  await btn('阅读侧栏').click()
  const notes = page.getByLabel('阅读笔记')
  await notes.fill('private draft')
  await btn('对话').click()
  await btn(question).click()
  expect(requests).toHaveLength(0)
  await btn('发送问题').click()
  await expect(btn('查看第 3 页')).toBeVisible()
  await expect(page.locator('[data-page="1"] .textLayer')).toContainText('Retrieval')
  await page.screenshot({ path: info.outputPath('reader.png') })
  await btn('查看第 3 页').click()
  await expect(number).toHaveText('第 3 / 3 页')
  await btn('加入笔记').click()
  await expect(notes).toHaveValue('private draft\n\n' + question + '\n' + answer)
  await btn('对话').click()
  const input = page.getByLabel('论文提问')
  await input.fill('如何比较？')
  await input.press('Enter')
  await expect(btn('查看第 3 页')).toHaveCount(2)
  expect(requests).toEqual([
    { allow_external: true, question, history: [] },
    { allow_external: true, question: '如何比较？', history: [{ question, answer }] },
  ])
  await input.fill('下一轮')
  await btn('返回列表').click()
  await btn('阅读 PDF').click()
  await expect(input).toHaveValue('下一轮')
  await btn('清空论文对话').click()
  await btn('确认清空').click()
  await expect(btn('查看第 3 页')).toHaveCount(0)
  await page.setViewportSize({ width: 390, height: 844 })
  await btn('打开论文对话').click()
  await expect(input).toBeInViewport()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.request.delete('/api/library/' + paper.id)
})

test('a disconnected reader keeps drafts local, even when the PDF disappears', async ({ page }) => {
  await page.setContent('<p>Temporary local paper</p>')
  const paper = await (await page.request.post('/api/library/import?title=LocalChat', {
    data: await page.pdf(), headers: { 'Content-Type': 'application/pdf' },
  })).json()
  const sends: string[] = []
  await page.route('**/api/library/*/chat', route => {
    sends.push(route.request().url())
    return route.abort()
  })
  const btn = (name: string) => page.getByRole('button', { name, exact: true })
  await page.goto('/')
  await btn('论文库').click()
  await btn('LocalChat').click()
  await btn('阅读 PDF').click()
  await btn('对话').click()
  await expect(btn('连接模型')).toBeVisible()
  const input = page.getByLabel('论文提问')
  await input.fill('private question')
  await input.press('Enter')
  await expect(input).toHaveValue('private question')
  expect(sends).toEqual([])
  await btn('返回列表').click()
  await page.request.delete('/api/library/' + paper.id)
  await btn('刷新论文库').click()
  await btn('本窗口解读 · 1').click()
  await expect(page.getByLabel('解读记录 1')).toHaveValue('private question')
  await btn('清除这条解读').click()
  await btn('确认清除').click()
  await expect(btn('本窗口解读 · 1')).toHaveCount(0)
})
