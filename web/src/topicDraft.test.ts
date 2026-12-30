import { describe, expect, it } from 'vitest'
import type { ConnectionProfile, Run } from './api'
import { canReadCandidates, sourceScope, topicDraft } from './topicDraft'
import { clientRetrieval } from './clientRetrieval'

const profile = { arxiv_enabled: true, openalex_enabled: false } as ConnectionProfile
const run = {
  topic_study: true, mode: 'live', status: 'insufficient_evidence', question: 'Question',
  paper_sources: ['search_arxiv'], paper_sort: 'recent', publication_years: [2022, 2024],
  topic_options: { report_language: 'en', max_tools: 7, max_rounds: 2, max_model_calls: 8, require_approval: true },
  tasks: { t: { task_id: 't', status: 'completed', evidence_ids: ['e'] } },
} as unknown as Run

describe('reuse topic without authorizing a new request', () => {
  it('keeps full years, approval and caps, never reuses a live session', () => {
    expect(topicDraft(run)).toEqual({ ...run.topic_options, question: run.question, scope: 'search_arxiv',
      order: 'recent', years: [2022, 2024], from: '2022-01-01', until: '2024-12-31' })
    expect(topicDraft({ ...run, status: 'awaiting_approval' })).toBeNull()
    expect(topicDraft({ ...run, topic_options: undefined })).toBeNull()
    expect(topicDraft({ ...run, publication_dates: ['2022-03-01', '2022-05-01'] })?.years).toBeNull()
  })
  it('does not widen, substitute or drop a source after a settings change', () => {
    expect(sourceScope(profile, 'search_openalex', false)).toEqual([])
    expect(sourceScope(profile, 'both', false)).toEqual([])
    expect(sourceScope(profile, 'enabled', true)).toEqual([])
    expect(sourceScope({ ...profile, openalex_enabled: true }, 'search_arxiv', true)).toEqual([])
    expect(sourceScope({ ...profile, openalex_enabled: true }, 'both', true)).toEqual(['search_openalex'])
  })
  it('distinguishes missing writer citations from missing candidates', () => {
    expect(canReadCandidates(run)).toBe(true)
    expect(canReadCandidates({ ...run, tasks: {} })).toBe(false)
    expect(canReadCandidates({ ...run, tasks: {} }, 1)).toBe(true)
  })
})

it('picks a single available local path by corpus size and ignores old experimental choices', () => {
  const all = ['baseline', 'rrf', 'embedding', 'rerank'] as const
  expect(clientRetrieval(all, 1)).toBe('embedding')
  expect(clientRetrieval(all, 3)).toBe('rerank')
  expect(clientRetrieval(['embedding', 'rrf'], 2)).toBe('embedding')
  expect(clientRetrieval(undefined, 1)).toBe('baseline')
})
