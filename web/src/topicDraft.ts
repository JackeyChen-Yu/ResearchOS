import type { ConnectionProfile, Run } from './api'

export type SourceScope = 'enabled' | 'search_arxiv' | 'search_openalex' | 'both'

export function sourceScope(profile: ConnectionProfile | null, scope: SourceScope, citations: boolean) {
  const enabled = [
    ...(profile?.arxiv_enabled ? ['search_arxiv' as const] : []),
    ...(profile?.openalex_enabled ? ['search_openalex' as const] : []),
  ]
  const selected = scope === 'enabled' ? enabled : scope === 'both' ? ['search_arxiv', 'search_openalex'] as const : [scope]
  if (!selected.length || selected.some(source => !enabled.includes(source))) return []
  if (citations) return selected.includes('search_openalex') ? ['search_openalex'] : []
  return [...selected]
}

export function canReadCandidates(run: Run, leads = 0) {
  return run.status !== 'insufficient_evidence' || leads > 0 ||
    Object.values(run.tasks || {}).some(task => (task.evidence_ids?.length ?? 0) > 0 || (task.source_ids?.length ?? 0) > 0)
}

export function topicDraft(run: Run | null) {
  if (!run?.topic_study || run.mode !== 'live' || !run.topic_options || !run.paper_sources?.length ||
      !['completed', 'partial', 'insufficient_evidence', 'failed'].includes(run.status)) return null
  const years = run.publication_dates ? null : run.publication_years
  const dates = run.publication_dates || (years && [years[0] + '-01-01', years[1] + '-12-31'])
  const scope: SourceScope = run.paper_sources.length > 1 ? 'both' : run.paper_sources[0]
  return { ...run.topic_options, question: run.question, scope, years,
    from: dates?.[0] ?? '', until: dates?.[1] ?? '', order: run.paper_sort ?? 'auto' as const }
}
