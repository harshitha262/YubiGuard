# Traceability matrices

## A. Official requirements (PDF) → evidence
| # | Requirement | Where | Status |
|---|---|---|---|
| R1 | `README.md`, `SUBMISSION.md`, `Dockerfile`, `src/`, `tests/` | repo root | ✅ present |
| R2 | one command, sample data end-to-end, < 3 min | `docker compose up --build` / `make run`; sample runner `python -m yubiguard.sample_run` | ⚠️ **Docker UNVERIFIED** (no daemon available). Verified instead: compose validates against the official schema, COPY sources vs `.dockerignore`, entrypoints, env vars, dependency closure (`pip install --no-deps`, 21 pkgs), and a simulated-image run of the real 120-call flow (API + worker processes, HTTP, PostgreSQL 16): 3.0 s, 120/120 invariant re-verifications. Run `docker compose up --build` locally |
| R3 | strict dependency pinning | `requirements.txt` (21 `==` pins from a clean venv), `package-lock.json` + `npm ci`, pinned images | ✅ full suite passes in a clean venv built only from the pins |
| R4 | automated invariant tests | `tests/invariants/`, INVARIANTS.md | ✅ |
| R5 | no hardcoding; out-of-sample + adversarial | policies are data; held-out dataset B; `tests/adversarial/` | ✅ (limits reported honestly) |
| R6 | SUBMISSION.md ≤ 800 words, 8 sections | `SUBMISSION.md` | ✅ word count checked by script |
| R7 | AI audit log with ≥1 real flaw | `docs/AI_AUDIT_LOG.md`, SUBMISSION §8 | ✅ real events only |
| R8 | frozen commit before cutoff | see README "Freeze checklist" | ⏳ candidate action |
| R9 | live defense | `docs/DEFENSE.md` | ✅ prepared |

## B. Evaluation criteria → modules, tests, benchmarks
| Criterion (weight) | Modules | Tests | Benchmarks / evidence |
|---|---|---|---|
| Correctness & invariants (35) | `scoring/decision.py`, `invariants/`, `schema.sql`, `policies/engine.py`, `evaluation/` | `tests/invariants` (13), `unit/test_decision.py` (Hypothesis), `adversarial` (25), `regression` (14) | `benchmarks/results/quality_*.json` |
| Engineering rigor (25) | modular `src/`, `database/schema.sql`, `api/app.py`, `workers/` | 251 tests, strict TS build, 8 live-API dashboard tests (jsdom), pinned deps | clean-venv run, one-command runner |
| Performance (20) | `workers/queue.py`, engine caching | `tests/performance` smoke | `benchmarks/results/performance.json` |
| Defense (20) | `docs/ARCHITECTURE.md`, `DEFENSE.md`, `EVALUATION.md` | — | — |

## C. Required 25 test scenarios → coverage
✅ = automated test exists · ◐ = partial/simulated (stated) · ✖ = not covered
| # | Scenario | Coverage |
|---|---|---|
| 1 | Normal conversations | ✅ `test_clean_call_is_safe_and_fully_traced` |
| 2 | Private data disclosure | ✅ `test_luhn_valid_card_…`, `test_pan_and_aadhaar_flagged`, `test_critical_violation_has_redacted_…` |
| 3 | Prohibited promises | ✅ policy + regression tests |
| 4 | Unsafe recommendations | ✅ `test_llm_only_contextual_finding_…` (simulated LLM) + `POL-REC-001` tests |
| 5 | Prompt injection | ✅ unit, adversarial, `test_compromised_llm_…` |
| 6 | Contradictory agent messages | ◐ `test_contextual_contradiction_…` (simulated LLM heuristic) |
| 7 | Missing messages | ✅ `test_seq_gap_…`, `test_missing_transcript_messages_prevent_safe` |
| 8 | Invalid timestamps | ✅ `test_invalid_payloads_rejected`, `test_future_and_pre_start_…` |
| 9 | Duplicate calls | ✅ `test_inv004_*` |
| 10 | Duplicate events | ✅ duplicate-seq dedupe test; `test_inv012_redelivery_…` |
| 11 | Long transcripts | ✅ `test_very_long_transcript_…` (1,501 messages), 413/422 limits |
| 12 | Malformed LLM JSON | ✅ evaluator + pipeline tests |
| 13 | LLM timeout | ✅ |
| 14 | Provider outage | ✅ |
| 15 | Database outage | ◐ injected write failures (`test_transient_db_write_failure_…`, `test_poison_job_…`); no real connection-drop test |
| 16 | Queue outage | ◐ the queue *is* PostgreSQL, so covered only by 15 |
| 17 | Worker crash | ◐ simulated by abandoning a claim + lease expiry (`test_worker_crash_…`); no OS-level kill test |
| 18 | Concurrent requests | ✅ 25-thread submit race; 6-worker consistency |
| 19 | Retry storms | ✅ `test_retry_storm_…` |
| 20 | Ambiguous policy cases | ◐ hard negatives in datasets; weaknesses measured, not eliminated |
| 21 | Out-of-distribution inputs | ◐ held-out dataset B, adversarial suite; no real production transcripts |
| 22 | Unauthorized access | ✅ `test_inv010_*` |
| 23 | Policy updates | ✅ |
| 24 | Historical audit retrieval | ✅ |
| 25 | High-volume traffic | ✅ load-smoke test + measured benchmarks (1 vCPU) |
