export type Mode = 'offline' | 'papers' | 'live'
export type Decision = 'approve' | 'deny'
export type JobState = 'queued' | 'running' | 'completed' | 'partial' | 'insufficient_evidence'
  | 'awaiting_approval' | 'failed' | 'incomplete'

export interface Config {
  mode: Mode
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
  provider: 'deepseek' | 'compatible'
  base_url: string
  model: string
  has_key: boolean
  openalex_enabled: boolean
  has_openalex_key: boolean
  legacy_available: boolean
  editable: boolean
  storage_error: string | null
}
export interface Task {
  id: string
  objective: string
  depends_on: string[]
  query: { terms: string[] }
}
export interface Plan { version: number; gap_id?: string; tasks: Task[] }
export interface JobTask { task_id: string; status: string; reason?: string }
export interface JobListItem {
  run_id: string
  question: string
  status: JobState
  mode: Mode
  report_ready: boolean
  model?: string
  finished_at?: string
}
export interface Run extends JobListItem {
  plans: Plan[]
  tasks: Record<string, JobTask>
  stop_reason?: string
  gap?: { description: string; gap_id: string; acceptance?: string }
  approval?: { description: string }
  error?: { message: string }
  cancel_requested: boolean
  remaining: { tools: number; models: number; rounds: number } | null
  source_count?: number
  publication_years?: [number, number] | null
  publication_dates?: [string, string] | null
  research_date?: string | null
  paper_sort?: 'relevance' | 'recent' | 'citations' | null
  paper_sources?: ('search_arxiv' | 'search_openalex')[] | null
  usage: { local_tool_calls: number; external_tool_calls: number; model_calls: number; cost?: number | null; input_tokens?: number; output_tokens?: number }
}
export interface TraceEvent {
  event_id: number
  node: string
  task_id?: string
  event_type: string
  public_summary: string
  timestamp: string
  details: { task_ids?: string[]; provider?: string; error_code?: string }
}
export interface Evidence {
  evidence_id: string
  exact_span: string
  snapshot_id: string
  scope: string
  locator: { start: number; end: number }
}
export interface Source {
  title: string
  canonical_url: string
  source_type: string
  retrieved_at: string
  published_at?: string | null
  cited_by_count?: number | null
  citation_count_retrieved_at?: string | null
}
export interface Card { evidence: Evidence; source: Source; verified: boolean }
export interface Claim { claim_id: string; kind: string; text: string; evidence_ids: string[] }
export interface Report {
  title: string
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
}
export interface Archive {
  id: string
  suite: string
  mode: string
  bundled?: boolean
  version?: string
  finished_at?: string
}
export interface Evaluation {
  id: string
  manifest: {
    mode: string
    suite: string
    version: string
    dataset?: { version: string; provenance: string }
    label_statuses?: string[]
    tasks?: number
    attempts?: number
    cases?: number
    human_reviews?: number
    passed?: number
    successful?: number
    system_errors?: number
  }
  metrics: { strategy: string; name: string; layer: string; value: string;
             numerator: string; denominator: string; samples: string }[]
  records: { task_id?: string; id?: string; case?: string; strategy?: string;
             success?: boolean; status?: string; passed?: boolean; failures?: string[] }[]
}

export async function api<T>(path: string, options?: RequestInit): Promise<T> {
  const response = await fetch(path, options)
  if (!response.ok) {
    let detail: unknown
    try { detail = (await response.json()).detail } catch { detail = null }
    if (Array.isArray(detail)) detail = detail.map(item => item.msg).join('；')
    throw new Error(typeof detail === 'string' ? detail : `请求失败（${response.status}）`)
  }
  return response.status === 204 ? undefined as T : response.json() as Promise<T>
}
export function post<T>(path: string, data: object = {}): Promise<T> {
  return api<T>(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) })
}
