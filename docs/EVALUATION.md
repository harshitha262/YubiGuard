# Independent evaluator review (self-assessment, evidence-based)

Stance: score only what is implemented **and** tested/measured *after the final code change*. Not a prediction of the real outcome; the defense portion depends on you. Everything below was re-verified in the final round.

| Criterion | Max | Score | Evidence for | Deductions |
|---|---|---|---|---|
| Correctness & invariants | 35 | **29** | 16 invariants verified by `tools/verify_invariants.py` (all pass; the 8 with DB-level mechanisms confirmed in the live catalogue); 251/251 tests, 0 xfail, stable over 5 runs; Hypothesis properties; stale-attempt fencing defect found and fixed; PII-redaction leak found and fixed; direct SQL checks on the 120-call run show zero anomalies; no unsound SAFE in 44 SAFE audits | held-out F1 0.74, critical recall 0.85, 24/417 false CRITICALs (set B); paraphrase recall weak in 3 categories; real LLM never exercised; isolation not enforced by RLS |
| Engineering rigor | 25 | **20** | modular packages; strict TS build; 21 Python pins proven a complete closure (`--no-deps`); lockfile; Docker files statically validated (43 checks) and image contents simulated, incl. a test stage; one-command runner verified; 8 live-API dashboard tests; honest docs generated from results | **Docker never actually run**; no CI workflow file; dashboard never in a real browser; idempotent `schema.sql` but no versioned migrations; `api/app.py` is large |
| Performance & quantitative depth | 20 | **14** | re-measured p50/p95/p99 for rule engine, service ingestion, **HTTP API**, queue wait, end-to-end; worker scaling 1→16; 1×/10×/burst arrivals; fault run; baseline vs optimised (1.5×, honestly modest) | single vCPU shared with Postgres and the load client; LLM latency simulated; no 24 h soak; ±20 % run-to-run variance; no CPU/memory time series |
| Technical defense | 20 | **14 (conditional)** | defense pack updated, trade-offs and weaknesses enumerated | only achievable if *you* can explain the code; I cannot score your live performance |
| **Total** | 100 | **≈ 77** | | |

## Final-round verification summary
| Item | Result |
|---|---|
| 4 xfails | all four were real recall gaps (not invariant violations); two also exposed a PII-redaction leak. Fixed with general rules (+ benign twins); xfail removed only because tests genuinely pass |
| 16 invariants | all verified (tests + live DB objects); one real fencing defect found and fixed under INV-012/009 |
| Full suite | 251 collected / 251 passed / 0 failed / 0 skipped / 0 xfailed, 11–12 s, 5 identical runs; 200 passed in a simulated test image (before the 51 fee/EMI/simulated-evaluator-cost regression tests were added) |
| 120-call end-to-end | 120/120 audited; dup/conflict/malformed handled; 120/120 invariant re-verifications; zero DB anomalies; 3.0 s; all 44 SAFE audits sound; 1 labeled-positive call SAFE = simulated-LLM detection miss |
| Docker | **UNVERIFIED** (static + simulation only) |
| Dashboard | 8 jsdom tests pass against live API; **real browser UNVERIFIED** |
| Benchmarks | all re-run; numbers in README are generated from the JSON |

## Red-team log (attacks actually performed, cumulative)
| Attack | Result |
|---|---|
| Negation evasion ("can't promise… but we guarantee") | real bug → fixed (overlapped matching) |
| Unicode: zero-width, fullwidth, bidi, soft hyphen, Cyrillic/Greek homoglyphs | homoglyphs bypassed → fixed |
| Dotted / spelled-out card & Aadhaar numbers | evaded detection **and redaction** → fixed (policy 2026.12.3) |
| Pathological regex inputs | worst case < 1 s |
| Prompt-injection framing break-out; compromised-LLM simulation | contained |
| Hallucinated evidence; extra JSON fields; malformed JSON | rejected → REVIEW_REQUIRED |
| Duplicate/concurrent submit (25 threads); 12 concurrent re-evaluations | one call; unique revisions |
| Zombie worker commit while a newer attempt holds the job | **found: zombie could commit → fixed (fencing)**; zombie requeue/dead-letter also fenced |
| Poison job; transient write failures | safe-fail audit or DEAD, never fabricated SAFE |
| Cross-tenant reads/writes on every endpoint | 404 everywhere |
| SQL-injection strings | inert |
| 200 wrong API keys | unthrottled → fixed |
| Lease shorter than evaluation time | double-work risk → startup guard |
| Direct SQL tampering with audits/policies/job states | rejected by triggers |

## Open issues
**Critical (to submission):** 1. Docker deployment has never been run (PDF: container-init failure = instant failure). Statically validated + simulated is *not* the same.
**Major:** 2. False CRITICAL alarms on unusual negation phrasing (24/417 on set B). 3. Paraphrase recall: unauthorized-recommendation 0.34, prompt-injection 0.43 (B). 4. Real LLM path untested live; contextual numbers are the mock's. 5. Tenant isolation is application-level (no RLS). 6. Dashboard never opened in a real browser.
**Moderate:** per-process rate limiters; unbounded `audit_events`; O(n) `COUNT(*)` on the list endpoint (HTTP list p50 ≈ 11 ms at ~2.4k calls); unauthenticated `/v1/health` reveals queue counts; unversioned schema migrations; demo API keys in compose; image digests not pinned; no soak test.
**Minor:** confusables fold lossy for genuine Cyrillic/Greek; `monitored`-only openers not accepted as disclosure (policy choice); "we record" not matched; `./out` bind-mount may be unwritable for the non-root container user on Linux hosts (report silently skipped).

## Recommendation
**CONDITIONAL GO.** Submit **only after** `docker compose up --build` (and the `tests` profile) succeed on your machine. If they fail and cannot be fixed quickly, treat it as **NO-GO**, because the PDF's instant-failure rule is the single biggest risk to this submission. Shortlisting is not guaranteed; ≈77/100 is a self-assessment, not a forecast.
