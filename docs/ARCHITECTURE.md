# YubiGuard architecture

Scope: **transcript auditing** of autonomous voice-agent calls. No live audio, ASR or telephony is processed; transcripts are an input.

## Load model
100,000 calls/day ÷ 86,400 s = **1.157 calls/s average**. A 10× peak is ≈ 11.6 calls/s; a 100× burst is ≈ 116/s. The rate is low; the hard problems are **correctness, evidence, failure handling and LLM latency** (seconds per call), not raw throughput.

## Why hybrid (A/B/C comparison)
| Option | Strength | Fatal weakness for this problem |
|---|---|---|
| A. Keyword-only | fast, deterministic | trivially evaded; no context; high FP on "never share your OTP" |
| B. LLM-only | handles paraphrase and context | non-deterministic, injectable, can be talked into "safe"; cannot be the safety authority |
| **C. Hybrid (chosen)** | deterministic rules are the *authority* for critical violations; LLM adds context and can only **raise** a verdict | rules miss paraphrases (measured, see README); LLM layer is advisory |

## Modular monolith, not microservices
One codebase, two process types (`api`, `worker`) sharing PostgreSQL. At 1.2 calls/s a broker (Kafka/Redis) adds an extra failure domain and removes the one thing we need most — **transactional deduplication and atomic finalisation in the same database transaction as the queue state**. Revisit at >60% DB CPU (see SUBMISSION §7).

## Diagrams
### 1. System context
```mermaid
flowchart LR
  VA[Voice-agent platform] -- transcripts --> YG[YubiGuard]
  YG -- evidence + verdicts --> CO[Compliance reviewers]
  YG -- redacted transcript, constrained prompt --> LLM[(LLM provider)]
  PA[Platform admin] -- policy versions --> YG
```
### 2. High-level architecture
```mermaid
flowchart TB
  C[Client / dashboard] --> API[FastAPI: auth, validation, idempotency]
  API -->|1 txn: call+messages+job| PG[(PostgreSQL)]
  W[Worker pool] -->|SKIP LOCKED claim| PG
  W --> N[Normalizer] --> D[Deterministic policy engine]
  W --> E[LLM evaluator: breaker, limiter, strict schema]
  D --> DEC[Decision lattice]
  E --> DEC --> INV[Invariant checker] -->|1 txn: audit+violations+evidence+events| PG
  API --> PG
```
### 3. Component architecture
```mermaid
flowchart LR
  subgraph api[src/yubiguard/api] A1[routes+auth+rate limit]
  end
  subgraph ing[ingestion+normalization] I1[CallIn schema] --> I2[normalize+redact]
  end
  subgraph pol[policies] P1[models+CI gate] --> P2[engine]
  end
  subgraph ev[evaluation] V1[provider abstraction] --> V2[evaluator]
  end
  subgraph sc[scoring+invariants] S1[decision] --> S2[checker]
  end
  subgraph wk[workers] W1[queue] --> W2[worker]
  end
  A1 --> I1; W2 --> I2; W2 --> P2; W2 --> V2; W2 --> S1; S2 --> R[audit repository]
```
### 4. Data flow
```mermaid
flowchart LR
  T[raw transcript] --> V[validate] --> S[sanitise: NFKC, zero-width, confusables] --> DB[(messages: stored text + sha256)]
  DB --> DET[policy matches -> spans] --> F[findings]
  DB --> LLM[nonce-framed JSON prompt] --> OUT[validated findings, quote must exist in message]
  F --> DEC[join] --> AUD[(audit + violations + evidence span hash)]
  OUT --> DEC
```
### 5. Normal processing sequence
```mermaid
sequenceDiagram
  participant C as Client
  participant A as API
  participant D as PostgreSQL
  participant W as Worker
  participant L as LLM
  C->>A: POST /v1/calls
  A->>D: INSERT call+messages+job (ON CONFLICT DO NOTHING)
  A-->>C: 202 {call_id}
  W->>D: claim job (SKIP LOCKED, lease) + attempt row
  W->>W: deterministic detect
  W->>L: evaluate (timeout, retry, breaker)
  L-->>W: JSON findings
  W->>W: decide + invariant check
  W->>D: audit+violations+evidence+job DONE (one txn, deferred constraints)
```
### 6. Failure sequence (LLM outage + crash)
```mermaid
sequenceDiagram
  participant W as Worker A
  participant D as PostgreSQL
  participant W2 as Worker B
  W->>D: claim (attempt 1)
  W->>W: LLM timeout x2 -> FAILED, breaker counts
  W->>D: LLM_UNAVAILABLE event; requeue with backoff (no audit yet)
  Note over W,D: if det CRITICAL: finalise immediately as CRITICAL / INCOMPLETE
  W--xD: crash mid-attempt (lease expires)
  W2->>D: reclaim (attempt n+1), previous attempt -> ABANDONED
  W2->>D: finalise; zombie A finishing late hits UNIQUE(call,policy,revision) -> suppressed
  Note over W2,D: attempts exhausted -> EVALUATION_FAILED (never SAFE) or DEAD letter
```
### 7. ER diagram
```mermaid
erDiagram
  calls ||--o{ messages : has
  calls ||--o{ audit_jobs : queues
  audit_jobs ||--o{ processing_attempts : attempts
  calls ||--o{ audits : audited
  policy_sets ||--o{ audits : version
  audits ||--o{ violations : contains
  violations ||--|{ evidence : requires
  messages ||--o{ evidence : points_to
  calls ||--o{ audit_events : traced
```
### 8. Deployment
```mermaid
flowchart LR
  subgraph compose[docker compose]
    db[(postgres:16)] --- api[api + dashboard :8000]
    db --- w1[worker x N]
    api --- sample[sample runner one-shot]
  end
  api -. optional .-> prov[(LLM provider API)]
```

