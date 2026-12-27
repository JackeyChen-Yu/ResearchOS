import { expect, test } from 'vitest'
import type { Card } from './api'
import { matchesReference } from './reportEvidence'

const card: Card = {
  source: {
    source_id: 'source', title: '原论文', source_type: 'paper', content_hash: '1'.repeat(64),
    library_id: 'local', canonical_url: null, retrieved_at: '2026-01-01T00:00:00Z',
  },
  evidence: {
    evidence_id: 'ev1', source_id: 'source', scope: 'full_text', snapshot_id: 'snapshot',
    exact_span: '原文', locator: { page: 2, start: 10, end: 12, section: '实验' },
  },
  verified: true,
}

test('legacy references need no context flag and optional source IDs must agree when present', () => {
  const legacy = structuredClone(card)
  delete legacy.evidence.source_id
  expect(matchesReference(card, legacy)).toBe(true)
  const abstract = structuredClone(card)
  abstract.source.library_id = null
  abstract.evidence.scope = 'abstract'
  delete abstract.evidence.locator.page
  expect(matchesReference(abstract, structuredClone(abstract))).toBe(true)
  expect(matchesReference(card, abstract)).toBe(false)
  expect(matchesReference(abstract, card)).toBe(false)
})

test('a valid ledger card must still match the report source, snapshot, quote and exact locator', () => {
  const { source, evidence } = card
  for (const change of [
    { source_id: 'other' }, { title: '另一篇论文' }, { library_id: 'other' },
    { content_hash: '2'.repeat(64) }, { source_type: 'fictitious' },
  ]) {
    expect(matchesReference(card, { source: { ...source, ...change }, evidence })).toBe(false)
  }
  for (const change of [
    { evidence_id: 'other' }, { source_id: 'other' }, { scope: 'abstract' },
    { snapshot_id: 'other' }, { exact_span: '错文' },
  ]) {
    expect(matchesReference(card, { source, evidence: { ...evidence, ...change } })).toBe(false)
  }
  for (const change of [{ page: 1 }, { start: 9 }, { end: 13 }, { section: '结论' }]) {
    const locator = { ...evidence.locator, ...change }
    expect(matchesReference(card, { source, evidence: { ...evidence, locator } })).toBe(false)
  }
})
