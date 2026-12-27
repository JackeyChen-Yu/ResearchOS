import { computed, ref } from 'vue'
import { api, ApiError } from './api'

const storageKey = 'researchos.submission'
const header = 'X-ResearchOS-Submission'
type Started = { run_id: string }
type Receipt = { status: 'pending' | 'unknown' | 'unavailable' } | ({ status: 'accepted' } & Started)

function restore() {
  try {
    const key = sessionStorage.getItem(storageKey)
    if (key && /^[a-f0-9]{32}$/.test(key)) return key
  } catch { /* Storage can be unavailable in a private web view. */ }
  return ''
}

// Each window guards only its own submit actions. No question or request body is persisted.
const token = ref(restore())
const sending = ref(false)
export const submissionLocked = computed(() => !!token.value)
export const needsReceipt = computed(() => submissionLocked.value && !sending.value)

function remember(key: string) {
  token.value = key
  try {
    if (key) sessionStorage.setItem(storageKey, key)
    else sessionStorage.removeItem(storageKey)
  } catch { /* Keep the in-memory guard even without sessionStorage. */ }
}

export function clearReceipt() {
  if (!sending.value) remember('')
}

function validRun(value: Started) {
  return typeof value?.run_id === 'string' && /^[a-zA-Z0-9_-]{1,128}$/.test(value.run_id)
}

export async function submitRun(path: string, data: object): Promise<Started | null> {
  if (submissionLocked.value) return null
  const key = crypto.randomUUID().replaceAll('-', '')
  sending.value = true
  remember(key)
  const timer = new AbortController()
  const timeout = window.setTimeout(() => timer.abort(), 120_000)
  try {
    const result = await api<Started>(path, {
      method: 'POST', headers: { 'Content-Type': 'application/json', [header]: key },
      body: JSON.stringify(data), signal: timer.signal,
    })
    if (!validRun(result)) return null
    remember('')
    return result
  } catch (reason) {
    // Only definite application rejections release the guard. Never retry a POST.
    if (reason instanceof ApiError && !reason.submissionUsed &&
        [400, 403, 404, 409, 422].includes(reason.status)) {
      remember('')
      throw reason
    }
    return null
  } finally {
    window.clearTimeout(timeout)
    sending.value = false
  }
}

export async function readReceipt(): Promise<Receipt> {
  const key = token.value
  if (!needsReceipt.value) return { status: 'unknown' }
  const timer = new AbortController()
  const timeout = window.setTimeout(() => timer.abort(), 8000)
  try {
    const receipt = await api<Receipt>('/api/submission', {
      headers: { [header]: key }, cache: 'no-store', signal: timer.signal,
    })
    if (key !== token.value || receipt?.status === 'accepted' && !validRun(receipt)) {
      return { status: 'unknown' }
    }
    return receipt
  } finally { window.clearTimeout(timeout) }
}
