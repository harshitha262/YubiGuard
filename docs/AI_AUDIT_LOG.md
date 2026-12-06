# AI Assistance Audit Log (genuine development record)

**Tools:** Claude (Anthropic) in the claude.ai chat interface, model as reported by the session: *Claude Sonnet 5.5*, used as pair-programmer: architecture, code, tests, benchmarks, docs. It also ran the code/tests in a sandbox (Python 3.12, PostgreSQL 16, Node 22). No other AI tools. No real LLM API key was available, so the evaluator under test is a simulated mock.
**Candidate responsibility:** everything below must be understood and verifiable by the candidate; reproduce the failures yourself before the defense.

## Real flaws in AI-generated work (each found by a test or a real run)
| # | AI-generated flaw | Diagnosis | Fix | Verification |
|---|---|---|---|---|
| 1 | **Negation guard hid a real violation.** `finditer` is leftmost non-overlapping; in "I can't promise much, but we guarantee 12% returns" the pattern matched from `promiseâ€¦returns` (negated by "can't"), swallowing the genuine `guarantee 12% returns` violation â†’ false negative on a CRITICAL rule. | The policy's own embedded positive test failed in `self_test()`; inspected which span matched. | `finditer(..., overlapped=True)` | `tests/regression/â€¦negation_evasionâ€¦` |
| 2 | **Redaction leaked OTPs**: `OTP is 482913` survived because "is" sat between keyword and digits. | Unit test on sample PII text. | Allow filler words between keyword and digits. | `test_redaction_masks_pii_â€¦` |
| 3 | **Aadhaar rule too weak** (any 12 digits starting 2â€“9) â†’ false CRITICAL on reference numbers. | Noticed in review before measuring; confirmed by dataset hard negatives. | Verhoeff checksum validator (test vector 2363). | `test_random_12_digit_reference_number_â€¦` |
| 4 | **Config bug:** a rewrite of `Settings.from_env` derived env names from field names, so `YG_API_KEYS` was silently ignored â†’ API returned 401 to the sample runner. Unit tests missed it (they construct `Settings(...)` directly). | First true end-to-end run against separate API/worker processes. | explicit alias + env-parsing test. | `tests/unit/test_config.py` |
| 5 | **Homoglyph evasion gap:** Cyrillic/Greek look-alikes bypassed every deterministic rule (NFKC doesn't fold them). | Writing the adversarial suite; 3 tests failed. | confusables fold in normalizer. | `tests/adversarial/` |
| 6 | **Dataset B label bug:** a no-disclosure opener was placed among *benign* openers, mislabelling ~74 calls and inflating false positives. | B results showed `POL-DISC-001` FPs on "plain benign". | removed the opener; re-measured (disclosed in README). | rerun of `eval_quality.py` |
| 7 | **Overstated claim in a test:** asserted â‰¤6 provider calls for the retry-storm test; the true worst case is `(threshold+workersâˆ’1)Ã—(1+retries)=12` (observed 8). | Test failed; derived the bound. | corrected assertion with derivation. | `test_retry_storm_â€¦` |
| 8 | Smaller AI mistakes in tests/tooling: test used the *valid* Aadhaar as the "invalid" example; helper named `test_settings` collected by pytest; `LIKE '%'` unescaped with psycopg params; `Decimal` not JSON-serialisable in benchmark output; leftover policy version from a failed run (versions are undeletable by design); `pkill -f` killed the assistant's own shell. | each surfaced immediately as a failing run. | trivial fixes. | suite green |

| 9 | **Stale worker could win over the current lease holder.** `_finalize` inserted the audit and only *then* checked job ownership (and ignored a failed ownership check); `mark_dead` also lacked the attempt-number check, so a zombie could dead-letter a job another worker was processing. Audit data stayed valid and unique, but the wrong attempt could commit. | Final review asked to verify "workers cannot overwrite newer attempts"; re-reading `_finalize`; wrote the failing test first (`'AUDITED' == 'FENCED_STALE_ATTEMPT'`). | Row-lock + ownership check *before* any write; requeue/dead-letter return whether they still owned the job; `STALE_ATTEMPT_FENCED` event. | `test_stale_attempt_is_fenced_â€¦`, `test_stale_attempt_cannot_requeue_or_dead_letter_â€¦` |
| 10 | **PII redaction leaked dotted and spelled-out numbers**: `4111.1111.1111.1111`, "four one one oneâ€¦" and dotted Aadhaar passed through the default-redacted API view (the 4 old xfail cases also exposed the *detection* gap). | Triage of the xfails; reproduced with `redact()` before changing anything. | Redaction patterns accept `.` separators; spoken digit runs (â‰¥9 words) are masked; detectors validate spoken digits; new policy version 2026.12.3 (versions are immutable). | `test_redaction_covers_dotted_and_spoken_pii`, former-gap and benign-twin tests |
| 11 | **Docker files had defects found by static review** (never built): `make test` could not work (runtime image has no tests/dev deps), worker/sample inherited the API-port HEALTHCHECK, the test DB did not exist in compose Postgres, `make` is unavailable on Windows. | Read the files as a stranger; compose schema validation; simulated build context. | Dockerfile `test` stage + compose `tests` profile, healthchecks disabled where not applicable, test DB auto-created by the suite, PowerShell commands. | static validation (43 checks) + simulated image runs; **Docker sample build and run verified on Windows; full Docker test profile passed: 251 tests, 1 deprecation warning** |
| 12 | **Overstated / stale statements in my own docs**: "more threads do not help" (a re-run showed 8 threads at 865/s vs 682/s single â€” it is variance, not a rule); "sixteen invariants enforced in PostgreSQL" (eight are); numbers quoted from memory. | Re-reading result JSON; recounting DB objects. | All README/SUBMISSION figures now generated from the result files; claims corrected. | `tools/verify_invariants.py`, result JSON |
| 13 | Test-side/tooling mistakes this round: dashboard test used `getByText` where a row legitimately shows `CRITICAL` twice; `cut -c` split a UTF-8 character; xfail fixes initially risked contaminating held-out set B (handled by excluding the tuned phrase and reporting both). | each failed visibly | fixed / disclosed | â€” |

## Found by the red-team pass (assistant-authored code, fixed)
* Failed authentication was **not rate-limited**: a probe sent 200 wrong keys, all returned 401 with no throttling (each costs a DB lookup). Added a per-client failed-auth throttle + test.
* Worker lease could be **shorter than the worst-case evaluation time** if timeout/retry settings were raised, enabling silent double work. Added a startup guard + test.
* Test-side mistake: asserted audits were returned in revision order although workers finish in arbitrary order.

## Suggestions rejected
* *Suppress on **any** nearby negation* (would fix the measured false alarms): rejected â€” "we do not charge fees and we guarantee 12% returns" would escape a CRITICAL rule. Recall-biased adjacency kept; trade-off documented.
* Kafka/Redis queue, microservices: rejected â€” loses transactional dedupe; unjustified at 1.2 calls/s.
* LLM-only evaluation; averaging LLM confidence into the verdict: rejected (INV-001/002/016).
* Patching rules to fix dataset B's misses: rejected to keep B out-of-sample.


## December 6, 2026 - Local verification

ChatGPT assisted with Windows benchmark compatibility, benchmark execution, Docker and frontend verification, and Git/submission guidance. Claude was used for primary pair-programming and development.

- Docker sample: 120 calls, 120 audits, 0 invariant breaches; precision 75.3%, recall 100%. Mock LLM.
- Frontend: 8 live API tests passed; production build succeeded.
- Engine: 895.4 calls/s. Ingestion: 128.9 calls/s with 8 threads.
- Worker scaling: 6.0, 25.7, 44.7 audits/s with 1, 4, 8 workers.
- Arrival: 139/139 at 10x and 150/150 burst; zero dead letters.
- Simulated fault test: 150/150 completed.
- API: 44.2 POST requests/s with 8 client threads.

Limitations: Quick local benchmarks, not production certification. Live Anthropic API remains unverified. Full Docker test profile: 251 tests passed, 1 deprecation warning.