## Components
| Component | Responsibility / I/O | Internals & data structures | Failure handling | Security | Perf | Tests |
|---|---|---|---|---|---|---|
| API & ingestion (`api/`, `ingestion/`) | HTTP in → validated `CallIn` → 202 | Pydantic v2 (`extra=forbid`), single txn insert, `ON CONFLICT DO NOTHING` | 422/409/413/429/401/403 mapped explicitly | API-key auth (SHA-256 hashed), roles, tenant scoping, body cap, rate limit | ~234–283 req/s over HTTP, ~680 calls/s service-level (1 vCPU shared with Postgres) | `test_api.py` |
| Normalization (`normalization/`) | text → sanitised stored text, ordering, gap/duplicate detection | NFKC, zero-width/bidi strip, confusables fold, stable sort by seq/timestamp | conflicting dup → 422; gaps → REVIEW_REQUIRED | PII redaction (card/Luhn, Aadhaar, PAN, phone, email, OTP) | O(n) | `test_normalizer.py`, adversarial |
| Policy management (`policies/models.py`) | versioned policies as data | Pydantic models; CRITICAL⇔BLOCK; embedded test cases; ReDoS screen | CI gate rejects failing/unsafe versions | immutable versions (DB trigger); platform-admin only | n/a | `test_policy_engine.py`, `test_api.py` |
| Deterministic engine (`policies/engine.py`) | transcript → findings with spans | compiled `regex` patterns, 0.25 s timeout, overlapped matching, clause-scoped negation, Luhn/Verhoeff validators, per-policy cap 5 | timeout → job retry → safe-fail | bounded work per message | 3,082 calls/s | unit, regression, adversarial |
| LLM evaluator (`evaluation/`) | transcript → verified findings | provider ABC; nonce-framed JSON prompt, versioned (`PROMPT_VERSION` = `eval-v2`, stored per audit as `llm_prompt_version`); `extra=forbid` response schema; quote must occur in the cited message; token bucket; circuit breaker | FAILED / INVALID states, never silent | transcript = untrusted data; no tool use; cannot alter policy | simulated latency only | `test_evaluator.py` |
| Evidence & decision (`scoring/`) | findings → verdict | join-semilattice SAFE<WARNING<EVALUATION_FAILED<REVIEW_REQUIRED<CRITICAL | unusable LLM ⇒ ≥EVALUATION_FAILED | confidence never changes verdict | O(findings) | `test_decision.py` (Hypothesis) |
| Invariant verification (`invariants/`, `schema.sql`) | enforce INV-001…016 | pure checker + DB CHECK/constraint triggers | breach ⇒ retry/event, never commit | append-only audits | µs | `tests/invariants` |
| Persistence (`audit/`, `database/`) | atomic audit write | one txn; UNIQUE(call, policy_version, revision) | rollback on any error | retention purge of raw text | pooled conns | integration |
| Workers (`workers/`) | at-least-once processing | `FOR UPDATE SKIP LOCKED`, leases, completion, requeue and dead-letter all fenced by attempt number under a row lock, backoff+jitter, dead letter | crash recovery, stale-attempt fencing, zombie suppression, poison → DEAD | no DB conn held during LLM I/O | 69 audits/s @ 8 workers (sim. LLM 100 ms) | `test_concurrency_failures.py` |
| Observability (`monitoring/`) | logs, metrics, health | JSON logs + correlation id + PII filter; counters; percentile SQL | events persisted cross-process | log redaction | negligible | INV-007/014 tests |
| Reporting API | read audits/evidence/metrics | tenant-scoped SQL | 404 for foreign ids | raw text admin-only + logged | LATERAL joins | `test_api.py` |
| Dashboard (`frontend/`) | live views | React 18 + TS strict, no chart lib | errors surfaced, never swallowed | key in sessionStorage | 52 kB gz | built + typechecked |

## Delivery semantics (stated precisely)
**At-least-once** job delivery. **Effectively-once final audit**: the final write is idempotent via `UNIQUE(call_id, policy_version, revision)` + `ON CONFLICT DO NOTHING` and fenced completion. We do **not** claim exactly-once delivery; side-effects outside the DB (LLM calls) may repeat.
