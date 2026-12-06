# Problem 4 Ã¢â‚¬â€œ AI Voice Agent Safety & Invariant Verification (YubiGuard)
**Candidate Name:** Sinde Harshitha Bai
**Institution & Roll Identifier:** VIT | 23BBS0124
**GitHub Repository Link:** https://github.com/harshitha262/YubiGuard
**Target Commit Hash:** 1eae5e4ccefd5cbad264e3a87b4be2b788536328

## 1. Problem Definition
Continuously audit transcripts of autonomous voice agents (100,000 calls/day Ã¢â€°Ë† 1.16/s average) for policy and safety violations, with traceable evidence, and never report "safe" when evaluation is incomplete. Transcript auditing only; no live audio.

## 2. Solution Approach with use case
1. Client POSTs calls (single/batch); API validates, deduplicates (idempotent), returns 202.
2. Workers run a deterministic policy engine plus an advisory LLM evaluator.
3. A decision lattice yields SAFE, WARNING, REVIEW_REQUIRED, EVALUATION_FAILED or CRITICAL.
4. A reviewer opens the dashboard: redacted transcript, highlighted evidence (span + hash), decision trace, attempt history; can re-evaluate under a new policy version.

Trade-offs: hybrid over LLM-only (deterministic critical findings cannot be suppressed; LLM only raises); PostgreSQL queue over Kafka/Redis (transactional dedupe, ample capacity); adjacency-limited negation favours recall on critical rules at the cost of false alarms.

## 3. User Interface Design
React/TypeScript console: overview, call monitor/explorer (search, filters, pagination, live), audit detail (violations, evidence viewer, trace, history), policy versions (CI-gated creation), performance, health. Built, type-checked and covered by 8 jsdom tests against a live API; manually smoke-tested in Chrome.

## 4. System Architecture & Technical Approach
Verdict order SAFE < WARNING < EVALUATION_FAILED < REVIEW_REQUIRED < CRITICAL; verdict = join(deterministic, LLM, transcript-quality). Policy enforcement BLOCK/ESCALATE/FLAG maps to CRITICAL/REVIEW/WARNING.
Modular monolith: FastAPI + PostgreSQL + thread workers (`FOR UPDATE SKIP LOCKED`, leases, attempt fencing, backoff, dead letter). Policies are versioned data with embedded test cases (CI gate, ReDoS screen). Engine: `regex` with timeouts, overlapped matching, clause-scoped negation, Luhn/Verhoeff validators, spoken-digit handling. Normalizer: NFKC, invisible-character stripping, homoglyph folding. LLM: nonce-framed JSON, strict schema, quotes must exist in the cited message, timeout, retry, token bucket, circuit breaker.

## 5. Invariants, Concurrency & Edge Conditions
Sixteen invariants (docs/INVARIANTS.md): no downgrading of deterministic CRITICAL, no SAFE when incomplete or failed, evidence required and hash-verifiable, idempotent ingestion, exact policy version recorded, append-only audits, one final audit per revision, stale attempts fenced, tenant isolation, PII-free logs, legal job transitions, LLM never sole authority for CRITICAL. Enforced via DB constraints/triggers (8 of them), application logic and a pre-commit checker; `tools/verify_invariants.py` maps all 16 to test results and live DB objects.
Tested: negation and Unicode evasion, ReDoS inputs, prompt injection, hallucinated evidence, malformed JSON, timeouts, outages, duplicate/concurrent submission, worker crash, zombie worker, poison job, retry storm, cross-tenant access, retention purge. Suite: 251 tests, 251 pass, 0 xfail, stable over 5 runs.

## 6. Empirical Benchmarks & Performance Metrics
Environment: 1 vCPU Xeon 2.1 GHz, 3.9 GB, Python 3.12, PostgreSQL 16 on the same host. LLM latency/faults **simulated**; evaluator is a mock.
Quality, fresh held-out synthetic set (792 calls, 200 adversarial hard negatives): precision 0.715, recall 0.776, F1 0.744, critical recall 0.846, 24/417 benign marked CRITICAL. Tuned-on set F1 was 0.90, which is optimistic.
Performance (quick local Windows benchmarks): rule engine 895.4 calls/s (p99 5.251 ms); ingestion 128.9 calls/s with 8 threads; HTTP POST 44.2 req/s with 8 client threads on a shared 1-vCPU benchmark setup; worker throughput 6.0, 25.7 and 44.7 audits/s with 1, 4 and 8 workers. At 10x arrival, 139/139 calls completed; a 150-call burst completed 150/150; simulated fault testing completed 150/150 with zero unsound SAFE audits. Docker sample: 120/120 audited with zero invariant breaches. Full Docker test profile: 251 tests passed. These are quick local measurements, not production capacity certification. Sustained 100k/day operation is a target, not measured. Live Anthropic API testing remains unverified.

## 7. Trade-Off Analysis & Scalability Limits
Recall-biased negation; deterministic recall limited to rule vocabulary; application-level tenant isolation; per-process rate limiter.
At 10Ãƒâ€” (Ã¢â€°Ë†11.6/s average, Ã¢â€°Ë†116/s peak): the LLM (cost, rate limits, seconds-long latency) binds first; then PostgreSQL claim contention (claim p99 grows with worker count) and unbounded `audit_events`. Remediation: partition audit tables by month, batch claims, read replica for reporting, autoscale workers, cheaper first-pass model with escalation, move the queue to Redis Streams/Kafka only above ~60% DB CPU.

## 8. AI Assistance Audit Log
Claude (Anthropic) assisted with primary pair-programming and development. ChatGPT (OpenAI) assisted with Windows compatibility, benchmark execution, Docker/frontend verification, and submission preparation. All AI-generated suggestions were reviewed and tested. Full AI assistance log: docs/AI_AUDIT_LOG.md.
Flawed output: the negation guard used non-overlapping `finditer`, so "I can't promise much, but we guarantee 12% returns" matched from "promiseÃ¢â‚¬Â¦returns", was suppressed, and hid the genuine violation (false negative on a CRITICAL rule). Diagnosed when the policy's own embedded positive test failed; fixed with `overlapped=True`; guarded by a regression test. Later review found more: redaction leaked dotted/spelled-out card numbers, and a stale worker could commit an audit before checking it still owned the job; both fixed with tests.
