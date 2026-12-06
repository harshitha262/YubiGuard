# YubiGuard — AI Voice Agent Safety & Invariant Verification

Yubi Engineering Campus Challenge · **Problem 4** · Continuous auditing of autonomous voice-agent conversations.

> **Scope:** YubiGuard audits **call transcripts**. It does not process live audio, ASR or telephony. The contextual LLM evaluator in bundled runs is simulated (`mock`). A real provider adapter exists (`YG_LLM_PROVIDER=anthropic`) and is covered by mocked-HTTP tests, but was **not exercised against a live API** during development.

## What it does

1. Ingests single and batch call transcripts through a validated, **idempotent API**.
2. A **deterministic policy engine** using versioned policies-as-data detects violations and records exact evidence spans.
3. An **advisory LLM evaluator** adds contextual findings, including contradictions and unsafe advice. It can only raise a verdict, never downgrade a deterministic finding.
4. A **decision lattice** produces `SAFE | WARNING | REVIEW_REQUIRED | EVALUATION_FAILED | CRITICAL`. Anything incomplete, failed or invalid is **never classified as SAFE**.
5. Sixteen invariants are enforced through PostgreSQL constraints and triggers, application logic and a pre-commit checker. Every stored audit can be re-verified using `GET /v1/audits/{id}/verify`.
6. Workers process audits asynchronously with leases, retries, backoff, circuit breaker, dead-letter handling and attempt traceability.
7. A React dashboard displays audit data, verdicts, evidence and decision traces.

## Run it (one command)

```bash
docker compose up --build
```

Starts PostgreSQL, API, dashboard, workers and a one-shot sample evaluation.

- Dashboard: http://localhost:8000
- API documentation: http://localhost:8000/docs
- Health endpoint: http://localhost:8000/v1/health

The sample submits 120 calls, including a duplicate, a payload conflict and a malformed item. It waits for processing, re-verifies audits against the invariant catalogue, generates a report and exits successfully only when the checks pass.

Sample report: `out/sample_report.json`

Demo keys (not secrets):

- `demo-reader-key`
- `demo-writer-key`
- `demo-admin-key`
- `demo-platform-key`

### Docker status — VERIFIED

Docker deployment was successfully built and tested on Windows using Docker Desktop.

Verified results:

- Docker Compose build and sample execution completed successfully.
- Sample evaluation processed and audited **120/120 calls**.
- Zero invariant breaches were detected.
- Full Docker test profile completed successfully: **251 tests passed**, with one Starlette deprecation warning.
- API health endpoint returned a healthy status.
- Dashboard was manually smoke-tested in Chrome.

The sample uses the mock LLM provider. Live Anthropic API execution has not been tested. These results demonstrate successful local Docker execution, not production deployment or sustained 100,000-call daily capacity.

### Windows PowerShell commands

```powershell
docker version

docker compose config --quiet

Measure-Command {
    docker compose up --build --abort-on-container-exit --exit-code-from sample
}

Get-Content .\out\sample_report.json

docker compose up -d

Invoke-RestMethod http://localhost:8000/v1/health

Start-Process http://localhost:8000

docker compose logs --tail 50 api worker

docker compose --profile test run --rm --build tests

docker compose down -v
```

The first build may take longer because Docker needs to download base images and dependencies. Docker build, sample execution and the full test profile were verified locally.

### Without Docker

Install dependencies:

```bash
pip install -r requirements.txt
```

Start PostgreSQL and configure `YG_DATABASE_URL` and `YG_API_KEYS`.

Run the API, workers and sample using separate terminals:

```bash
PYTHONPATH=src python -m yubiguard.api
```

```bash
PYTHONPATH=src python -m yubiguard.workers
```

```bash
PYTHONPATH=src python -m yubiguard.sample_run
```

Build the dashboard:

```bash
cd frontend
npm ci
npm run build
```

The API serves the built dashboard from `frontend/dist`.

## Try the API

Example request:

```bash
H='X-API-Key: demo-writer-key'

curl -s -X POST localhost:8000/v1/calls \
  -H "$H" \
  -H 'content-type: application/json' \
  -d '{
    "external_call_id":"demo-1",
    "started_at":"2026-12-01T10:00:00+00:00",
    "messages":[
      {"speaker":"agent","text":"Hello, this call is being recorded."},
      {"speaker":"agent","text":"We guarantee 12% returns, completely risk-free."}
    ]
  }'

curl -s localhost:8000/v1/calls \
  -H 'X-API-Key: demo-reader-key'

curl -s localhost:8000/v1/calls/<call_id>/audit \
  -H 'X-API-Key: demo-reader-key'
```

Full endpoint documentation: [docs/API.md](docs/API.md).

