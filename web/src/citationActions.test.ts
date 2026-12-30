import { describe, expect, it } from 'vitest'
import type { Card } from './api'
import { citationLocations, citationText } from './citationActions'

const card: Card = {
  source: { source_id: 's', source_type: 'paper', content_hash: 'a'.repeat(64), library_id: 'p',
    title: '原始论文', retrieved_at: '', canonical_url: 'https://invalid.example/paper' },
  verified: true,
  evidence: { evidence_id: 'ev', source_id: 's', snapshot_id: 'snap', scope: 'full_text',
    locator: { page: 3, start: 17, end: 23 }, exact_span: '𠀀A\nB🙂字' },
}

describe('citation actions', () => {
  it('uses the exact Unicode span and original code-point offsets, without surrounding text or URLs', () => {
    expect(card.evidence.exact_span.length).toBe(8)
    expect(citationText(card)).toBe('原始论文 · PDF 第 3 页 · 快照字符区间 [17, 23)\n𠀀A\nB🙂字')
    const abstract = { ...card, source: { ...card.source, library_id: null },
      evidence: { ...card.evidence, scope: 'abstract', locator: { start: 0, end: 6 } } }
    expect(citationText(abstract)).toBe('原始论文 · 论文摘要 · 快照字符区间 [0, 6)\n𠀀A\nB🙂字')
  })

  it('does not offer a verified copy for unresolved, malformed or inconsistent evidence', () => {
    for (const change of [
      { verified: false }, { source: { ...card.source, source_type: 'fictitious' } },
      { source: { ...card.source, content_hash: '' } },
      { evidence: { ...card.evidence, scope: 'abstract' } },
      { evidence: { ...card.evidence, source_id: 'other' } },
    ]) expect(citationText({ ...card, ...change })).toBeUndefined()
    for (const locator of [
      { end: 25 }, { start: -1, end: 5 }, { page: 0 }, { page: null }, { page: 1.5 },
    ]) {
      const evidence = { ...card.evidence, locator: { ...card.evidence.locator, ...locator } }
      expect(citationText({ ...card, evidence })).toBeUndefined()
    }
  })

  it('identifies the exact body rows even with duplicate IDs, headings or repeated citations', () => {
    const cited = { claim_id: 'duplicate', kind: 'fact', text: '重复题名', evidence_ids: ['ev', 'ev'] }
    const sections = [
      { title: '一', claims: [cited] },
      { title: '一', claims: [{ ...cited, evidence_ids: ['another'] }, { ...cited, text: '第二个引用位置' }] },
    ]
    expect(citationLocations(sections, 'ev')).toEqual([
      { position: '0/0', title: '一', text: '重复题名' },
      { position: '1/1', title: '一', text: '第二个引用位置' },
    ])
    expect(citationLocations(sections, 'none')).toEqual([])
  })
})
