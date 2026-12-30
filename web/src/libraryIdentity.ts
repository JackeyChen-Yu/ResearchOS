import type { LibraryPaper, Report } from './api'

type PdfRecord = Pick<LibraryPaper, 'id' | 'has_pdf' | 'pdf_sha256'>
type Entry = Pick<LibraryPaper, 'id' | 'title'>

export type FileLabels = ReadonlyMap<string, string>

// Never apply this to the stored title, the request, or an evidence check.
// Literal direction controls can reorder a page number or fingerprint.
export function displayTitle(title: string) {
  const text = title.replace(/[\u061c\u200e\u200f\u202a-\u202e\u2066-\u206f]/gu, '')
    .replace(/\r\n|[\n\r\v\f\u001c-\u001e\u0085\u2028\u2029]/gu, ' ')
  return text.trim() ? text : '未命名论文'
}

function titleKey(title: string) {
  return displayTitle(title).normalize('NFKC').trim().replace(/\s+/gu, ' ')
    .toLowerCase().replaceAll('ß', 'ss').replaceAll('ς', 'σ')
}

function digest(item: PdfRecord) {
  return item.has_pdf && item.pdf_sha256 && /^[a-f0-9]{64}$/.test(item.pdf_sha256) ? item.pdf_sha256 : ''
}

// Resolve against the complete catalog, even if a filter or draft only shows
// one namesake. These are display labels, never titles, IDs or version pins.
export function fileLabels(catalog: readonly (PdfRecord & Entry)[], selectedTitles: string[] = []): FileLabels {
  const selected = selectedTitles.map(titleKey)
  const names = new Map<string, PdfRecord[]>()
  for (const item of catalog) {
    const title = titleKey(item.title)
    const group = names.get(title)
    if (group) group.push(item)
    else names.set(title, [item])
  }
  const labels = new Map<string, string>()
  for (const [title, group] of names) {
    if (group.length < 2 && selected.indexOf(title) === selected.lastIndexOf(title)) continue
    const keys = group.map(item => digest(item) || item.id)
    // The store enforces distinct digests. Fall back to record IDs for
    // legacy catalogs with repeated files, and extend a colliding prefix.
    const fallback = new Set(keys).size < keys.length
    if (fallback) group.forEach((item, i) => { keys[i] = item.id })
    let length = 8
    while (length < 64 && new Set(keys.map(key => key.slice(0, length))).size < group.length) length += 4
    group.forEach((item, i) => {
      const kind = !fallback && digest(item) ? '原件 ' : '条目 '
      labels.set(item.id, kind + keys[i].slice(0, length))
    })
  }
  return labels
}

export function displayName(item: Entry, labels: FileLabels) {
  return labeledTitle(item.title, labels.get(item.id))
}

export function labeledTitle(title: string, label?: string) {
  return displayTitle(title) + (label ? ' · ' + label : '')
}

// A report has no access to the current catalog. Use only explicit archived
// title/digest pairs. Repeated references do not imply multiple files, and
// library_titles alone never establishes which file a title belongs to.
export function reportFileLabels(report: Report): FileLabels {
  const versions = new Map<string, string>()
  function add(title?: string | null, sha?: string | null) {
    if (title && sha && /^[a-f0-9]{64}$/.test(sha)) versions.set(sha, title)
  }
  for (const { source } of report.references) {
    if (source.library_id) add(source.title, source.content_hash)
  }
  for (const p of report.study_papers ?? []) {
    if (p.status === 'local' || p.status === 'downloaded') add(p.title, p.sha256)
  }
  for (const p of report.comparison?.papers ?? []) add(p.title, p.sha256)
  return fileLabels(Array.from(versions, ([id, title]) => ({ id, title, has_pdf: true, pdf_sha256: id })),
    report.library_titles ?? [])
}

export function alreadyImported(catalog: readonly PdfRecord[], result: PdfRecord) {
  return !!digest(result) &&
    catalog.some(item => item.id === result.id && item.has_pdf && item.pdf_sha256 === result.pdf_sha256)
}
