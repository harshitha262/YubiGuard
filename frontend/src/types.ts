export type Verdict = "SAFE" | "WARNING" | "CRITICAL" | "REVIEW_REQUIRED" | "EVALUATION_FAILED";
export type Conn = { base: string; key: string };

export interface CallRow {
  id: string; external_call_id: string; agent_id: string | null; started_at: string; created_at: string;
  message_count: number; audit_id: string | null; verdict: Verdict | null; completeness: string | null;
  max_severity: string | null; policy_version: string | null; revision: number | null; processing_status: string | null;
}
export interface CallList { total: number; limit: number; offset: number; items: CallRow[] }
export interface Pct { p50: number; p95: number; p99: number }
export interface Metrics {
  calls: number; violations: number; audits_by_verdict: Record<string, number>; jobs_by_state: Record<string, number>;
  oldest_queued_seconds: number; retry_rate: number;
  latency_ms: { queue_wait: Pct | null; processing: Pct | null; end_to_end: Pct | null };
  reliability_events: Record<string, number>;
  violations_by_category_severity: { category: string; severity: string; n: number }[];
  process: { counters: Record<string, number>; latency_ms: Record<string, unknown> };
}
export interface Health {
  status: string; db: string; version: string; active_policy: string | null;
  queue: { queued: number; running: number; dead: number }; llm_unavailable_events_5m: number; llm_circuit?: string;
}
export interface Evidence {
  message_seq: number; speaker: string; span_start: number; span_end: number; kind: string;
  snippet_redacted: string; snippet_sha256: string;
}
export interface Violation {
  id: string; policy_id: string; policy_version: string; category: string; severity: string; method: string;
  status: string; enforcement: string; explanation: string; model_confidence: number | null;
  evidence_quality: string; evidence: Evidence[];
}
export interface Audit {
  id: string; revision: number; policy_version: string; verdict: Verdict; completeness: string; max_severity: string;
  llm_status: string; llm_model: string | null; llm_prompt_version: string | null; created_at: string;
  evaluation_ms: number | null; decision_trace: Record<string, unknown>; violations: Violation[];
}
export interface Message { seq: number; speaker: string; text: string | null; ts: string | null }
export interface CallDetail { id: string; external_call_id: string; messages: Message[]; processing_status: string | null; redacted: boolean }
export interface AttemptLog {
  attempt_no: number; worker_id: string; outcome: string; llm_status: string | null; error: string | null;
  duration_ms: number | null; queue_wait_ms: number | null; started_at: string;
}
export interface JobStatus {
  id: string; policy_version: string; revision: number; state: string; attempts: number; max_attempts: number;
  last_error: string | null; attempts_log: AttemptLog[];
}
export interface StatusResp { jobs: JobStatus[]; events: { event_type: string; correlation_id: string | null; created_at: string; detail: Record<string, unknown> }[] }
export interface PolicyVersion { version: string; checksum: string; is_active: boolean; created_at: string; policy_count: number }
