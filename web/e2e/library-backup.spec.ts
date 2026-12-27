import { expect, test } from '@playwright/test'

test('local backup restores a saved PDF and notes, never overwrites a changed record', async ({ page }, info) => {
  await page.setContent('<h1>Local backup fixture</h1>')
  const pdf = await page.pdf()
  const requests: string[] = []
  page.on('request', req => {
    if (req.method() === 'POST' && req.url().includes('/restore')) {
      requests.push(new URL(req.url()).pathname)
    }
  })
  const button = (name: string) => page.getByRole('button', { name, exact: true })
  await page.goto('/')
  await button('论文库').click()
  await expect(button('导入 PDF')).toBeEnabled()
  await page.getByLabel('导入 PDF', { exact: true }).setInputFiles({
    name: 'LibraryBackup56.pdf', mimeType: 'application/pdf', buffer: pdf,
  })
  await expect(page.getByLabel('论文标题', { exact: true })).toHaveValue('LibraryBackup56')
  const paper = (await (await page.request.get('/api/library')).json())
    .find((item: { title: string }) => item.title === 'LibraryBackup56')
  const path = '/api/library/' + paper.id
  await page.getByLabel('阅读笔记').fill('本机备份笔记 📚')
  await expect(button('备份与恢复')).toBeDisabled()
  await button('保存修改').click()
  await button('备份与恢复').click()
  const dialog = page.getByRole('dialog', { name: '备份与恢复', exact: true })
  await expect(dialog).toContainText('未加密')
  const downloading = page.waitForEvent('download')
  await dialog.getByText('下载论文库备份').click()
  const saved = await downloading
  expect(saved.suggestedFilename()).toMatch(/^ResearchOS-library-.*\.zip$/)
  const file = info.outputPath('test-library.zip')
  await saved.saveAs(file)
  await button('完成').click()
  await button('删除论文').click()
  await button('确认删除').click()
  await expect(button('LibraryBackup56')).toHaveCount(0)
  await button('备份与恢复').click()
  const pick = dialog.getByLabel('选择论文库备份')
  await expect(button('选择备份文件')).toBeEnabled()
  await pick.setInputFiles(file)
  await expect(dialog.getByText('将新增 1 篇')).toBeVisible()
  expect((await page.request.get(path)).status()).toBe(404)
  await button('取消').click()
  expect(requests).toEqual(['/api/library/restore/preview'])
  const filter = page.getByLabel('搜索论文')
  await filter.fill('no-paper-matches-this-filter')
  await button('备份与恢复').click()
  await expect(button('选择备份文件')).toBeEnabled()
  await pick.setInputFiles(file)
  await button('确认新增 1 篇').click()
  await expect(dialog.getByRole('status')).toContainText('已恢复 1 篇')
  await button('完成').click()
  await expect(filter).toHaveValue('')
  await button('LibraryBackup56').click()
  await expect(page.getByLabel('阅读笔记')).toHaveValue('本机备份笔记 📚')
  expect((await (await page.request.get(path + '/pdf')).body()).equals(pdf)).toBe(true)
  expect((await page.request.patch(path, { data: { notes: 'updated elsewhere' } })).ok()).toBe(true)
  await page.setViewportSize({ width: 395, height: 780 })
  await page.emulateMedia({ colorScheme: 'dark' })
  await button('备份与恢复').click()
  await expect(button('选择备份文件')).toBeEnabled()
  await pick.setInputFiles(file)
  await expect(dialog.getByRole('status')).toContainText('1 篇冲突')
  await dialog.getByText(/查看将跳过的冲突条目/).click()
  await expect(dialog.getByRole('listitem')).toContainText('LibraryBackup56')
  await expect(dialog.getByRole('listitem')).toContainText('同一条目有不同保存版本')
  await expect(dialog).not.toContainText('updated elsewhere')
  await expect(dialog.getByText(/确认新增/)).toHaveCount(0)
  expect(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth)).toBe(true)
  await page.screenshot({ path: info.outputPath('backup-dark.png') })
  await page.keyboard.press('Escape')
  expect((await (await page.request.get(path)).json()).notes).toBe('updated elsewhere')
  expect(requests.filter(p => p === '/api/library/restore')).toHaveLength(1)
  await page.request.delete(path)
})

test('invalid backup never submits a restore', async ({ page }) => {
  await page.goto('/')
  await page.getByRole('button', { name: '论文库', exact: true }).click()
  await page.getByRole('button', { name: '备份与恢复', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '备份与恢复', exact: true })
  await expect(dialog.getByText('选择备份文件')).toBeEnabled()
  await dialog.getByLabel('选择论文库备份').setInputFiles({
    name: 'bad.zip', mimeType: 'application/zip', buffer: Buffer.from('invalid'),
  })
  await expect(dialog.getByRole('alert')).toContainText('校验值不正确')
  await expect(dialog.getByText(/确认新增/)).toHaveCount(0)
})

test('an intervening edit invalidates restore and requires a fresh preview', async ({ page }) => {
  const add = async (title: string) => {
    await page.setContent('<h1>' + title + '</h1>')
    const res = await page.request.post('/api/library/import?title=' + title, {
      headers: { 'Content-Type': 'application/pdf' }, data: await page.pdf(),
    })
    expect(res.ok()).toBe(true)
    return '/api/library/' + (await res.json()).id
  }
  const missing = await add('RestoreMissing56')
  const changed = await add('RestoreChanged56')
  try {
    const preview = await (await page.request.get('/api/library/backup')).json()
    const backup = await page.request.get('/api/library/export?format=backup&revision=' + preview.revision)
    expect(backup.ok()).toBe(true)
    const file = { name: 'restore.zip', mimeType: 'application/zip', buffer: await backup.body() }
    expect((await page.request.delete(missing)).ok()).toBe(true)
    await page.goto('/')
    const button = (name: string) => page.getByRole('button', { name, exact: true })
    await button('论文库').click()
    await button('备份与恢复').click()
    const dialog = page.getByRole('dialog', { name: '备份与恢复' })
    const pick = dialog.getByLabel('选择论文库备份')
    await expect(button('选择备份文件')).toBeEnabled()
    await pick.setInputFiles(file)
    await expect(button('确认新增 1 篇')).toBeEnabled()
    expect((await page.request.patch(changed, { data: { notes: 'keep this edit' } })).ok()).toBe(true)
    await button('确认新增 1 篇').click()
    await expect(dialog.getByRole('alert')).toContainText('重新预览')
    await expect(button('确认新增 1 篇')).toHaveCount(0)
    await expect(dialog.getByText('下载论文库备份')).toHaveCount(0)
    expect((await page.request.get(missing)).status()).toBe(404)
    await pick.setInputFiles(file)
    await expect(dialog.getByRole('status')).toContainText('1 篇冲突')
    await button('确认新增 1 篇').click()
    await expect(dialog.getByRole('status')).toContainText('已恢复 1 篇')
    expect((await page.request.get(missing)).ok()).toBe(true)
    expect((await (await page.request.get(changed)).json()).notes).toBe('keep this edit')
  } finally {
    await page.request.delete(missing)
    await page.request.delete(changed)
  }
})
