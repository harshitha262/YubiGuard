# Technical defense pack

Format per answer: **Simple** · **Technical** · **Where / which test** · **Limits**. Practise saying the *limits* out loud; reviewers reward honesty about them.

## Basic
**1. What problem are you solving?** *Simple:* checking, after the fact and continuously, that AI phone agents didn't say anything unsafe. *Technical:* ~1.16 transcripts/s average; produce a verdict with verifiable evidence; unknown ≠ safe. *Where:* README, ARCHITECTURE. *Limits:* transcripts only, no live audio.

**2. Why hybrid rules + LLM?** *Simple:* rules are reliable but literal; an LLM understands context but can be fooled. *Technical:* deterministic findings are the authority; the LLM can only raise severity (lattice join), so it can't suppress a critical finding and can't be the sole source of CRITICAL (INV-016). *Where:* `scoring/decision.py`; `test_property_critical_absorbing_and_safe_only_when_clean`. *Limits:* rule recall is bounded by vocabulary (B-set recall 0.76); the LLM here is simulated.

**3. What does SAFE mean?** *Technical:* all components safe **and** LLM status OK **and** no transcript gaps **and** no violations. Enforced three ways: lattice, CHECK constraints, checker. *Test:* `test_inv002_db_rejects_safe_when_incomplete_or_llm_not_ok`. *Limits:* SAFE = "no violation found by this policy set", not "proven safe".

**4. Why a modular monolith + Postgres queue?** *Technical:* 1.2/s needs no broker; the decisive benefit is committing queue state and audit in **one transaction**. Measured: 69 audits/s at 8 workers on 1 vCPU. *Limits:* revisit when DB CPU > ~60% (SUBMISSION §7).

