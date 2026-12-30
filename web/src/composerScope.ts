import { computed, reactive, ref, watch, type Ref } from 'vue'
import type { ConnectionProfile } from './api'
import { sourceScope, type SourceScope } from './topicDraft'

interface Filters {
  from: string
  until: string
  years: [number, number] | null
  order: 'auto' | 'recent' | 'relevance' | 'citations'
}
function blank(): Filters {
  return { from: '', until: '', years: null, order: 'auto' }
}

// Publication filters describe one deliverable. Source permissions, approval
// and spending ceilings apply to the entire draft, including mode switches.
export function useComposerScope(profile: Ref<ConnectionProfile | null>) {
  const output = ref<'report' | 'literature' | 'study'>('report')
  const topicStudy = ref(false)
  const scope = ref<SourceScope>('enabled')
  const filters = reactive({ report: blank(), literature: blank(), topic: blank(), study: blank() })
  const intent = computed(() => output.value === 'report' && topicStudy.value ? 'topic' : output.value)
  const filter = computed(() => filters[intent.value])
  watch(output, value => { if (value !== 'report') topicStudy.value = false }, { flush: 'sync' })
  watch(intent, (_, previous) => {
    // Leaving a citation-only query must not silently add arXiv.
    if (filters[previous].order === 'citations' && scope.value !== 'search_arxiv') {
      scope.value = 'search_openalex'
    }
  }, { flush: 'sync' })
  const sources = computed(() => sourceScope(profile.value, scope.value, filter.value.order === 'citations'))
  const sourceNames = computed(() => sources.value.map(id => id === 'search_arxiv' ? 'arXiv' : 'OpenAlex').join('、'))
  const invalidScope = computed(() => !sources.value.length && (intent.value !== 'study' || scope.value !== 'enabled'))
  const conditions = computed(() => {
    if (intent.value === 'study') return {}
    const { from, until, years, order } = filter.value
    return {
      paper_sources: intent.value === 'topic' || scope.value !== 'enabled' || order === 'citations'
        ? sources.value : undefined,
      paper_sort: order === 'auto' ? undefined : order,
      publication_dates: !years && from && until ? [from, until] : null,
      publication_years: years ?? undefined,
    }
  })
  function resetFilters() {
    topicStudy.value = false
    scope.value = 'enabled'
    for (const item of Object.values(filters)) Object.assign(item, blank())
  }
  return { output, topicStudy, scope, filter, sources, sourceNames, invalidScope, conditions, resetFilters }
}
