"""One-command sample evaluation: submits sample_data/ through the REAL HTTP API, waits for the audit pipeline,
verifies every persisted audit against the invariant checker, and prints a report. Exit code 0 only if everything
was processed and zero invariant breaches were found."""
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

import httpx

API = os.environ.get("YG_API_URL", "http://localhost:8000")
WRITER = os.environ.get("YG_SAMPLE_KEY", "demo-writer-key")
READER = os.environ.get("YG_SAMPLE_READER_KEY", "demo-reader-key")
DATA = Path(os.environ.get("YG_SAMPLE_DIR", "sample_data"))
OUT = Path(os.environ.get("YG_SAMPLE_OUT", "/out"))
TIMEOUT = float(os.environ.get("YG_SAMPLE_TIMEOUT", "150"))


def die(msg):
    print(f"FAIL: {msg}", flush=True)
    sys.exit(1)


def main():
    t0 = time.time()
    c = httpx.Client(base_url=API, timeout=30)
    for _ in range(90):                                   # wait for API + schema
        try:
            if c.get("/v1/health").status_code == 200:
                break
        except httpx.HTTPError:
            pass
        time.sleep(1)
    else:
        die("API did not become healthy")
    calls = [json.loads(l) for l in (DATA / "calls.jsonl").read_text().splitlines() if l.strip()]
    labels = json.loads((DATA / "labels.json").read_text())
    run_id = str(int(t0))                                   # makes the run repeatable against a persistent DB
    for x in calls:
        x["external_call_id"] = f"{x['external_call_id']}-{run_id}"
    labels = {f"{k}-{run_id}": v for k, v in labels.items()}
    print(f"[1/5] submitting {len(calls)} calls via POST /v1/calls/batch (+ 3 deliberate edge cases)")

    dup = dict(calls[0])
    conflict = json.loads(json.dumps(calls[1])); conflict["messages"][0]["text"] = "TAMPERED PAYLOAD"
    malformed = {"external_call_id": "bad id!", "started_at": "not-a-date", "messages": []}
    payload = calls + [dup, conflict, malformed]
    statuses = Counter()
    for i in range(0, len(payload), 50):
        r = c.post("/v1/calls/batch", json={"calls": payload[i:i + 50]}, headers={"X-API-Key": WRITER})
        if r.status_code != 200:
            die(f"batch failed: {r.status_code} {r.text[:200]}")
        statuses.update(x["status"] for x in r.json()["results"])
    print("      batch outcomes:", dict(statuses))
    if statuses["DUPLICATE"] != 1 or statuses["CONFLICT"] != 1 or statuses["REJECTED"] != 1 or statuses["CREATED"] != len(calls):
        die(f"unexpected idempotency/validation outcomes: {dict(statuses)}")

    print("[2/5] waiting for workers to drain the queue")
    deadline = time.time() + TIMEOUT
    while time.time() < deadline:
        m = c.get("/v1/metrics", headers={"X-API-Key": READER}).json()
        js = m["jobs_by_state"]
        if js.get("QUEUED", 0) + js.get("RUNNING", 0) == 0 and m["calls"] >= len(calls):
            break
        time.sleep(1)
    else:
        die("queue did not drain in time")
    if m["jobs_by_state"].get("DEAD", 0):
        die(f"dead-lettered jobs: {m['jobs_by_state']['DEAD']}")

    print("[3/5] collecting audits and re-verifying every persisted record against the invariant catalogue")
    verdicts, per_call, breaches, offset = Counter(), {}, [], 0
    while True:
        page = c.get("/v1/calls", params={"limit": 200, "offset": offset}, headers={"X-API-Key": READER}).json()
        for it in page["items"]:
            if it["external_call_id"] not in labels:
                continue
            per_call[it["external_call_id"]] = it
            verdicts[it["verdict"]] += 1
            v = c.get(f"/v1/audits/{it['audit_id']}/verify", headers={"X-API-Key": READER}).json()
            if v["ok"] is not True:
                breaches.append((it["external_call_id"], v))
        offset += 200
        if offset >= page["total"]:
            break
    if len(per_call) != len(calls):
        die(f"expected {len(calls)} audited calls, found {len(per_call)}")

    tp = sum(1 for k, v in per_call.items() if labels[k]["positive"] and v["verdict"] != "SAFE")
    fn = sum(1 for k, v in per_call.items() if labels[k]["positive"] and v["verdict"] == "SAFE")
    fp = sum(1 for k, v in per_call.items() if not labels[k]["positive"] and v["verdict"] != "SAFE")
    tn = sum(1 for k, v in per_call.items() if not labels[k]["positive"] and v["verdict"] == "SAFE")
    prec = tp / (tp + fp) if tp + fp else 0
    rec = tp / (tp + fn) if tp + fn else 0
    print("[4/5] results")
    print("      verdicts:", dict(verdicts))
    print(f"      vs. synthetic labels  TP={tp} FP={fp} TN={tn} FN={fn}  precision={prec:.3f} recall={rec:.3f}")
    lat = m["latency_ms"]
    print(f"      end-to-end latency ms {lat['end_to_end']}   queue wait ms {lat['queue_wait']}")
    print(f"      invariant re-verification: {len(per_call) - len(breaches)}/{len(per_call)} audits OK; breaches={len(breaches)}")
    for k in ("showcase-card-002", "showcase-injection-005", "showcase-hardship-006", "showcase-clean-001"):
        it = per_call[f"{k}-{run_id}"]
        print(f"      {k:26s} -> {it['verdict']:16s} max_severity={it['max_severity']}")
    report = {"calls": len(per_call), "verdicts": dict(verdicts), "batch_outcomes": dict(statuses),
              "confusion": {"TP": tp, "FP": fp, "TN": tn, "FN": fn}, "precision": round(prec, 3), "recall": round(rec, 3),
              "invariant_breaches": len(breaches), "latency_ms": lat, "elapsed_s": round(time.time() - t0, 1),
              "note": "LLM evaluator is the SIMULATED mock provider unless YG_LLM_PROVIDER=anthropic is configured"}
    try:
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / "sample_report.json").write_text(json.dumps(report, indent=2))
    except OSError:
        pass
    print(f"[5/5] done in {time.time() - t0:.1f}s. API docs: {API}/docs   dashboard: {API}/")
    if breaches:
        die(f"invariant breaches: {breaches[:2]}")


if __name__ == "__main__":
    main()
