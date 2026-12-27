import { afterEach, describe, expect, it, vi } from 'vitest'
import { createDrafts } from './drafts'

const a = { id: 'a', pdf_sha256: 'doc1', notes: 'not part of this draft' }
const b = { id: 'b', pdf_sha256: 'doc2' }

describe('window-scoped drafts', () => {
  afterEach(() => { vi.unstubAllGlobals() })
  it('restores only an opaque follow-up receipt for this run after refresh', () => {
    const data = new Map<string, string>()
    vi.stubGlobal('sessionStorage', {
      setItem: (k: string, v: string) => data.set(k, v),
      getItem: (k: string) => data.get(k),
      removeItem: (k: string) => data.delete(k),
    })
    const a = createDrafts()
    a.saveFollowup('a', { text: 'private', limit: 6 })
    a.rememberReceipt('a', 'd'.repeat(32))
    expect([...data]).toEqual([['researchos.followup.a', 'd'.repeat(32)]])
    data.set('researchos.followup.b', 'bad')
    const b = createDrafts()
    b.restoreReceipt('b')
    expect(b.state.uncertain.size).toBe(0)
    b.restoreReceipt('a')
    expect(b.state.uncertain.get('a')).toBe('d'.repeat(32))
    expect(b.state.followups.size).toBe(0)
    b.clearReceipt('a')
    expect(data.has('researchos.followup.a')).toBe(false)
  })

  it('retains a receipt in memory when session storage is unavailable', () => {
    vi.stubGlobal('sessionStorage', undefined)
    const a = createDrafts()
    a.rememberReceipt('a', 'a'.repeat(32))
    a.restoreReceipt('a')
    expect(a.state.uncertain.has('a')).toBe(true)
    a.clearReceipt('a')
    expect(a.state.uncertain.size).toBe(0)
  })
  it('keeps distinct followups, including the no-history choice, until cleared', () => {
    const d = createDrafts()
    d.saveFollowup('first', { text: 'how', limit: 0 })
    d.saveFollowup('second', { text: 'why', limit: 3 })
    d.saveFollowup('second', { text: ' ', limit: 6 })
    expect(d.state.followups.get('first')).toEqual({ text: 'how', limit: 0 })
    expect(d.state.followups.size).toBe(1)
    expect(d.editing.value).toBe(true)
    expect(createDrafts().editing.value).toBe(false)
    d.state.sending.add('first')
    d.state.followups.clear()
    expect(d.editing.value).toBe(true)
    d.state.sending.clear()
    expect(d.editing.value).toBe(false)
  })
  it('retains just the identifiers and versions, including an intentionally empty selection', () => {
    const d = createDrafts()
    d.saveFullText('question', 'rrf', [a, b])
    expect(d.state.fullText?.papers[0]).toEqual({ id: 'a', pdf_sha256: 'doc1' })
    expect(d.restoreSelection([b, a])).toEqual({ ids: ['a', 'b'], changed: false })
    d.saveFullText('question', 'baseline', [])
    expect(d.restoreSelection([a])).toEqual({ ids: [], changed: false })
    d.saveFullText('  ', 'baseline', [a])
    expect(d.editing.value).toBe(false)
  })
  it('clears all selections if even one file is missing, unversioned or replaced', () => {
    const d = createDrafts()
    d.saveFullText('question', 'rrf', [a, b])
    for (const files of [[a], [a, { ...b, pdf_sha256: null }], [b, { ...a, pdf_sha256: 'new' }]]) {
      expect(d.restoreSelection(files)).toEqual({ ids: [], changed: true })
      expect(d.state.fullText?.text).toBe('question')
    }
  })
})
