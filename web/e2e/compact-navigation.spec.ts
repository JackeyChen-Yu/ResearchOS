import { expect, test, type Page } from '@playwright/test'

const paper = {
  id: 'a'.repeat(32), title: 'A paper title that wraps on a narrow screen · 1904.09675v3',
  arxiv_id: '1904.09675v3', doi: '10.0000/' + 'longidentifier'.repeat(4), tags: ['VeryLongTag'.repeat(3)],
  has_pdf: true, pdf_bytes: 10000, pdf_sha256: '1'.repeat(64), page: 1, status: 'reading', notes: '',
  published_at: '2025-01-09',
}
const button = (page: Page, name: string) => page.getByRole('button', { name, exact: true })
const dimensions = [[320, 640], [360, 720], [390, 844], [414, 896]] as const

async function open(page: Page) {
  const writes: string[] = []
  await page.route('**/*', route => {
    const request = route.request(), url = new URL(request.url())
    if (url.hostname !== '127.0.0.1') return route.abort()
    if (request.method() !== 'GET') {
      writes.push(url.pathname)
      return route.abort()
    }
    if (url.pathname === '/api/preferences') return route.fulfill({ json: {
      model: '', provider: 'compatible', base_url: 'https://fixture.invalid', has_key: false,
      editable: true, arxiv_enabled: true, openalex_enabled: false,
    } })
    if (url.pathname === '/api/library') return route.fulfill({ json: [paper] })
    if (url.pathname === '/api/runs') return route.fulfill({ json: [] })
    return route.continue()
  })
  await page.goto('/')
  await expect(button(page, '设置')).toHaveAttribute('aria-current', 'page')
  return writes
}

for (const [width, height] of dimensions) test('compact keyboard navigation at ' + width, async ({ page }) => {
  await page.setViewportSize({ width, height })
  const writes = await open(page)
  const sidebar = page.locator('#workbench-sidebar')
  const nav = sidebar.locator('nav button')
  const fits = async () => expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  for (const colorScheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme })
    await expect(nav).toHaveText(['新建研究', '研究历史', '论文库', '设置'])
    const bounds = await nav.evaluateAll(items => items.map(el => {
      const rect = el.getBoundingClientRect()
      return { x: rect.left, y: rect.top, w: rect.width, h: rect.height, fits: el.scrollWidth <= el.clientWidth + 1 }
    }))
    expect(new Set(bounds.map(rect => rect.y)).size).toBe(1)
    expect(bounds.every(rect => rect.w >= 60 && rect.h >= 44 && rect.fits)).toBe(true)
    expect(bounds.every((r, i) => !i || r.x > bounds[i - 1].x + bounds[i - 1].w)).toBe(true)
    await fits()
    await button(page, 'ResearchOS 首页').focus()
    for (const item of await nav.all()) {
      await page.keyboard.press('Tab')
      await expect(item).toBeFocused()
      await expect(item).toBeInViewport({ ratio: 1 })
      await expect(item).toHaveCSS('outline-style', 'solid')
    }
    await page.keyboard.press('Shift+Tab')
    await expect(button(page, '论文库')).toBeFocused()
    await page.keyboard.press('Enter')
    await expect(button(page, '论文库')).toHaveAttribute('aria-current', 'page')
    const result = button(page, paper.title)
    await result.press('Enter')
    await expect(result).toHaveAttribute('aria-pressed', 'true')
    const read = button(page, '阅读 PDF')
    await expect(read).toBeFocused()
    await expect(read).toBeInViewport({ ratio: 1 })
    const editor = page.getByRole('region', { name: '论文详情' })
    await expect(editor).toContainText('arXiv · ' + paper.arxiv_id)
    await expect(editor).toContainText('在读')
    await expect(editor).toContainText(paper.published_at)
    const labels = page.locator('.result strong, .result .tag-row > *, .identity h2, .identity .muted, .identity .tag')
    expect(await labels.evaluateAll(items => items.filter(item =>
      item.scrollWidth > item.clientWidth + 1 || item.scrollHeight > item.clientHeight + 1
    ).map(item => item.textContent))).toEqual([])
    const controls = editor.locator('.files > .control-actions').first()
    const boxes = await controls.locator(':scope > *').evaluateAll(items => items.map(item => {
      const rect = item.getBoundingClientRect()
      return { top: rect.top, height: rect.height, fits: item.scrollWidth <= item.clientWidth + 1 }
    }))
    expect(boxes).toHaveLength(3)
    expect(boxes.every(box => box.height >= 44 && box.top === boxes[0].top && box.fits)).toBe(true)
    await fits()
    await button(page, '隐藏边栏').press('Enter')
    await expect(sidebar).toBeHidden()
    await button(page, '显示边栏').press('Enter')
    await expect(sidebar).toBeVisible()
    await button(page, '研究历史').press('Enter')
    await expect(button(page, '研究历史')).toHaveAttribute('aria-current', 'page')
    await fits()
    await button(page, '新建研究').press('Enter')
    await expect(button(page, '新建研究')).toHaveAttribute('aria-current', 'page')
    const modes = await page.locator('.research-outputs .mode-button').evaluateAll(items =>
      items.map(item => item.getBoundingClientRect().top))
    expect(new Set(modes).size).toBe(1)
    await fits()
    await button(page, '设置').press('Enter')
    await expect(button(page, '设置')).toHaveAttribute('aria-current', 'page')
  }
  expect(writes).toEqual([])
})

test('wide screens keep the vertical navigation and settings at the bottom', async ({ page }) => {
  await page.setViewportSize({ width: 1366, height: 900 })
  const writes = await open(page)
  const positions = await page.locator('#workbench-sidebar nav button').evaluateAll(items =>
    items.map(el => ({ x: el.getBoundingClientRect().left, y: el.getBoundingClientRect().top })))
  expect(new Set(positions.map(position => position.x)).size).toBe(1)
  expect(positions[3].y - positions[2].y).toBeGreaterThan(400)
  expect(writes).toEqual([])
})
