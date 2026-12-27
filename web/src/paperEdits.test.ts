import { describe, expect, it } from 'vitest'
import type { LibraryPaper } from './api'
import { changes, paperFields, reconcile, validateDraft } from './paperEdits'

const old: LibraryPaper = {
  title: 'Paper', authors: ['Alice'], notes: 'First paragraph', id: 'original', status: 'reading',
  tags: ['NLP'], added_at: '', updated_at: '', has_pdf: true, pdf_sha256: '123', pdf_bytes: 15,
  canonical_url: null, published_at: null, abstract: '', arxiv_id: null, doi: null, page: 1,
}

describe('three-way paper edit reconciliation', () => {
  it('changes existing metadata without reverting disjoint edits', () => {
    const fresh = { ...old, title: 'New title', authors: ['Bob'] }
    const local = { ...paperFields(old), notes: 'Type more notes' }
    const { merged, conflicts } = reconcile(old, local, fresh)
    expect(conflicts).toEqual([])
    expect(merged).toEqual({ ...paperFields(fresh), notes: local.notes })
    expect(JSON.parse(JSON.stringify(changes(paperFields(fresh), merged)))).toEqual({ notes: local.notes })
  })

  it('keeps the local and remote versions of overlapping edits', () => {
    const fresh = { ...old, notes: 'Theirs', title: 'Their title' }
    const local = { ...paperFields(old), notes: 'Mine', title: 'Mine too' }
    const result = reconcile(old, local, fresh)
    expect(result.conflicts).toEqual(['title', 'notes'])
    expect(result.merged.notes).toBe('Mine')
    expect(result.saved.notes).toBe('Theirs')
  })

  it('flags a note tied to a removed or replaced PDF', () => {
    const local = { ...paperFields(old), notes: 'p. 42' }
    for (const pdf_sha256 of [null, 'revision']) {
      const result = reconcile(old, local, { ...old, pdf_sha256 })
      expect(result.fileChanged).toBe(true)
      expect(result.conflicts).toEqual(['notes'])
    }
  })

  it('normalizes only field separators and trimmed whitespace', () => {
    const local = { ...paperFields(old), tags: 'NLP, ML， ML', authors: 'Alice\n Bob' }
    const current = { ...old, tags: ['NLP', 'ML'], authors: ['Alice', 'Bob'] }
    expect(reconcile(old, local, current).conflicts).toEqual([])
    expect(reconcile(old, local, current).merged).toEqual(paperFields(current))
    expect(validateDraft({ ...local, tags: 'a'.repeat(41) })).toContain('标签')
    expect(validateDraft({ ...local, title: ' ' })).not.toBe('')
    expect(validateDraft({ ...local, authors: 'a'.repeat(201) })).toContain('作者')
    expect(validateDraft(local)).toBe('')
  })

  it('will not reconcile a different document', () => {
    expect(() => reconcile(old, paperFields(old), { ...old, id: 'wrong' })).toThrow()
  })
})
