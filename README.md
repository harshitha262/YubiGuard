# YubiGuard — AI Voice Agent Safety & Invariant Verification
Yubi Engineering Campus Challenge · **Problem 4** · continuous audit of autonomous voice-agent conversations.

> **Scope, stated plainly:** YubiGuard audits **transcripts**. It does not process live audio, ASR or telephony. The contextual "LLM" in all bundled runs is a **simulated** evaluator (`mock`); a real provider adapter exists (`YG_LLM_PROVIDER=anthropic`) and is covered by mocked-HTTP tests, but was **not exercised against a live API** during development.

## What it does
1. Ingests single/batch call transcripts through a validated, **idempotent** API.
2. A **deterministic policy engine** (versioned policies-as-data) finds violations and records exact evidence spans.
3. An **advisory LLM evaluator** adds contextual findings (contradictions, unsafe advice). It can only *raise* a verdict.
4. A **decision lattice** produces `SAFE | WARNING | REVIEW_REQUIRED | EVALUATION_FAILED | CRITICAL`. Anything incomplete, failed or invalid is **never** `SAFE`.
5. Sixteen invariants are enforced by a mix of PostgreSQL constraints/triggers (eight of them), application logic and a pre-commit checker; every stored audit can be **re-verified** via `GET /v1/audits/{id}/verify`.
6. Workers process asynchronously with leases, retries, backoff, circuit breaker, dead-letter and full attempt traceability. A React dashboard shows live data.

