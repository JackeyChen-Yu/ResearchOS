import { computed, shallowRef } from 'vue'

type Mode = 'offline' | 'papers' | 'live'
export type RetrievalMode = 'baseline' | 'embedding' | 'rrf' | 'rerank'
export type Decision = 'approve' | 'deny'
export type JobState = 'queued' | 'running' | 'completed' | 'partial' | 'insufficient_evidence'
  | 'awaiting_approval' | 'failed' | 'incomplete'

export interface Config {
  mode: Mode
  retrieval_modes?: RetrievalMode[]
  desktop: boolean
  max_tools: number
  max_rounds: number
  max_model_calls: number
  max_estimated_tokens: number
  default_rounds: number
  round_limit: number
  default_tools: number
}
export interface ConnectionProfile {
  revision?: string
  provider: 'deepseek' | 'compatible'
  base_url: string
  model: string
  has_key: boolean
  arxiv_enabled: boolean
  openalex_enabled: boolean
  has_openalex_key: boolean
  legacy_available: boolean
  editable: boolean
  storage_error: string | null
}
export type SearchIntent = 'explore' | 'original' | 'counterexample'
export interface ReadingSuggestion {
  search_intents?: SearchIntent[]
  cited?: boolean
  work_id: string
  title: string
  identifier: string | null
  identifiers: string[]
  reason: string
  conflict: boolean
  can_prefill: boolean
  material: 'metadata' | 'abstract' | 'full_text' | 'snippet'
  version_status: 'pinned' | 'doi' | 'unknown' | 'multiple' | 'unavailable'
  pinned: boolean
  warning: string | null
}
export interface ReadingSuggestions {
  run_id: string
  question: string
  suggestions: ReadingSuggestion[]
  other_candidates?: ReadingSuggestion[]
}
export interface ReadingHistory {
  run_id: string
  current_policy: string
  previous_policy: string | null
  previous_finished_at: string | null
  context: string | null
  fingerprint: string | null
  suggestions: ReadingSuggestion[]
  limited: boolean
  unbound: number
  warnings: string[]
}
interface Task {
  id: string
  objective: string
  acceptance?: string
  search_intent?: SearchIntent
  depends_on: string[]
  query: { terms: string[] }
}
interface Plan { version: number; gap_id?: string; tasks: Task[] }
interface JobTask {
  task_id: string
  status: string
  reason?: string
  source_ids?: string[]
  evidence_ids?: string[]
}
export interface JobListItem {
  run_id: string
  question: string
  status: JobState
  mode: Mode
  report_ready: boolean
  model?: string
  finished_at?: string
  source?: 'library' | 'online' | 'offline' | null
  library_count?: number
}
// Older archives may omit fields or the whole record. Zero is a measured value.
export interface Usage {
  local_tool_calls?: number | null
  external_tool_calls?: number | null
  model_calls?: number | null
  input_tokens?: number | null
  output_tokens?: number | null
  model_calls_without_usage?: number | null
  unknown_operations?: number | null
  pending_operations?: number | null
  pending_model_calls?: number | null
  shared_model_calls?: number | null
  shared_local_tool_calls?: number | null
  cost?: number | null
}
export interface Run extends JobListItem {
  topic_study?: boolean
  topic_options?: {
    report_language: 'zh' | 'en'
    max_tools: number
    max_rounds: number
    max_model_calls: number
    require_approval: boolean
  }
  adaptive_revision?: number
  study_revision?: number
  study_source_titles?: Record<string, string>
  parent_run_id?: string | null
  plans: Plan[]
  tasks: Record<string, JobTask>
  stop_reason?: string
  gap?: {
    description: string; gap_id: string; acceptance?: string
    suggested_query?: { terms: string[] }
  }
  approval?: { description: string }
  error?: { message: string }
  cancel_requested: boolean
  remaining: { tools: number | null; models: number | null; rounds: number } | null
  source_count?: number
  publication_years?: [number, number] | null
  publication_dates?: [string, string] | null
  research_date?: string | null
  paper_sort?: 'relevance' | 'recent' | 'citations' | null
  paper_sources?: ('search_arxiv' | 'search_openalex')[] | null
  usage?: Usage | null
  model_audit?: import('./modelAudit').ModelAudit | null
}
export interface TraceEvent {
  event_id: number
  run_id?: string
  node: string
  task_id?: string
  event_type: string
  public_summary: string
  timestamp: string
  details: {
    task_ids?: string[]; library_ids?: string[]; provider?: string; error_code?: string
    model_skipped?: boolean; review_skipped?: boolean
    candidate_count?: number; claim_count?: number; not_sent_count?: number
    indexed_pdf?: boolean; original_fit?: number
    repairs?: number; revision?: number; references?: number; dropped_claims?: number
    cited_claims_sha256?: string
    draft?: { attempt?: number; writer_error?: string | null; verify_error?: string | null }
  }
}
interface Evidence {
  evidence_id: string
  source_id?: string
  exact_span: string
  snapshot_id: string
  scope: string
  locator: { start: number; end: number; page?: number | null; section?: string | null }
}
export interface Source {
  source_id: string
  work_id?: string | null
  doi?: string | null
  arxiv_id?: string | null
  title: string
  canonical_url: string | null
  library_id?: string | null
  content_hash: string
  source_type: string
  retrieved_at: string
  published_at?: string | null
  cited_by_count?: number | null
  citation_count_retrieved_at?: string | null
}
export interface Card { evidence: Evidence; source: Source; verified: boolean }
export interface Claim { claim_id: string; kind: string; text: string; evidence_ids: string[] }
export type Dimension = 'method' | 'dataset' | 'metric' | 'budget' | 'result' | 'limitation'
export interface ComparisonPaper {
  library_id: string
  title: string
  sha256: string
  cells: Partial<Record<Dimension, Claim>>
  additional_claims?: Partial<Record<Dimension, Claim[]>>
}
export interface Comparison {
  papers: ComparisonPaper[]
  conditions: Claim | null
}
export interface Report {
  title: string
  comparison?: Comparison | null
  library_titles?: string[]
  study_papers?: {
    identifier: string; status: 'local' | 'downloaded' | 'duplicate' | 'missing'
    sha256?: string | null
    title: string | null; library_id: string | null; version: string | null; reason: string | null
  }[]
  question: string
  mode: Mode
  status: JobState
  stop_reason: string
  publication_dates?: [string, string] | null
  research_date?: string | null
  summary_claims: Claim[]
  sections: { title: string; claims: Claim[] }[]
  limitations: Claim[]
  references: { number: number; evidence: Evidence; source: Source }[]
  leads?: Source[]
}
export interface PdfLocation {
  paper_id: string
  sha256: string
  page: number
  title: string
  excerpt: string
  section?: string | null
}
export interface CoverageHit {
  evidence_id: string
  page: number
  section: string | null
  excerpt: string
  start: number
  end: number
  selected: boolean
  citation: number | null
  rounds: number[]
}
export interface EvidenceCoverage {
  report_sha256: string
  papers: { paper_id: string; sha256: string; title: string; hits: CoverageHit[] }[]
}
export interface SearchRanks {
  display: number
  relevance: number
  bm25: number | null
  embedding: number | null
  before_rerank: number | null
}
export interface SearchRanking {
  method: 'pdf_bm25' | 'bm25' | 'embedding' | 'rrf' | 'rerank'
  pool: number
  limit: number
  bm25_pool: number | null
  embedding_pool: number | null
  shared_pool: number | null
  rrf_k: number | null
  rerank_ms: number | null
  coverage: boolean
}
export type SearchHit = PdfLocation & {
  start: number; end: number; matched_terms: string[]; ranks?: SearchRanks
  // Half-open code point coordinates in the original snapshot, like start/end.
  literal_match?: { start: number; end: number; occurrences: number }
}
export interface FullTextResult {
  pages: number
  total_pages: number
  literal?: 'phrase' | 'identifier' | 'number' | 'acronym'
  literal_page?: { offset: number; limit: number; pages: number; occurrences: number }
  ranking?: SearchRanking
  inference?: {
    intra_op_num_threads: number
    embedding: { batch_size: number }
    reranker?: { batch_size: number }
    runtime: { onnxruntime: string; tokenizers: string; numpy: string }
  }
  encoding?: { passages: number; queries: number; scored_pairs: number }
  hits: SearchHit[]
}
export interface LibraryPaper {
  id: string
  revision?: string
  title: string
  authors?: string[]
  doi: string | null
  arxiv_id: string | null
  canonical_url: string | null
  published_at: string | null
  abstract: string
  tags: string[]
  notes: string
  status: 'unread' | 'reading' | 'read'
  page: number
  has_pdf: boolean
  pdf_sha256: string | null
  pdf_bytes: number
  added_at: string
  updated_at: string
}
export interface Conversation {
  revision: string
  pinned_turn: number | null
  turns: {
    receipt?: string
    input_tokens?: number
    output_tokens?: number
    question: string
    answer: string
    citations: number[]
    context_turns: number
    model: string | null
  }[]
}
export class ApiError extends Error {
  constructor(readonly status: number, message: string, readonly submissionUsed = false) { super(message) }
}

