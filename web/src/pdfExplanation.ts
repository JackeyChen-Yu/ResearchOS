import { computed, shallowReactive } from 'vue'
import { api, ApiError, pdfHeaders } from './api'
import type { RecoveryText } from './desktopSession'
import { count } from './runUsage'

type Input = { page: number; text: string; question: string; truncated: boolean }
type Reply = { answer: string; model: string; input_tokens?: number; output_tokens?: number }
type Attempt = Input & (
  | { state: 'pending' }
  | { state: 'done'; answer: string; model: string; usage: string; noteFailed?: boolean }
  | { state: 'uncertain' | 'rejected'; error: string }
)

// Only this workbench's memory. A reader can unmount while the provider is
// still working. Never save excerpts, questions or replies to browser storage.
type RecordEntry = { id: number; paperId: string; digest: string; title: string; value: Attempt }
const attempts = shallowReactive(new Map<string, RecordEntry>())
let sequence = 0

export function hasExplanation(paperId?: string) {
  if (!paperId) return attempts.size > 0
  return [...attempts.values()].some(entry => entry.paperId === paperId)
}

export function forgetExplanations(paperId: string) {
  for (const [key, entry] of attempts) {
    if (entry.paperId === paperId) attempts.delete(key)
  }
}

// Only copy the question, answer and usage. A response may contain transport
// errors or request metadata unrelated to the text the reader wants to keep.
function copyText(value: Attempt) {
  const detail = value.state === 'done' ? value.answer + '\n' + value.usage :
    value.state === 'rejected' ? '未取得解读结果。' : '解读结果未确认，可能已计费，请先核对服务商记录。'
  return value.question + '\n' + detail
}

export function explanationRecovery(): RecoveryText[] {
  return [...attempts.values()].map(({ value }, index) => {
    const label = 'PDF 解读 ' + (index + 1) + ' · 第 ' + value.page + ' 页'
    return { label, text: copyText(value) }
  })
}

// A different window may have removed or replaced the PDF. Its old result
// remains readable here without ever binding it to a new reader or its notes.
export const explanationList = computed(() => [...attempts.values()].map(({ id, paperId, title, digest, value }) => ({
  id, paperId, title, digest, state: value.state, page: value.page,
  text: value.state === 'pending' ? value.question : copyText(value),
})))

export function discardExplanation(id: number) {
  for (const [key, entry] of attempts) {
    if (entry.id === id && entry.value.state !== 'pending') return attempts.delete(key)
  }
  return false
}

export function usePdfExplanation(paperId: string, digest?: string | null) {
  const key = JSON.stringify([paperId, digest])
  const attempt = computed(() => attempts.get(key)?.value)

  async function send(input: Input, title = '') {
    if (attempt.value || !digest) return
    const record = { id: ++sequence, paperId, digest, title }
    const update = (value: Attempt) => attempts.set(key, { ...record, value })
    const pending = { ...input, state: 'pending' } as const
    update(pending)
    try {
      const result = await api<Reply>('/api/library/' + encodeURIComponent(paperId) + '/explain', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-ResearchOS-Usage': '1', ...pdfHeaders(digest) },
        body: JSON.stringify({ page: input.page, text: input.text, question: input.question, allow_external: true }),
      })
      // Removal and reattachment can give the same file the same key. Never
      // resurrect a forgotten answer or overwrite a later request.
      if (attempts.get(key)?.value !== pending) return
      if (typeof result?.answer !== 'string' || !result.answer.trim() ||
          typeof result.model !== 'string' || !result.model.trim()) throw new Error('Invalid reply')
      const incoming = count(result.input_tokens), outgoing = count(result.output_tokens)
      const usage = incoming == null || outgoing == null ? 'Token 用量未知' : `输入 ${incoming} · 输出 ${outgoing} Token`
      update({ ...input, state: 'done', answer: result.answer, model: result.model, usage })
    } catch (reason) {
      if (attempts.get(key)?.value !== pending) return
      const rejected = reason instanceof ApiError && [400, 401, 403, 404, 409, 422].includes(reason.status)
      let error = reason instanceof ApiError ? reason.message : '未能确认解读结果。'
      if (!rejected && !error.includes('可能已计费')) error += ' 上次请求可能已计费，请先核对服务商记录。'
      update({ ...input, state: rejected ? 'rejected' : 'uncertain', error })
    }
  }

  function dismiss() {
    if (attempt.value?.state !== 'pending') attempts.delete(key)
  }

  function close() {
    if (attempt.value?.state === 'rejected') dismiss()
  }

  function addToNotes(append: (text: string) => boolean) {
    const result = attempt.value
    if (result?.state !== 'done') return false
    const text = '第 ' + result.page + ' 页 · 模型解读\n' + result.question + '\n' + result.answer
    // Closing or remounting the reader must not consume a paid answer that the
    // editor rejected. Only a successful local append consumes it.
    if (!append(text)) {
      const entry = attempts.get(key)
      if (entry?.value === result) attempts.set(key, { ...entry, value: { ...result, noteFailed: true } })
      return false
    }
    dismiss()
    return true
  }
  return { attempt, send, dismiss, close, addToNotes }
}
