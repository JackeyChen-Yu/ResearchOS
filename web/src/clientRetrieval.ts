import type { RetrievalMode } from './api'

// Use one path for the preview and the submitted research. Never auto-download
// weights. Single-paper coverage and multi-paper interference behave differently.
export function clientRetrieval(available: readonly RetrievalMode[] = [], count = 1): RetrievalMode {
  if (count > 1 && available.includes('rerank')) return 'rerank'
  if (available.includes('embedding')) return 'embedding'
  if (available.includes('rerank')) return 'rerank'
  if (available.includes('rrf')) return 'rrf'
  return 'baseline'
}