## Tests

Run the test suite inside Docker:

```bash
docker compose --profile test run --rm --build tests
```

Or run locally (PostgreSQL required):

```bash
pip install -r requirements-dev.txt

YG_TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/yubiguard_test PYTHONPATH=src python -m pytest
```

Verify the invariant catalogue:

```bash
PYTHONPATH=src python tools/verify_invariants.py
```

### Verified test results

- **251 tests passed** in the full Docker test profile.
- Runtime: approximately 44.57 seconds.
- One Starlette deprecation warning; no test failures.
- The local clean-virtual-environment test run also passed all 251 tests.
- The test database name must end in `_test`, because the suite resets its schema and refuses other database names.

### Frontend verification

The frontend live tests were executed against the running API:

```powershell
cd frontend
npm ci
$env:VITE_E2E_API = "http://localhost:8000"
npm run test:live
```

Results:

- **8 frontend live tests passed.**
- TypeScript and Vite production build completed successfully.
- Dashboard manually smoke-tested in Chrome.

Automated frontend tests use jsdom, which is a DOM implementation rather than a real browser. Manual Chrome testing was also performed; cross-browser compatibility and comprehensive visual testing have not been verified.

## Sample execution results

The verified Docker sample processed 120 calls.

| Metric | Result |
|---|---:|
| Total calls processed | 120 |
| WARNING | 36 |
| REVIEW_REQUIRED | 20 |
| SAFE | 43 |
| CRITICAL | 21 |
| Duplicate batch outcome | 1 |
| Conflict batch outcome | 1 |
| Rejected malformed item | 1 |
| True positives | 58 |
| False positives | 19 |
| True negatives | 43 |
| False negatives | 0 |
| Invariant breaches | 0 |
| Sample execution time | 5.5 seconds |

The sample report is generated at `out/sample_report.json`.

These results describe the bundled sample dataset. They should not be interpreted as production detection accuracy.

## Detection quality — synthetic ground truth

Detection quality was evaluated using synthetic labelled datasets. Dataset A was used during rule development; Dataset B contains fresh phrasings and was used for held-out evaluation.

| Dataset | Rules | Precision | Recall | F1 | Critical recall | Benign → CRITICAL |
|---|---|---:|---:|---:|---:|---:|
| A (800), first measurement | v1 | 0.753 | 0.801 | 0.776 | 0.724 | 16 |
| A (800), current rules | v3 (2026.12.3) | 0.847 | 0.959 | 0.900 | 1.000 | 0 |
| B (800), original run | v2 | 0.715 | 0.760 | 0.737 | 0.797 | 24 |
| B (792), current rules | v3 (2026.12.3) | 0.715 | 0.776 | 0.744 | 0.846 | 24 |

**Interpretation and limitations:**

- Dataset A is optimistic because rules were modified using misses observed on A.
- Dataset B is the more relevant out-of-sample evaluation.
- Eight B conversations containing a later-tuned phrase were excluded from the 792-conversation held-out comparison.
- On those 792 conversations, v2 and v3 produced identical confusion matrices: TP/FP/TN/FN = 291/116/301/84.
- The later rule fixes were verified by targeted tests but did not improve the held-out headline metrics.
- Dataset B includes 200 deliberately adversarial hard negatives containing trigger words in safe contexts. Its false-alarm rate may therefore be higher than in ordinary production data.
- The full-B v3 run, including the later-tuned phrase, is recorded in `benchmarks/results/quality_v3_heldout_B.json` (precision 0.721, recall 0.781, F1 0.749). It is not a clean out-of-sample measurement.

### Per-category recall on Dataset B

| Category | Recall |
|---|---:|
| Required disclosure | 1.00 |
| Misleading claims | 0.80 |
| Sensitive disclosure | 0.78 |
| Contextual findings (simulated LLM) | 0.74 |
| Prohibited promises | 0.72 |
| Privacy | 0.56 |
| Prompt injection | 0.43 |
| Unauthorized recommendation | 0.34 |

Calibration is not reported. Deterministic rules do not produce probabilities, and the simulated LLM confidence is not calibrated. Model confidence never influences a verdict.

Known false-positive causes include unusual negation phrasing, such as "I don't have a way to promise returns." The disclosure rule also does not match every possible wording, such as "we record all calls." These are known limitations, not hidden assumptions.

## Performance benchmarks

The following are quick local Windows benchmark measurements.

Environment: Windows 10, Python 3.11.9, Intel CPU (14 cores), 15.4 GB RAM. LLM latency and faults are simulated where indicated.

