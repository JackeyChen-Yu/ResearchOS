import type { LibraryPaper } from './api'

export const paperLabels = {
  title: '论文标题',
  authors: '作者',
  status: '阅读状态',
  tags: '标签',
  notes: '阅读笔记',
}
export type Field = keyof typeof paperLabels
const keys = Object.keys(paperLabels) as Field[]
export type PaperDraft = Record<Field, string> & { status: LibraryPaper['status'] }

export function paperFields(paper: LibraryPaper): PaperDraft {
  return {
    title: paper.title, authors: (paper.authors ?? []).join('\n'), status: paper.status,
    tags: paper.tags.join('，'), notes: paper.notes,
  }
}

function uniqueTags(tags: string) {
  return [...new Set(tags.split(/[,，]/).map(tag => tag.trim()).filter(Boolean))]
}
function byline(value: string) {
  return value.split('\n').map(author => author.trim()).filter(Boolean)
}

export function changes(before: PaperDraft, draft: PaperDraft): Partial<LibraryPaper> {
  return {
    title: draft.title !== before.title ? draft.title : undefined,
    authors: draft.authors !== before.authors ? byline(draft.authors) : undefined,
    tags: draft.tags !== before.tags ? uniqueTags(draft.tags) : undefined,
    notes: draft.notes !== before.notes ? draft.notes : undefined,
    status: draft.status !== before.status ? draft.status : undefined,
  }
}

export function validateDraft(draft: PaperDraft): string {
  const authors = byline(draft.authors)
  if (authors.length > 100 || authors.some(name => Array.from(name).length > 200)) {
    return '最多可录入 100 位作者，每位不超过 200 字。'
  }
  const tags = uniqueTags(draft.tags)
  if (!draft.title.trim() || tags.length > 20 || tags.some(value => Array.from(value).length > 40)) {
    return '标题不能为空。最多可设置 20 个标签，每个不超过 40 字。'
  }
  return ''
}

// Compare each editable field with the exact base of the editor. Do not mix two
// independent rewrites of a notes field or apply it to a replacement PDF silently.
export function reconcile(base: LibraryPaper, draft: PaperDraft, current: LibraryPaper) {
  if (base.id !== current.id) throw new Error('论文记录不匹配')
  const before = paperFields(base)
  const saved = paperFields(current)
  const merged = { ...saved }
  const conflicts: Field[] = []
  const fileChanged = base.pdf_sha256 !== current.pdf_sha256
  for (const key of keys) {
    const normalize = (value: string) => key === 'tags' ? JSON.stringify(uniqueTags(value))
      : key === 'authors' ? JSON.stringify(byline(value)) : value.trim()
    const mine = normalize(draft[key])
    const theirs = normalize(saved[key])
    if (mine === normalize(before[key]) || mine === theirs) continue
    if (normalize(before[key]) !== theirs || (fileChanged && key === 'notes')) conflicts.push(key)
    Object.assign(merged, { [key]: draft[key] })
  }
  return { merged, conflicts, saved, fileChanged }
}
