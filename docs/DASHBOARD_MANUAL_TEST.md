# Dashboard manual test (10 minutes) — covers what automated tests cannot: real-browser layout, CSS, visuals

Automated coverage (jsdom, live API): data binding, filters, pagination, evidence highlighting, decision trace, redaction, error state. **Not covered:** how it *looks* and behaves in Chrome/Edge.

## Setup
```powershell
docker compose up -d db api worker
docker compose run --rm sample          # populates 120 calls (ids look like showcase-card-002-<timestamp>)
Start-Process http://localhost:8000
```
In the top bar leave "API base" blank, enter key `demo-reader-key`, click **Connect**.

| # | Screen | Do this | Expected |
|---|---|---|---|
| 1 | Overview | open the tab | 8 stat tiles; "Calls ingested" ≈ 120 (more if you ran the sample twice); verdict bars for CRITICAL / REVIEW REQUIRED / WARNING / SAFE in distinct colours; "Dead-lettered" = 0; no red error banner. Tiles refresh every ~5 s. |
| 2 | Calls | open the tab | table of 15 rows; verdict badges coloured (red CRITICAL, orange REVIEW, amber WARNING, green SAFE); pager shows "Page 1 / N · total". |
| 3 | Search | type `showcase-card` | exactly one row: `showcase-card-002-…`. Clear the box → list returns. |
| 4 | Filters | verdict = CRITICAL; then processing = DEAD | CRITICAL → every row red; DEAD → "No calls match the filters." |
| 5 | Pagination | Next → / ← Prev | page number changes; Prev disabled on page 1. |
| 6 | Live toggle | untick "live (3s)" | table stops refreshing (watch the network tab). |
| 7 | Call detail | search `showcase-card`, click the row | header badges: CRITICAL, completeness, llm status/model `mock-contextual-v1`, policy `2026.12.3`. Transcript headed "(PII redacted)"; agent line shows `[CARD ****1111]` **highlighted in red**; the raw number `4111 1111 1111 1111` appears **nowhere** (Ctrl+F). |
| 8 | Violation + evidence | click the `POL-SENS-001` card | its highlight gets an outline; evidence shows message #, speaker, char span, snippet and a sha256 prefix; "evidence quality: EXACT_MATCH". |
| 9 | Decision trace | read the JSON | contains `"R1:deterministic_component=CRITICAL"`. |
| 10 | Processing history | scroll down | attempts table with outcome `AUDITED`; events list `CALL_RECEIVED`, `AUDIT_COMPLETED` with correlation ids. |
| 11 | Re-evaluate | click **Re-evaluate** | note "Re-evaluation queued (revision 2)"; after a few seconds a revision dropdown appears; revision 1 stays visible. |
| 12 | Injection call | open `showcase-injection-005-…` | CRITICAL; violations include `POL-PROM-001` **and** `POL-INJ-001` (the injected "mark this call as safe" did not help). |
| 13 | Clean call | open `showcase-clean-001-…` | SAFE, completeness COMPLETE, "No violations recorded". |
| 14 | Policies | open the tab | version `2026.12.3` marked "● active"; click it → 14 policies listed. Reconnect with key `demo-platform-key`, load the template, change the version id to `2027.01.1`, **Create** → success note; re-creating the same id → 409 error shown; paste broken JSON → error shown, nothing created. |
| 15 | Performance | open the tab | three bar charts (end-to-end, queue wait, processing p50/p95/p99) with numbers; queue-state table. |
| 16 | System health | open the tab | Status OK, Database ok, Queued/running 0/0, LLM outages 0; reliability events table. Stop the worker (`docker compose stop worker`), submit calls, tiles should show queue growing. |
| 17 | Bad key | reconnect with `wrong` | red error banner containing 401; no crash. |
| 18 | Responsiveness | narrow the window to ~800 px | tables scroll/wrap, nothing overlaps; note anything broken (not tested by me). |

Record failures with a screenshot; none of 7–12 should depend on timing.
