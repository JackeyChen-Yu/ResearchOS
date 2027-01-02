import { ref } from 'vue'
import { expect, it } from 'vitest'
import type { ConnectionProfile } from './api'
import { useComposerScope } from './composerScope'

function setup() {
  const profile = ref({ arxiv_enabled: true, openalex_enabled: true } as ConnectionProfile)
  return { profile, ...useComposerScope(profile) }
}

it('keeps dates, whole years and sort separate across deliverables, and restores unsent filters', () => {
  const { filter, output, topicStudy, conditions, scope, resetFilters } = setup()
  filter.value.order = 'relevance'
  scope.value = 'search_arxiv'
  topicStudy.value = true
  Object.assign(filter.value, { from: '2018-01-01', until: '2018-12-31', order: 'recent', years: [2018, 2018] })
  expect(conditions.value).toMatchObject({ publication_dates: null, publication_years: [2018, 2018] })
  output.value = 'literature'
  expect(topicStudy.value).toBe(false)
  expect(JSON.parse(JSON.stringify(conditions.value))).toEqual({ publication_dates: null, paper_sources: ['search_arxiv'] })
  Object.assign(filter.value, { from: '2026-01-01', until: '2026-01-02' })
  output.value = 'study'
  expect(conditions.value).toEqual({})
  output.value = 'report'
  expect(conditions.value).toMatchObject({ publication_dates: null, paper_sort: 'relevance' })
  topicStudy.value = true
  expect(conditions.value).toMatchObject({ publication_years: [2018, 2018], paper_sort: 'recent' })
  output.value = 'literature'
  expect(conditions.value).toMatchObject({ publication_dates: ['2026-01-01', '2026-01-02'] })
  resetFilters()
  expect(JSON.parse(JSON.stringify(conditions.value))).toEqual({ publication_dates: null })
  output.value = 'report'
  topicStudy.value = true
  expect(filter.value).toEqual({ from: '', until: '', order: 'auto', years: null })
})

it('never expands an explicitly or implicitly narrowed source set on a mode switch', () => {
  const { filter, output, topicStudy, conditions, sources, invalidScope, profile, scope } = setup()
  topicStudy.value = true
  filter.value.order = 'citations'
  expect(sources.value).toEqual(['search_openalex'])
  output.value = 'study'
  expect(sources.value).toEqual(['search_openalex'])
  output.value = 'literature'
  expect(conditions.value).toMatchObject({ paper_sources: ['search_openalex'] })
  profile.value.openalex_enabled = false
  expect(invalidScope.value).toBe(true)
  output.value = 'study'
  expect(invalidScope.value).toBe(false)
  expect(conditions.value).toEqual({})
  scope.value = 'search_arxiv'
  output.value = 'report'
  topicStudy.value = true
  expect(invalidScope.value).toBe(true)
  topicStudy.value = false
  expect(sources.value).toEqual(['search_arxiv'])
  expect(invalidScope.value).toBe(false)
})
