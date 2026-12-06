# Problem 4 - AI Voice Agent Safety & Invariant Verification (YubiGuard)

**Candidate Name:** Sinde Harshitha Bai  
**Institution & Roll Identifier:** VIT Vellore | 23BBS0124  
**GitHub Repository Link:** https://github.com/harshitha262/YubiGuard  
**Original Implementation Commit:** 1eae5e4ccefd5cbad264e3a87b4be2b788536328

## 1. Problem Definition

YubiGuard continuously audits autonomous voice-agent transcripts for policy violations and safety breaches at a target scale of 100,000 calls per day. Every finding must include traceable evidence. Failed, incomplete, or uncertain evaluations must never be classified as SAFE. The current implementation audits transcripts, not live audio or telephony.

## 2. Solution Approach with Use Case

YubiGuard combines deterministic policy checks with an advisory LLM evaluator. Deterministic rules identify sensitive disclosures, prohibited promises, misleading claims, and other policy violations. The LLM handles contextual cases where meaning depends on conversation context.

For example, when an agent makes an unauthorized financial recommendation, YubiGuard detects the relevant statement, records supporting evidence, assigns a risk classification, and exposes the result for human review.

## 3. User Interface Design

A React and TypeScript dashboard displays audited calls, risk classifications, policy violations, evidence, and audit status. Reviewers can inspect flagged conversations and distinguish SAFE, WARNING, REVIEW_REQUIRED, and CRITICAL outcomes.

## 4. System Architecture & Technical Approach

The system uses FastAPI, PostgreSQL, asynchronous workers, and a React dashboard. Calls enter through the API and are processed by the audit engine. Versioned policies and deterministic checks run before optional contextual LLM evaluation. Results and evidence are stored in PostgreSQL.

The implementation includes Unicode normalization, sensitive-data detection, evidence validation, strict structured-output parsing, regex timeouts, retries, token-bucket rate limiting, and circuit-breaker handling. Workers use leases, backoff, dead-letter handling, and attempt fencing to protect against stale processing.

## 5. Invariants, Concurrency & Edge Conditions

The framework enforces 16 invariants through database constraints, triggers, application checks, and pre-commit validation. Important guarantees include:
- Invalid or incomplete evaluations cannot become SAFE.
- Audit evidence must be traceable to the transcript.
- Duplicate and conflicting submissions are handled safely.
- Stale workers cannot commit results after losing job ownership.
- Malformed LLM output, timeouts, and provider failures are handled without silently accepting unsafe results.

## 6. Empirical Benchmarks & Performance Metrics

The Docker sample processed 120 calls and reported 36 WARNING, 20 REVIEW_REQUIRED, 43 SAFE, and 21 CRITICAL outcomes. It also exercised duplicate, conflict, and malformed-input cases. The run reported zero invariant breaches.

The full Docker test profile passed 251 tests. Frontend tests passed 8/8, and the production frontend build succeeded.

On a local Windows development environment, the audit engine processed 600 calls at approximately 895 calls/second, with p95 latency of 2.783 ms. Worker throughput increased from 6.0 audits/second with one worker to 44.7 with eight workers.

On held-out Dataset B, the reported precision was 0.715, recall 0.776, and F1 score 0.744. These results indicate that contextual and adversarial categories still need improvement.

All performance figures are local development measurements, not production capacity guarantees.

## 7. Trade-Off Analysis & Scalability Limits

Deterministic checks provide predictable and explainable results, while LLM evaluation improves contextual coverage at additional latency and cost. The system uses asynchronous workers and retries to improve throughput and resilience.

Current limitations include transcript-only auditing, untested live Anthropic API integration, application-level tenant isolation, per-process API rate limiting, and no sustained 100,000-call production benchmark. Some adversarial categories, particularly prompt injection and unauthorized recommendations, require further improvement.

## 8. AI Assistance Audit Log

**Tools used:** Claude (Anthropic) for primary development and pair programming; ChatGPT (OpenAI) for debugging, Windows compatibility, Docker and frontend verification, benchmark execution, and submission preparation.

**Flawed AI suggestion and correction:** A suggested non-overlapping text search using `finditer` missed overlapping policy phrases in the negation guard. A positive regression test exposed the issue. The implementation was corrected using overlapping matching and a regression test to prevent recurrence.