const outstanding = new Set<AbortController>()
// A loaded legacy profile can have no revision. This differs from a workbench
// which has not yet read its connection and must keep external actions disabled.
const connection = shallowRef<ConnectionProfile>()
export const readerConnection = computed(() => connection.value)
export const connectionLoaded = computed(() => !!connection.value)
export function bindConnection(value: ConnectionProfile) {
  if (typeof value?.has_key !== 'boolean' || typeof value.model !== 'string' ||
      (value.revision !== undefined && !/^[a-f0-9]{32}$/.test(value.revision))) {
    throw new Error('连接设置响应无效，请重新载入。')
  }
  connection.value = value
}
let stopped = false
let writes = 0
let writeGeneration = 0

export function hasPendingWrites() { return writes > 0 }

// A request can start and finish before an earlier activity snapshot arrives.
// Each close probe observes only its own interval, including a write already
// in progress when it started (still pending, or its completion advanced the generation).
export function observeWrites() {
  const initial = writeGeneration
  return () => hasPendingWrites() || writeGeneration !== initial
}

export function disconnectEngine() {
  stopped = true
  for (const handle of outstanding) handle.abort()
}

type ReadResponse<T> = (response: Response) => Promise<T>

export async function api<T>(path: string, options?: RequestInit, read?: ReadResponse<T>): Promise<T> {
  if (stopped) throw new ApiError(0, '本机服务已断开')
  const controller = new AbortController()
  const cancel = () => controller.abort()
  const write = !!options?.method && !['GET', 'HEAD'].includes(options.method)
  if (options?.signal?.aborted) cancel()
  options?.signal?.addEventListener('abort', cancel, { once: true })
  outstanding.add(controller)
  if (write) {
    writes++
    writeGeneration++
  }
  try {
    const bound = write && path.startsWith('/api/') ? connection.value?.revision : undefined
    const headers = new Headers(options?.headers)
    if (bound) headers.set('X-ResearchOS-Connection', bound)
    return await request<T>(path, { ...options, headers, signal: controller.signal }, bound, read)
  } finally {
    if (write) {
      writes--
      writeGeneration++
    }
    outstanding.delete(controller)
    options?.signal?.removeEventListener('abort', cancel)
  }
}

