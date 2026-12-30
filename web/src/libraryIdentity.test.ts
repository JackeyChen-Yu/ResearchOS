import { describe, expect, it } from 'vitest'
import { alreadyImported, displayName, displayTitle, fileLabels, reportFileLabels } from './libraryIdentity'
import type { Report } from './api'

const first = { title: 'Paper  v3', id: 'a'.repeat(32), has_pdf: true, pdf_sha256: '1'.repeat(64) }
const second = { ...first, title: 'Ｐaper v3', id: 'b'.repeat(32), pdf_sha256: '2'.repeat(64) }
const unique = { ...first, title: 'Paper v4', id: 'c'.repeat(32), pdf_sha256: '3'.repeat(64) }

describe('local file identity', () => {
  it('distinguishes namesakes without changing titles or relying on current order', () => {
    const catalog = [first, second, unique]
    const original = structuredClone(catalog)
    const labels = fileLabels(catalog)
    expect(displayName(first, labels)).toBe('Paper  v3 · 原件 11111111')
    expect(displayName(second, labels)).toBe('Ｐaper v3 · 原件 22222222')
    expect(displayName(unique, labels)).toBe('Paper v4')
    expect(fileLabels([...catalog].reverse())).toEqual(labels)
    expect(catalog).toEqual(original)
  })

  it('extends colliding prefixes and handles missing or reused digests without false file labels', () => {
    const other = { ...second, pdf_sha256: '1'.repeat(8) + '2'.repeat(56) }
    const labels = fileLabels([first, other])
    expect(labels.get(first.id)).toBe('原件 111111111111')
    expect(labels.get(other.id)).toBe('原件 111111112222')
    expect(fileLabels([first, { ...other, has_pdf: false }]).get(other.id)).toBe('条目 bbbbbbbb')
    expect(fileLabels([first, { ...other, pdf_sha256: null }]).get(other.id)).toBe('条目 bbbbbbbb')
    expect(fileLabels([first, { ...other, pdf_sha256: first.pdf_sha256 }]).get(first.id)).toBe('条目 aaaaaaaa')
  })

  it('reports reuse only for the known document and entire matching valid digest', () => {
    const renamed = { ...first, title: 'Renamed' }
    expect(alreadyImported([first], renamed)).toBe(true)
    expect(alreadyImported([first], { ...first, id: second.id })).toBe(false)
    expect(alreadyImported([first], { ...first, pdf_sha256: '1'.repeat(63) + '2' })).toBe(false)
    expect(alreadyImported([first], { ...first, has_pdf: false })).toBe(false)
    expect(alreadyImported([{ ...first, has_pdf: false }], first)).toBe(false)
    const bad = { ...first, pdf_sha256: '1'.repeat(8) }
    expect(alreadyImported([bad], bad)).toBe(false)
    expect(alreadyImported([], first)).toBe(false)
  })

  it('removes only direction controls from rendered titles and handles folded names', () => {
    const raw = 'Stra\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202eße\u2066\u2067\u2068\u2069\u206a\u206f'
    expect(displayTitle(raw)).toBe('Straße')
    expect(displayTitle('原اَلْعَرَبِيَّةُ👩‍🔬')).toBe('原اَلْعَرَبِيَّةُ👩‍🔬')
    expect(displayTitle('\u202d \u202e')).toBe('未命名论文')
    expect(displayTitle('one\r\ntwo\u2028three')).toBe('one two three')
    expect(fileLabels([{ ...first, title: 'e\u202d\u0301' }, { ...second, title: 'é' }]).size).toBe(2)
    const labels = fileLabels([{ ...first, title: raw }, { ...second, title: 'STRASSE' }])
    expect(labels.size).toBe(2)
    expect(displayName({ id: first.id, title: raw }, labels)).toBe('Straße · 原件 11111111')
  })

  it('uses the archived digest, never reference count or title position, to identify a file', () => {
    const ref = { source: { library_id: first.id, title: 'Repo\u202ert', content_hash: first.pdf_sha256 } }
    const report = { references: [ref, ref] } as Report
    expect(reportFileLabels(report).size).toBe(0)
    report.library_titles = ['Report', 'Report']
    expect(reportFileLabels(report).get(first.pdf_sha256)).toBe('原件 11111111')
    expect(reportFileLabels(report).get(second.pdf_sha256)).toBeUndefined()
    report.comparison = { papers: [
      { library_id: second.id, title: 'Report', sha256: second.pdf_sha256, cells: {} },
    ], conditions: null }
    expect(reportFileLabels(report).get(second.pdf_sha256)).toBe('原件 22222222')
    expect(ref.source.title).toBe('Repo\u202ert')
  })
})
