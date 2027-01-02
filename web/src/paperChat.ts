import { reactive } from 'vue'
import { api, ApiError, pdfHeaders, readerConnection } from './api'

interface Answer {
  answer: string
  model: string
  pages: number[]
  sampled: boolean
  readable_pages: number
  total_pages: number
}
interface Session {
  id: number
  title: string
  digest: string
  paper: string
  draft: string
  pending: string
  error: string
  turns: (Answer & { question: string; revision: string })[]
}

// Keep drafts and answers in this window only, isolated by PDF version.
let sequence = 0
const sessions = reactive(new Map<string, Session>())
export function hasPaperChat(id?: string) {
  return [...sessions.values()].some(s => (!id || s.paper === id) && !!(s.pending || s.draft.trim() || s.turns.length))
}
export function forgetPaperChat(id: string) {
  for (const [key, session] of sessions) if (session.paper === id) sessions.delete(key)
}
export function activeChats() {
  return [...sessions.values()].filter(s => s.pending || s.draft.trim() || s.turns.length)
}
export function transcript(s: Session) {
  return [...s.turns.flatMap(t => [t.question, t.answer]), s.pending || s.draft].join('\n\n').trim()
}
export function discardChat(id: number) {
  for (const [key, s] of sessions) if (s.id === id && !s.pending) return sessions.delete(key)
  return false
}
export function chatRecovery() {
  return activeChats().map(s => ({ label: '论文对话 · ' + s.title, text: transcript(s) }))
}
export function usePaperChat(paper: string, digest: string, title: string) {
  const key = JSON.stringify([paper, digest])
  if (!sessions.has(key)) sessions.set(key, {
    id: ++sequence, paper, digest, title, draft: '', pending: '', error: '', turns: [],
  })
  const session = sessions.get(key)!
  async function send() {
    const revision = readerConnection.value?.revision
    const question = session.draft.trim()
    if (!question || !revision || !readerConnection.value?.has_key || !digest || session.pending) return
    // Don't forward older replies to a newly configured service.
    const history = session.turns.slice(-3).filter(t => t.revision === revision)
      .map(({ question, answer }) => ({ question, answer }))
    session.pending = question
    session.error = session.draft = ''
    try {
      const reply = await api<Answer>('/api/library/' + encodeURIComponent(paper) + '/chat', {
        method: 'POST', headers: { 'Content-Type': 'application/json', ...pdfHeaders(digest) },
        body: JSON.stringify({ question, history, allow_external: true }),
      })
      if (!reply?.answer?.trim() || !reply.model || !Array.isArray(reply.pages)) throw new Error()
      session.turns.push({ ...reply, question, revision })
    } catch (reason) {
      session.draft = question
      session.error = reason instanceof ApiError ? reason.message : '结果未确认，可能已计费，请先核对账单。'
    } finally { session.pending = '' }
  }
  return { session, send }
}
