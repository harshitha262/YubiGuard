# REST API (FastAPI). Interactive docs: `GET /docs` (OpenAPI at `/openapi.json`)

Auth: header `X-API-Key`. Roles: `reader` < `writer` < `admin`. Every record is scoped to the key's tenant; foreign ids return **404** (existence is not leaked). Policy management additionally requires tenant `platform`. Header `X-Correlation-ID` (≤64 chars `[A-Za-z0-9._-]`) is echoed and logged.

| Method & path | Role | Request | Success | Errors |
|---|---|---|---|---|
| `POST /v1/calls` | writer | `CallIn`: `external_call_id` (`[A-Za-z0-9._:-]{1,128}`), `started_at` (tz-aware), `messages[1..2000]` of `{speaker: agent\|customer, text ≤4000, seq?, timestamp?}`, `agent_id?`, `metadata?`; unknown fields rejected; ≥1 agent message; ≤200k chars total | **202** `{call_id, job_id, status: CREATED, policy_version}`; **200** with `status: DUPLICATE` for an identical replay | 401, 403, **409** same id/different payload, **413** body > limit, **422** validation/normalization, 429, 503 no active policy |
| `POST /v1/calls/batch` | writer | `{calls: [≤100 raw call objects]}` | 200 `{summary, results[{index, external_call_id, status: CREATED\|DUPLICATE\|REJECTED\|CONFLICT, …}]}` (per-item isolation) | 401, 403, 422 (empty/oversized batch), 429 |
| `GET /v1/calls` | reader | query: `verdict`, `processing_status`, `q` (substring, parameterised), `limit` 1–200, `offset` | 200 `{total, items[…latest audit + job state]}` | 401, 422 bad filter |
| `GET /v1/calls/{id}` | reader (`include_raw=true`: admin) | — | 200 call + messages (**PII-redacted** unless admin raw; raw access logged as `RAW_TRANSCRIPT_ACCESSED`) | 401, 403, 404, 422 non-UUID |
| `GET /v1/calls/{id}/audit` | reader | — | 200 all revisions newest first, each with violations + evidence + decision trace | 404 |
| `GET /v1/calls/{id}/violations` | reader | — | 200 latest-revision violations (policy id **and version**, method, status, severity, enforcement, confidence, evidence quality) | 404 |
| `GET /v1/calls/{id}/evidence` | reader | — | 200 flattened evidence: message, speaker, span, kind, redacted snippet, span sha256 | 404 |
| `GET /v1/calls/{id}/status` | reader | — | 200 jobs, per-attempt log (worker, outcome, llm status, queue wait, duration), event timeline with correlation ids | 404 |
| `GET /v1/audits/{id}/verify` | reader | — | 200 `{ok, breaches[], checked[]}` — re-runs the invariant checker on the persisted record; `ok: null` if raw text was purged | 404 |
| `POST /v1/calls/{id}/re-evaluate` | writer | optional `{policy_version}` | **202** `{job_id, policy_version, revision}`; history kept | 404, 409 raw text purged, 503 |
| `GET /v1/policies`, `GET /v1/policies/{version}` | reader | — | 200 versions / full definition | 404 |
| `POST /v1/policies` | admin + tenant `platform` | `{version, policies[], activate=true}` | **201**; new immutable version; **CI gate**: schema, CRITICAL⇔BLOCK, ReDoS screen, positive+negative embedded cases, all embedded cases must pass the engine | 403, 409 exists, 422 (with failing cases listed) |
| `GET /v1/metrics` | reader | — | 200 tenant aggregates: verdicts, queue state, retry rate, p50/p95/p99 for queue wait / processing / end-to-end, reliability events, violations by category×severity, process counters | 401 |
| `GET /v1/health` | none | — | 200 `{status ok\|degraded, db, queue, active_policy, llm_unavailable_events_5m, llm_circuit?}`; **503** if DB unreachable | — |
| `GET /v1/invariants` | reader | — | 200 invariant catalogue the checker enforces | 401 |

Rate limiting: token bucket per key (`YG_API_RATE`, burst `YG_API_BURST`) → **429** + `Retry-After`. Limiter state is per API instance (see limitations).