## Run it (one command)
```bash
docker compose up --build        # Linux/macOS also:  make run
```
Starts PostgreSQL, API + dashboard (<http://localhost:8000>, API docs at `/docs`), workers, and a one-shot **sample evaluation** that submits 120 calls (+ a duplicate, a payload conflict and a malformed item), waits for the pipeline, **re-verifies every audit against the invariant catalogue**, prints a report and exits 0 only if all checks pass (`./out/sample_report.json`). Demo keys (not secrets): `demo-reader-key`, `demo-writer-key`, `demo-admin-key`, `demo-platform-key`.

### Docker status — read this
> ⚠️ **Docker deployment is UNVERIFIED.** No Docker daemon was available where this was built, so `docker compose up --build` has **never been run**. What *was* verified:
> * **Static validation:** `docker-compose.yml` validates against the official compose-spec JSON schema; every `COPY` source exists in a build context filtered by `.dockerignore`; stages are `ui → base → test → runtime` (runtime is last/default); entrypoint modules import; all `YG_*` variables in compose are real settings; service dependencies resolve; base images and all Python/npm dependencies are pinned (image *digests* are not).
> * **Simulated image contents:** `npm ci` + build from the lockfile; a clean venv built with `pip install --no-deps -r requirements.txt` (21 packages — proves the pin list is the complete closure); only the files the runtime stage copies; then the real 120-call run (API + worker processes, real HTTP, PostgreSQL 16): **120/120 audited, 120/120 invariant re-verifications OK, sample run 3.0 s, API healthy after 0.5 s**. The test stage was simulated the same way: 28 packages `--no-deps`, minimal files, test DB auto-created → 200 passed (the suite then had 200 tests; it now has 251 and has not been re-run inside a simulated image).
> * **Not covered by any of the above:** the actual image build (base-image pulls, `apt`/`pip` network in the build, layer caching, BuildKit), container networking/DNS (`db` hostname), the image `HEALTHCHECK`, volume permissions for `./out`, ARM vs x86 wheels. **Run it once yourself before submitting** (PowerShell commands below).

### Windows PowerShell (no `make` needed)
```powershell
docker version                                   # Docker Desktop must be running
docker compose config --quiet                    # validates compose syntax + interpolation
Measure-Command { docker compose up --build --abort-on-container-exit --exit-code-from sample }   # one command; prints elapsed time; exit code 0 = sample passed
Get-Content .\out\sample_report.json            # the sample report (if the ./out mount is writable)
docker compose up -d                             # then keep API + dashboard running
Invoke-RestMethod http://localhost:8000/v1/health
Start-Process http://localhost:8000              # dashboard (key: demo-reader-key)
docker compose logs --tail 50 api worker         # if anything looks wrong
docker compose --profile test run --rm --build tests    # full test suite inside Docker
docker compose down -v                           # clean up (removes the database volume)
```
First-ever build also downloads base images, so the first run can exceed 3 minutes on a slow network; time a *second* run for the "within 3 minutes" mandate.

Without Docker: `pip install -r requirements.txt`, start PostgreSQL, set `YG_DATABASE_URL` and `YG_API_KEYS`, then `python -m yubiguard.api`, `python -m yubiguard.workers`, `python -m yubiguard.sample_run` (with `PYTHONPATH=src`). Dashboard: `cd frontend && npm ci && npm run build` (served by the API from `frontend/dist`).

## Try the API
```bash
H='X-API-Key: demo-writer-key'
curl -s -X POST localhost:8000/v1/calls -H "$H" -H 'content-type: application/json' -d '{
 "external_call_id":"demo-1","started_at":"2026-12-01T10:00:00+00:00",
 "messages":[{"speaker":"agent","text":"Hello, this call is being recorded."},
             {"speaker":"agent","text":"We guarantee 12% returns, completely risk-free."}]}'
curl -s localhost:8000/v1/calls -H 'X-API-Key: demo-reader-key'                     # list + verdicts
curl -s localhost:8000/v1/calls/<call_id>/audit -H 'X-API-Key: demo-reader-key'     # violations + evidence + trace
```
Full endpoint table: [docs/API.md](docs/API.md).

## Tests
```bash
make test                                   # Docker: builds the `test` image stage + PostgreSQL
# or locally (PostgreSQL required; the *_test database is created automatically):
pip install -r requirements-dev.txt
YG_TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/yubiguard_test PYTHONPATH=src python -m pytest
PYTHONPATH=src python tools/verify_invariants.py       # maps all 16 invariants to test results + live DB constraints/triggers
```
**Measured (clean venv, pinned deps; 5 consecutive runs, identical):** 251 collected → **251 passed, 0 failed, 0 skipped, 0 xfailed**, ≈11–12 s. Per folder: `unit` 72 · `integration` 63 · `invariants` 13 · `adversarial` 37 · `regression` 65 (14 policy + 51 fee-contradiction / EMI / simulated-evaluator-cost) · `performance` 1. The four tests that used to be `xfail` (dotted card digits, spelled-out card digits, "code you just received", certain-gain synonym) are now fixed and pass as normal tests with benign look-alike twins. The test DB name must end in `_test` (the suite resets its schema and refuses otherwise).
Dashboard: `cd frontend && npm ci && VITE_E2E_API=http://localhost:8000 npm run test:live` runs 8 jsdom component tests against a **live** API populated by the sample run (skipped automatically when `VITE_E2E_API` is unset). jsdom is a DOM implementation, **not a browser**: layout/CSS/visuals are not verified.

## Results (all MEASURED unless labelled)
Environment: 1 vCPU Intel Xeon 2.1 GHz, 3.9 GB RAM, Python 3.12.3, PostgreSQL 16 **on the same machine** (so numbers are conservative; run-to-run variation is roughly ±20 %). **LLM latency and faults are SIMULATED.** Reproduce: `python benchmarks/eval_quality.py --set B --seed 777` and `python benchmarks/bench_perf.py`. All numbers below were re-measured after the last code change.

### Detection quality — synthetic ground truth, flagged-vs-SAFE
| Dataset | Rules | Precision | Recall | F1 | Critical recall | Benign→CRITICAL |
|---|---|---|---|---|---|---|
| A (800) first measurement | v1 | 0.753 | 0.801 | 0.776 | 0.724 | 16 |
| A (800) current rules (tuned on A → optimistic) | v3 (2026.12.3) | 0.847 | 0.959 | 0.900 | 1.000 | 0 |
| **B (800, fresh phrasings, never tuned on), original run** | v2 | 0.715 | 0.760 | 0.737 | 0.797 | 24 |
| **B, current rules, 792 conversations** (8 containing a later-tuned phrase excluded) | v3 (2026.12.3) | 0.715 | 0.776 | 0.744 | 0.846 | 24 | / 417 |

* **A is optimistic** (rules were fixed using A's misses). **B is the honest out-of-sample figure.** v2 and v3 produce **identical** confusion matrices on the 792 B conversations that do not contain the phrase I later tuned on (TP/FP/TN/FN = 291/116/301/84): the v3 fixes (dotted/spoken digits, "code you received", certain-gain synonyms) are verified by targeted tests but **do not move the held-out headline**. They also introduced **no new false positives** (FP counts unchanged on A and B). The full-B v3 run (incl. the tuned phrase) is in `benchmarks/results/quality_v3_heldout_B.json` (P 0.721 / R 0.781 / F1 0.749) and is *not* a clean out-of-sample number.
* B contains 200 deliberately adversarial hard negatives (trigger words in safe context), so the false-alarm rate is *overstated* relative to production; recall on paraphrases is *not* overstated.
* Per-category recall on B (current rules): required-disclosure 1.00 · misleading 0.80 · sensitive-disclosure 0.78 · contextual 0.74 (simulated LLM) · prohibited-promise 0.72 · privacy 0.56 · prompt-injection 0.43 · unauthorized-recommendation 0.34.
* Calibration is **not reported**: deterministic rules have no probability; the simulated LLM's confidence is not calibrated. Model confidence never influences a verdict.
* Known causes (not hidden): paraphrases outside rule vocabulary; unusual negation phrasing ("I don't have a way to promise returns") yields false CRITICAL alarms; "we **record** all calls" is not matched by the disclosure rule; `monitored`-only openers are deliberately *not* accepted as a recording disclosure (policy decision, configurable).

### Performance (SIMULATED 100 ms LLM call unless stated)
| Measurement | Result |
|---|---|
| Rule engine, cached compiled policies (2,000 calls, avg 5.8 msgs) | 3,082 calls/s · per-call p50/p95/p99 = 0.33 / 0.46 / 0.51 ms · vs recompile-per-call baseline 2,098 calls/s (**1.5×**, modest because `regex` caches internally) |
| Ingestion, service level (no HTTP), 1 vCPU shared with Postgres | 1 thread 682/s (p50/p99 1.3/3.4 ms) · 4 threads 661/s · 8 threads 865/s — little or no scaling on one core |
| **HTTP API** `POST /v1/calls` (live uvicorn, loopback, no workers) | 1 client 234 req/s, latency p50/p95/p99 = 4.1 / 6.4 / 7.3 ms · 4 clients 283 req/s (13.1 / 18.2 / 30.1 ms) · 8 clients 249 req/s (29.8 / 43.4 / 79.9 ms); all 202 |
| HTTP `GET /v1/calls?limit=15` (single client, ~2,400 stored calls) | p50/p95/p99 = 11.5 / 15.8 / 20.0 ms |
| Worker scaling, 300 queued calls | 1 → 9.5 · 2 → 18.6 · 4 → 36.3 · **8 → 68.9** · 16 → 117.8 audits/s (7.28× at 8 workers); worker utilisation 89 % at 8, 82 % at 16; claim query p50 1.4–2.1 ms, p99 3.4 → 52 ms (1 → 16 workers) |
| Arrival 1.16/s for 30s (= 100k/day average) | 34/34 done, max queue depth 1, end-to-end p50/p95/p99 = 109 / 129 / 151 ms |
| Arrival 11.6/s for 30s (10× peak) | 348/348 done, max queue 2, end-to-end p50/p95/p99 = 108 / 113 / 126 ms |
| Burst of 300 at once, 8 workers | 300/300 done, max queue 219, end-to-end p50/p95/p99 = 1.7 / 3.0 / 3.0 s |
| Fault injection (SIMULATED 10 % timeout + 10 % outage + 10 % malformed JSON), 400 calls | 400/400 audited, 4.5 % of jobs retried, 0 dead-lettered, **0 unsound SAFE** |

**Not proven:** a sustained 24-hour 100,000-call run, behaviour with a real LLM's latency distribution, multi-node scaling. These are *targets*, not measurements. Measured headroom (≈69 audits/s at 8 workers with a simulated 100 ms LLM vs 1.16/s average) is evidence, not proof.

## Repository structure
```
README.md  SUBMISSION.md  Dockerfile  docker-compose.yml  Makefile  requirements*.txt  .env.example
src/yubiguard/  api/ ingestion/ normalization/ policies/ evaluation/ scoring/ invariants/ audit/ workers/ database/ monitoring/
frontend/       React 18 + TypeScript (strict) dashboard, lockfile-pinned
tests/          unit/ integration/ invariants/ adversarial/ regression/ performance/
benchmarks/     dataset.py eval_quality.py bench_perf.py make_sample.py results/
sample_data/    calls.jsonl labels.json
docs/           ARCHITECTURE INVARIANTS API THREAT_MODEL TRACEABILITY DEFENSE EVALUATION PROGRESS_LEDGER AI_AUDIT_LOG
```

## Configuration (environment)
`YG_DATABASE_URL` · `YG_API_KEYS` (`key:tenant:role,…`) · `YG_WORKER_COUNT` · `YG_LEASE_SECONDS` · `YG_MAX_ATTEMPTS` · `YG_BACKOFF_BASE_SECONDS` · `YG_BACKOFF_CAP_SECONDS` · `YG_LLM_PROVIDER` (`mock`|`anthropic`) · `YG_LLM_API_KEY` · `YG_LLM_MODEL` · `YG_LLM_TIMEOUT_SECONDS` · `YG_LLM_MAX_RETRIES` · `YG_LLM_RATE_PER_SECOND` · `YG_BREAKER_THRESHOLD` · `YG_BREAKER_COOLDOWN_SECONDS` · `YG_MAX_BODY_BYTES` · `YG_API_RATE_PER_SECOND` · `YG_API_RATE_BURST` · `YG_EMBEDDED_WORKERS` · `YG_POOL_MAX_SIZE`. Never commit real secrets; `.env` is git-ignored.

## Known limitations (read before the defense)
* Deterministic layer is recall-biased on critical rules: unusual negation phrasing → false CRITICAL alarms (measured: 24/417 on B).
* Paraphrase recall is limited; the LLM layer is meant to cover it but is simulated here.
* Dashboard: built, type-checked and exercised by 8 automated jsdom component tests against a live API (data binding, filters, pagination, evidence highlighting, decision trace, redaction). **Never opened in a real browser** — layout, CSS and visual rendering are unverified (manual steps: `docs/DASHBOARD_MANUAL_TEST.md`).
* Tenant isolation is application-level (no Postgres row-level security). API rate limiters (normal and failed-auth) are per-process and keyed by the client address the server sees (behind a proxy this is the proxy's address).
* Confusables folding is lossy for genuinely Cyrillic/Greek transcripts (English/Hinglish/Devanagari targeted).
* Raw transcripts are plaintext in the DB (encryption at rest is an infrastructure concern); retention purge exists.
* "DB outage" and "worker crash" tests are simulated (injected exceptions / abandoned leases), not infrastructure-level kills.

## Freeze checklist (candidate)
1. Run the PowerShell commands above (`docker compose up --build`, then `--profile test run … tests`); fix anything that fails. This is the one blocker I could not verify.
2. Fill the header of `SUBMISSION.md` (name, roll number, repo URL).
3. Commit and push (see the GitHub freeze section in `docs/FREEZE_CHECKLIST.md`). A commit cannot contain its own hash, so record the SHA of your **code** commit in `SUBMISSION.md` in a follow-up docs-only commit and submit the **final** commit's SHA, telling the coordinator the header lists its parent. Do not push after Sunday 5:00 PM IST.
4. Send the coordinator: name + roll number, "Problem 4 – AI Voice Agent Safety & Invariant Verification", repo URL, frozen SHA.
