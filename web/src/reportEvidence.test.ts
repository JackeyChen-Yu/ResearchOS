import { expect, test } from 'vitest'
import type { Card } from './api'
import { citationText } from './citationActions'
import { matchesReference, tableCheckHeaders, tableNotes } from './reportEvidence'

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

const digest = 'e'.repeat(64)
const message = '引文归属待核对。主张提到表 3，第 2 页所引数据行下方的表注标为表 4，请查看原页。'
const item = { claim_id: 'row', message }
const payload = { report_sha256: digest, items: [item] }
const bound = { ...card, table_warnings: payload }
const claim = { claim_id: 'row', kind: 'fact', evidence_ids: ['ev1'], text: '表 3 中一行数据' }
const sections = [
  { title: '结论摘要', claims: [{ ...claim, claim_id: 'summary', text: '该结论也引用同一证据' }] },
  { title: '结果', claims: [{ ...claim, claim_id: 'elsewhere', evidence_ids: ['ev2'] }, claim] },
]

test('only a specific table reference in a bound report asks for extra verification', () => {
  const headers = { 'X-ResearchOS-Report-Digest': digest }
  expect(tableCheckHeaders(sections, 'ev1', digest)).toEqual(headers)
  for (const text of ['Table 2. Example', 'Tab. 30', '表3']) {
    expect(tableCheckHeaders([{ title: '', claims: [{ ...claim, text }] }], 'ev1', digest)).toEqual(headers)
  }
  for (const hash of [undefined, '', 'bad', digest.toUpperCase()]) {
    expect(tableCheckHeaders(sections, 'ev1', hash)).toBeUndefined()
  }
  expect(tableCheckHeaders(sections, 'other', digest)).toBeUndefined()
  expect(tableCheckHeaders(sections.slice(0, 1), 'ev1', digest)).toBeUndefined()
})

test('a verified table note returns to its body row and never alters copied text', () => {
  expect(tableNotes(bound, sections, digest)).toEqual([
    { position: '1/1', title: '结果', index: 2, message },
  ])
  expect(citationText(bound)).toBe(citationText(card))
  expect(tableNotes(card, sections, digest)).toEqual([])
  expect(tableNotes(bound, sections, 'd'.repeat(64))).toEqual([])
  expect(tableNotes(bound, sections, undefined)).toEqual([])
  for (const changed of [
    { ...bound, verified: false },
    { ...bound, source: { ...bound.source, content_hash: '' } },
    { ...bound, source: { ...bound.source, library_id: null } },
    { ...bound, evidence: { ...bound.evidence, scope: 'abstract' } },
    { ...bound, evidence: { ...bound.evidence, evidence_id: 'ev2' } },
    { ...bound, evidence: { ...bound.evidence, exact_span: '原文已改动' } },
  ]) expect(tableNotes(changed, sections, digest)).toEqual([])
})

test('unknown, duplicate, detached and malformed table messages fail closed', () => {
  for (const items of [
    [], [item, item], [item, { ...item, claim_id: 'bad' }], [{ ...item, claim_id: 'summary' }],
    [{ ...item, message: '' }], [{ ...item, message: 'x'.repeat(201) }],
  ]) expect(tableNotes({ ...card, table_warnings: { ...payload, items } }, sections, digest)).toEqual([])
  for (const detached of [
    [claim, claim], [{ ...claim, kind: 'limitation' }],
    [{ ...claim, evidence_ids: ['ev1', 'ev2'] }], [{ ...claim, evidence_ids: ['ev2'] }],
  ]) expect(tableNotes(bound, [{ title: '', claims: detached }], digest)).toEqual([])
})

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