## Intermediate
**5. How do you get "effectively once" with at-least-once delivery?** *Technical:* `UNIQUE(call_id, policy_version, revision)` + `ON CONFLICT DO NOTHING`; before writing anything a worker locks the job row (`FOR UPDATE`) and proceeds only if the job is still `RUNNING` with *its* attempt number — a stale attempt is fenced (`STALE_ATTEMPT_FENCED`) and writes nothing; requeue and dead-letter are fenced the same way; crashed attempts are marked ABANDONED. *Tests:* `test_inv012_*`, `test_stale_attempt_is_fenced_while_newer_attempt_is_still_running`, `test_stale_attempt_cannot_requeue_or_dead_letter_…`, `test_worker_crash_is_recovered_by_lease_expiry`. *History:* the first version committed the audit *before* checking ownership, so a zombie could win over the current lease holder; found in the final review and fixed (AI log #9). *Limits:* LLM calls may repeat; we never claim exactly-once *delivery*.

**6. Explain `SKIP LOCKED` claiming and leases.** *Technical:* one `UPDATE … WHERE id=(SELECT … FOR UPDATE SKIP LOCKED LIMIT 1)` makes the claim atomic; `locked_until` lets another worker reclaim after a crash. A guard refuses configs where lease ≤ worst-case evaluation time. *Test:* `test_skip_locked_no_double_claim`, `test_worker_refuses_lease_shorter_than_…`. *Limits:* no heartbeat; correctness relies on the lease bound.

**7. What happens when the LLM is down?** *Technical:* timeout → one retry → FAILED; job requeued with exponential backoff + jitter; each outage is a persisted event; circuit breaker fails fast; after the last attempt the audit is EVALUATION_FAILED (never SAFE). If a deterministic CRITICAL exists it finalises immediately as CRITICAL/INCOMPLETE. *Tests:* `test_llm_outage_exhausts_retries_…`, `test_critical_violation_not_delayed_…`, `test_retry_storm_…`.

**8. How do you defend against prompt injection?** *Technical:* transcript is JSON-encoded inside a random-nonce frame, response schema forbids extra fields, quotes must exist in the cited message, and **the verdict is computed in code**. Injection text is itself flagged. *Tests:* `test_compromised_llm_cannot_suppress_deterministic_critical`, `test_injection_text_cannot_break_out_of_json_framing`. *Limits:* a compromised model can still *miss* contextual findings.

**9. How does evidence stay trustworthy?** *Technical:* evidence = (message, span, kind, redacted snippet, sha256 of the exact raw span). A deferred trigger forbids violations without evidence; `/verify` recomputes hashes from stored text. *Test:* `test_checker_detects_tampered_evidence_hash_…`. *Limits:* after the retention purge, hash re-verification is unavailable (reported as `ok: null`).

**10. Idempotency?** *Technical:* UNIQUE(tenant, external_call_id) + UTC-canonical payload hash → identical replay = 200, different payload = 409. A 25-thread race produces exactly one call. *Test:* `test_inv004_concurrent_identical_submissions_create_exactly_one_call`.

## Advanced / code-level
**11. Walk me through the negation logic and its failure mode.** *Technical:* for each match we look at the clause before it (cut at `. ! ? ; : but however…`, ≤60 chars); a policy's `unless_patterns` (anchored with `$`) suppress only if the negator is *directly* adjacent (allowing short filler such as "to", "ask you to"); `unless_match_patterns` handle "returns are **not** guaranteed". Overlapped matching ensures a suppressed earlier match can't hide a later one (the bug in AI log #1). *Failure mode:* unusual negation ("I don't have a way to promise returns") → **false CRITICAL**; measured 24/417 on set B. *Why not suppress on any negation?* "we do not charge fees and we guarantee 12% returns" would escape. Recall-biased by design.

**12. ReDoS?** *Technical:* `regex` timeout 0.25 s per search; policy patterns screened (nested quantifiers, length); per-policy finding cap 5; message ≤ 4,000 chars. *Test:* `test_pathological_inputs_do_not_cause_regex_blowup`. *Limits:* screen is heuristic; the timeout is the backstop and causes retry → safe-fail.

**13. Why Verhoeff / Luhn?** *Technical:* turn "12/16 digits" into checksum-valid numbers, cutting false CRITICALs on reference numbers (a random 12-digit passes Verhoeff 10% of the time). *Test:* `test_random_12_digit_reference_number_…`.

**14. Why is the decision a lattice and what does the property test prove?** *Technical:* verdict = join over components in a total order; joins are monotone, so adding evidence can never lower a verdict. Hypothesis checks 300 random scenarios for critical absorption, SAFE-only-when-clean, monotonicity. *Limits:* proves the decision function, not the detectors.

**15. DB-level vs code-level invariants?** *Technical:* DB constraints cannot be bypassed by a code bug (CHECK for INV-002, deferred triggers for INV-001/003, append-only/immutability triggers, state-machine trigger). The checker gives fast failure before commit and re-verification after. *Limits:* a DB superuser can still alter data; no RLS for tenant isolation.

**16. What does `/v1/metrics` percentile come from?** *Technical:* `percentile_cont` over `processing_attempts` / `audits − calls` timestamps, tenant-scoped; persisted so it works across processes.

**17. Why no DB connection during the LLM call?** *Technical:* claim → release → evaluate → new txn to finalise; otherwise slow LLM calls exhaust the pool (20 conns vs N workers).

## Benchmarks & honesty
**18. Are the numbers real?** All measured on one 1-vCPU box with Postgres on the same host; LLM latency/faults are **simulated** and labelled so. Reproduce with `benchmarks/bench_perf.py`. The 1.4× "optimised vs baseline" is modest and I say so (the `regex` library caches compiled patterns).

**19. Your held-out F1 is 0.74. Is that good?** It is the *honest* number: set B phrasings were written after the rules and never tuned on; 200/417 negatives are adversarial traps. The ~0.90 on set A is optimistic (tuned on it). After the xfail fixes the B confusion matrix is *identical* on the conversations that don't contain the phrase I tuned on — the fixes are real (targeted tests) but don't move the held-out headline, and I say so. Weakest categories: unauthorized-recommendation 0.34, prompt-injection 0.43 recall. The design response is recall bias + a human review queue + a real LLM layer, which I have **not** measured.

**20. What did AI get wrong?** Overlapped-matching/negation bug (#1), OTP redaction leak, weak Aadhaar check, env-var mismatch causing 401, homoglyph evasion, the unthrottled failed-auth path, dotted/spelled-out card numbers leaking through redaction, a stale worker able to commit before checking ownership, and a `make test` target that could never work — see `docs/AI_AUDIT_LOG.md`.

## Unexpected constraint changes (rehearse)
| Change | Answer |
|---|---|
| "Add a policy: agents must not quote interest rates without disclosure." | `POST /v1/policies` with a `required_disclosure` rule + embedded test cases; CI gate runs them; new immutable version; old audits untouched; re-evaluate calls to get a new revision. No deploy. |
| "Volume ×10." | LLM cost/latency binds first: cheaper first-pass model with escalation, sampling for SAFE-by-rules; then claim contention (batch claims), partition `audits`/`audit_events` monthly, read replica for reporting. |
| "LLM provider must be swapped." | Implement `LLMProvider.complete()`; evaluator, breaker, validation and decision are provider-agnostic. `AnthropicProvider` is the template. |
| "A tenant needs data residency / deletion." | Retention purge already nulls raw text keeping hashes+redacted evidence; add per-tenant schema or RLS for hard isolation. |
| "Make the system stop false CRITICAL alarms." | Add an LLM adjudication step that can *annotate* (not downgrade) deterministic CRITICALs for reviewers; or tighten rules per-policy with measured B-set impact. Downgrading automatically would break INV-001 — explain why that's deliberate. |
| "Real-time (during the call)?" | Out of scope: needs streaming ASR and sub-second budget; the rule engine alone runs at p99 0.66 ms/call so a streaming variant of the deterministic layer is plausible; LLM layer would be async. |

## Hardest questions to expect
* "Prove 100k calls/day." — I can't. Measured headroom: 69 audits/s (8 workers, sim. LLM) vs 1.16/s; no 24-hour run was done.
* "Why does a benign call get CRITICAL?" — adjacency-limited negation; known, measured, documented; trade-off against evasion.
* "Show me the real LLM working." — Not available in my environment; adapter + mocked-HTTP tests only. Say so.
* "Does Docker work?" — Honest answer: statically validated and simulated, never actually run in my build environment; I ran it on my machine before submitting (say what happened).