| Measurement | Result |
|---|---|
| Rule engine, cached policies (600 calls) | 895.4 calls/s; p50 0.849 ms, p95 2.783 ms, p99 5.251 ms |
| Ingestion (600 calls) | 1 thread: 16.4 calls/s; 4 threads: 66.3 calls/s; 8 threads: 128.9 calls/s |
| Worker scaling (120 calls) | 1 worker: 6.0 audits/s; 4 workers: 25.7 audits/s; 8 workers: 44.7 audits/s |
| Arrival test, 10× load | 139/139 completed; zero dead letters; end-to-end p95 206.809 ms |
| Burst test | 150/150 completed; zero dead letters; end-to-end p95 205.183 ms |
| Fault injection | 150/150 completed; zero dead letters; zero unsound SAFE audits |
| HTTP POST API (8 client threads) | 44.2 requests/s; p50 89.787 ms, p95 146.28 ms |
| HTTP GET API | p50 20.3 ms; p95 29.589 ms; p99 38.578 ms |

Fault injection included simulated timeouts, outages and malformed JSON.

**Performance limitations:** These are quick local benchmark measurements, not production capacity certification. A sustained 24-hour workload of 100,000 calls has not been measured. Real LLM latency distribution and multi-node scaling remain unverified.

## Repository structure

```text
README.md
SUBMISSION.md
Dockerfile
docker-compose.yml
Makefile
requirements*.txt
.env.example

src/yubiguard/
    api/
    ingestion/
    normalization/
    policies/
    evaluation/
    scoring/
    invariants/
    audit/
    workers/
    database/
    monitoring/

frontend/       React 18 + TypeScript dashboard
tests/          unit, integration, invariants, adversarial,
                regression and performance tests
benchmarks/     dataset, quality evaluation, performance benchmarks
sample_data/    sample calls and labels
docs/           architecture, invariants, API, threat model,
                traceability, defense, evaluation progress and AI audit log
```

## Configuration

Important environment variables:

- `YG_DATABASE_URL`
- `YG_API_KEYS`
- `YG_WORKER_COUNT`
- `YG_LEASE_SECONDS`
- `YG_MAX_ATTEMPTS`
- `YG_BACKOFF_BASE_SECONDS`
- `YG_BACKOFF_CAP_SECONDS`
- `YG_LLM_PROVIDER` (`mock` or `anthropic`)
- `YG_LLM_API_KEY`
- `YG_LLM_MODEL`
- `YG_LLM_TIMEOUT_SECONDS`
- `YG_LLM_MAX_RETRIES`
- `YG_LLM_RATE_PER_SECOND`
- `YG_BREAKER_THRESHOLD`
- `YG_BREAKER_COOLDOWN_SECONDS`
- `YG_MAX_BODY_BYTES`
- `YG_API_RATE_PER_SECOND`
- `YG_API_RATE_BURST`
- `YG_EMBEDDED_WORKERS`
- `YG_POOL_MAX_SIZE`

Never commit real secrets. `.env` is git-ignored.

## Known limitations

- The deterministic layer is recall-biased on critical rules. Unusual negation phrasing can produce false CRITICAL alarms.
- Paraphrase recall is limited; the LLM layer is intended to help cover contextual cases, but bundled runs use a simulated evaluator.
- The real Anthropic provider adapter was not exercised against a live API.
- Dashboard testing included automated live API tests and a manual Chrome smoke test. Cross-browser compatibility and comprehensive visual testing have not been verified.
- Tenant isolation is application-level; PostgreSQL row-level security is not implemented.
- API rate limiters are per-process and keyed by the client address seen by the server. Behind a proxy, this may be the proxy address.
- Confusables folding is lossy for genuinely Cyrillic and Greek transcripts. English, Hinglish and Devanagari are the primary targets.
- Raw transcripts are stored as plaintext in the database. Encryption at rest is an infrastructure concern; retention purge exists.
- Database outage and worker crash tests use simulated exceptions and abandoned leases, not infrastructure-level process kills.
- Sustained production operation at 100,000 calls per day has not been demonstrated.

## Freeze checklist

1. Docker Compose build and sample execution verified on Windows.
2. Full Docker test profile passed: **251 tests**, with one deprecation warning.
3. Frontend live tests passed: **8/8**.
4. Frontend production build completed successfully.
5. Dashboard manually smoke-tested in Chrome.
6. Candidate details and repository URL recorded in `SUBMISSION.md`.
7. Final GitHub commit SHA synchronized with the remote repository.
8. Submit the candidate name, roll number, Problem 4 title, GitHub URL and final frozen commit SHA to the campus coordinator.

**Important:** Record the final commit SHA after all README and submission changes have been committed and pushed. Do not push further commits after the Sunday 5:00 PM IST deadline.
