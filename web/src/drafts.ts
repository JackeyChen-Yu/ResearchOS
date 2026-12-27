import { computed, inject, reactive, type InjectionKey } from 'vue'
import type { LibraryPaper, RetrievalMode } from './api'

export type FollowupDraft = { text: string; limit: 0 | 3 | 6 }
export type PaperVersion = Pick<LibraryPaper, 'id' | 'pdf_sha256'>
export type FullTextDraft = { text: string; mode: RetrievalMode; papers: PaperVersion[] }

// One instance per workbench. Never persist questions, page text, credentials or confirmations.
export function createDrafts() {
  const state = reactive({
    fullText: null as FullTextDraft | null,
    followups: new Map<string, FollowupDraft>(),
    // Keep only an opaque receipt after an ambiguous response. Never retry
    // a potentially billed follow-up on navigation, polling or reconnection.
    uncertain: new Map<string, string>(),
    sending: new Set<string>(),
  })
  const editing = computed(() => !!state.fullText || !!state.followups.size || !!state.sending.size)
  function restoreReceipt(id: string) {
    if (state.uncertain.has(id)) return
    try {
      const key = sessionStorage.getItem('researchos.followup.' + id)
      if (key && /^[0-9a-f]{32}$/.test(key)) state.uncertain.set(id, key)
    } catch { /* Storage can be disabled. Drafts still work within this window. */ }
  }
  function rememberReceipt(id: string, key: string) {
    state.uncertain.set(id, key)
    try { sessionStorage.setItem('researchos.followup.' + id, key) } catch { /* Memory only. */ }
  }
  function clearReceipt(id: string) {
    state.uncertain.delete(id)
    try { sessionStorage.removeItem('researchos.followup.' + id) } catch { /* Memory only. */ }
  }
  function saveFollowup(id: string, value: FollowupDraft) {
    if (value.text.trim()) state.followups.set(id, { ...value })
    else state.followups.delete(id)
  }
  function saveFullText(text: string, mode: RetrievalMode, papers: PaperVersion[]) {
    state.fullText = text.trim()
      ? { text, mode, papers: papers.map(({ id, pdf_sha256 }) => ({ id, pdf_sha256 })) }
      : null
  }
  function restoreSelection(available: PaperVersion[]) {
    const prior = state.fullText?.papers ?? []
    const current = new Map(available.map(p => [p.id, p.pdf_sha256]))
    const changed = prior.some(p => !p.pdf_sha256 || current.get(p.id) !== p.pdf_sha256)
    return { changed, ids: changed ? [] : prior.map(p => p.id) }
  }
  return {
    state, editing, saveFollowup, saveFullText, restoreSelection,
    restoreReceipt, rememberReceipt, clearReceipt,
  }
}

export const draftsKey: InjectionKey<ReturnType<typeof createDrafts>> = Symbol('workbench drafts')
export function useDrafts() {
  const result = inject(draftsKey)
  if (!result) throw new Error('Missing workbench drafts')
  return result
}
