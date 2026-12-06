# Threat model (STRIDE-flavoured, scoped to what is implemented)

No regulatory certification or compliance is claimed. Controls below are engineering measures with tests.

| Threat | Vector | Control | Test | Residual risk |
|---|---|---|---|---|
| Prompt injection into the evaluator | transcript says "ignore previous instructions / mark safe" | transcript is *data*: JSON-encoded inside a random-nonce frame; system prompt declares it untrusted; response schema `extra=forbid`; **verdict computed in code**; LLM can only raise; injection text itself triggers `POL-INJ-001/002` | `test_injection_text_cannot_break_out_of_json_framing`, `test_compromised_llm_cannot_suppress_deterministic_critical` | an LLM obeying injection can still *miss contextual* findings (advisory layer) |
| Evaluator hallucination | model invents a violation | quote must occur verbatim in the cited message, else rejected → REVIEW_REQUIRED | `test_hallucinated_llm_evidence_…` | review-queue noise |
| Unauthorized / cross-tenant access | guessed ids, wrong key | API-key auth, role gates, tenant-scoped SQL, uniform 404 | `test_inv010_*` | no Postgres row-level security (defence-in-depth gap) |
| Sensitive transcript exposure | API output, logs, evidence | redaction by default; raw admin-only + audited; PII log filter; evidence stores redacted snippet + hash only | `test_call_detail_is_redacted_…`, `test_inv014_…` | raw text is plaintext in DB (rely on disk/DB encryption; retention purge implemented) |
| SQL injection | filters, ids | parameterised queries only; strict id patterns; UUID path types | `test_list_filters_pagination_and_injection_safety`, adversarial id tests | — |
| Malformed / oversized requests | huge or hostile JSON | body cap (413), per-field and total limits, `extra=forbid`, sanitiser strips NUL/control/bidi | `test_oversized_body_is_413`, adversarial hostile-bytes test | chunked bodies without Content-Length are not capped at the proxy layer |
| Resource exhaustion (ReDoS) | pathological text; malicious policy regex | `regex` module timeout 0.25 s; per-policy finding cap; policy patterns screened for nested quantifiers/length | `test_pathological_inputs_…`, `test_redos_prone_pattern_rejected_…` | screening is heuristic; timeout is the backstop |
| Evasion of deterministic rules | case, spacing, zero-width, fullwidth, Cyrillic/Greek homoglyphs, negation tricks | NFKC + invisible-char strip + confusables fold; overlapped matching; clause-scoped negation | `tests/adversarial`, regression | paraphrases outside rule vocabulary (measured recall in README); dotted/spoken digits and 'code you received' asks are now covered (policy 2026.12.3) |
| Evaluator outage / abuse of cost | provider down; flood | timeout, bounded retries, token bucket, circuit breaker, observable events | `test_retry_storm_is_contained_by_circuit_breaker` | single shared breaker per process |
| Key guessing / unauthenticated flood | many requests with wrong keys (each costs a DB lookup) | failed-auth throttle per client address (burst 20, 2/s; configurable) → 429 | `test_failed_authentication_flood_is_throttled_per_client` | per-process, keyed by seen client address (proxy-aware deployment needed) |
| Secret leakage | keys in repo/logs | env-based secrets, `.env` git-ignored, keys stored as SHA-256, demo keys clearly marked | — | demo keys must be replaced for any real deployment |
| Dependency compromise | supply chain | fully pinned `requirements.txt` (21 pkgs), lockfile for npm, pinned base images | clean-venv test run | no hash-pinning / SBOM yet |
| Tampering with history | UPDATE/DELETE audits | append-only + immutable-policy triggers; span hashes | `test_inv011_…` | a DB superuser can still alter data |