async function request<T>(path: string, options: RequestInit, bound?: string, read?: ReadResponse<T>): Promise<T> {
  const response = await fetch(path, options)
  if (!response.ok) {
    if (response.status === 409 && bound && bound === connection.value?.revision &&
        response.headers.get('X-ResearchOS-Connection-Stale') === '1') {
      window.dispatchEvent(new Event('researchos:connection-stale'))
    }
    let detail: unknown
    try { detail = (await response.json()).detail } catch { detail = null }
    if (Array.isArray(detail)) detail = detail.map(item => item.msg).join('；')
    throw new ApiError(response.status, typeof detail === 'string' ? detail : `请求失败（${response.status}）`,
      response.headers.get('X-ResearchOS-Submission-Used') === '1')
  }
  if (read) return read(response)
  return response.status === 204 ? undefined as T : response.json() as Promise<T>
}

export function readReport(runId: string, signal?: AbortSignal) {
  return api('/api/runs/' + encodeURIComponent(runId) + '/report', { cache: 'no-store', signal }, async response => {
    const citations = response.headers.get('X-ResearchOS-Citations')
    const access = response.headers.get('X-ResearchOS-Report-Access')
    const digest = response.headers.get('X-ResearchOS-Report-Digest')
    const standalone = !!citations && citations !== 'checked'
    const report = await response.json() as Report
    // Old servers may omit access altogether. Never infer permission to read
    // uncited material from the absence of a read-only header.
    const coverageDigest = !standalone && access === 'interactive' && report.mode === 'live' &&
      report.library_titles?.length && digest && /^[a-f0-9]{64}$/.test(digest) ? digest : undefined
    return {
      report, coverageDigest,
      standalone,
      continueOnly: citations === 'checked' && access === 'continue-only' && report.mode === 'live'
        && report.status === 'insufficient_evidence' && !!report.study_papers?.length
        && report.study_papers.every(paper => paper.status === 'missing'),
      readOnly: standalone || (access !== null && access !== 'interactive'),
      nativeDownloads: response.headers.get('X-ResearchOS-Native-Downloads') === '1',
    }
  })
}

export function readEvidenceCoverage(runId: string, digest: string, signal: AbortSignal) {
  const path = '/api/runs/' + encodeURIComponent(runId) + '/evidence-coverage?report_sha256=' + encodeURIComponent(digest)
  return api<EvidenceCoverage>(path, { cache: 'no-store', signal })
}

export function reportAttachment(path: string, signal: AbortSignal) {
  return api(path, { cache: 'no-store', signal }, async response => {
    if (!/^attachment(?:;|$)/i.test(response.headers.get('Content-Disposition') ?? '')) {
      throw new Error('未收到可下载的报告，请重新核对。')
    }
    return response.blob()
  })
}
export function post<T>(path: string, data: object = {}, signal?: AbortSignal): Promise<T> {
  return api<T>(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data), signal })
}
export function revisionHeaders(revision?: string): Record<string, string> {
  return revision ? { 'X-ResearchOS-Revision': revision } : {}
}
export function pdfHeaders(digest?: string | null): Record<string, string> {
  return digest ? { 'X-ResearchOS-PDF': digest } : {}
}
export async function uploadPdf(file: File, paperId?: string, revision?: string): Promise<LibraryPaper> {
  if (!file.size || file.size > 40 * 1024 * 1024) throw new Error('请选择非空且不超过 40 MiB 的 PDF 文件。')
  const title = file.name.replace(/\.pdf$/i, '').trim().slice(0, 500) || '未命名论文'
  const path = paperId ? `${paperId}/pdf` : `import?title=${encodeURIComponent(title)}`
  return api<LibraryPaper>(`/api/library/${path}`, {
    method: 'POST', headers: { 'Content-Type': 'application/pdf', ...revisionHeaders(revision) }, body: file,
  })
}
