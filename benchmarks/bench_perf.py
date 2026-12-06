"""Reproducible performance benchmarks. LLM latency/faults are SIMULATED (mock provider); everything else is measured.
Usage: python benchmarks/bench_perf.py [--only engine,ingest,scaling,arrival,faults] [--quick]"""
import argparse
import json
try:
    import resource
except ImportError:
    resource = None
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import BENCH_DB, ROOT, call_in, environment, fresh_pool  # noqa: E402
from dataset import generate  # noqa: E402

from yubiguard.config import Settings  # noqa: E402
from yubiguard.database.db import seed_default_policy  # noqa: E402
from yubiguard.evaluation.evaluator import CircuitBreaker, LLMEvaluator, RateLimiter  # noqa: E402
from yubiguard.evaluation.provider import MockConfig, MockProvider  # noqa: E402
from yubiguard.ingestion.service import submit_call  # noqa: E402
from yubiguard.monitoring.metrics import percentiles  # noqa: E402
from yubiguard.normalization.normalizer import normalize  # noqa: E402
from yubiguard.policies.defaults import DEFAULT_POLICIES  # noqa: E402
from yubiguard.policies.engine import PolicyEngine  # noqa: E402
from yubiguard.policies.models import PolicySet  # noqa: E402
from yubiguard.workers import queue as wq  # noqa: E402
from yubiguard.workers.worker import WorkerPool, wait_until_idle  # noqa: E402

RES = ROOT / "benchmarks/results/performance.json"


def rss_mb():
    if resource is None:
        return None
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)


def evaluator(latency_ms=0.0, **faults):
    cfg = MockConfig(latency_ms=latency_ms, **faults)
    return LLMEvaluator(MockProvider(cfg), timeout=5.0, max_retries=1, breaker=CircuitBreaker(10**6, 1),
                        limiter=RateLimiter(1e6), retry_sleep=0.002)


def settings(**kw):
    base = dict(poll_interval_seconds=0.005, backoff_base_seconds=0.05, backoff_cap_seconds=0.5, lease_seconds=60)
    base.update(kw)
    return Settings(**base)


def ms(x):
    return round(x * 1000, 3)


# ------------------------------------------------------------------------------------------------ 1. engine
def bench_engine(quick):
    n = 600 if quick else 2000
    calls = [normalize(call_in(f"e{i}", g["turns"])) for i, g in enumerate(generate(n, seed=5))]
    ps = PolicySet(version="bench", policies=DEFAULT_POLICIES)
    opt = PolicyEngine(ps)
    lat = []
    t0 = time.perf_counter()
    for c in calls:
        s = time.perf_counter(); opt.detect(c); lat.append((time.perf_counter() - s) * 1000)
    opt_wall = time.perf_counter() - t0
    nb = 120 if quick else 300
    blat = []
    t0 = time.perf_counter()
    for c in calls[:nb]:
        s = time.perf_counter(); PolicyEngine(ps).detect(c); blat.append((time.perf_counter() - s) * 1000)   # baseline: compile per call
    base_wall = time.perf_counter() - t0
    msgs = sum(len(c.messages) for c in calls) / len(calls)
    return {"calls": n, "avg_messages_per_call": round(msgs, 1),
            "optimized_cached_compiled_engine": {"calls_per_s": round(n / opt_wall, 1), "latency_ms": percentiles(lat)},
            "baseline_recompile_per_call": {"calls": nb, "calls_per_s": round(nb / base_wall, 1), "latency_ms": percentiles(blat)},
            "speedup_x": round((n / opt_wall) / (nb / base_wall), 1), "peak_rss_mb": rss_mb()}


# ------------------------------------------------------------------------------------------------ 2. ingestion
def bench_ingest(quick):
    n = 600 if quick else 1500
    out = {}
    for threads in (1, 4, 8):
        pool = fresh_pool()
        items = [call_in(f"i{threads}-{i}", g["turns"]) for i, g in enumerate(generate(n, seed=6))]
        lat, lock = [], threading.Lock()

        def run(chunk):
            loc = []
            for it in chunk:
                s = time.perf_counter(); submit_call(pool, "bench", it, "b"); loc.append((time.perf_counter() - s) * 1000)
            with lock:
                lat.extend(loc)
        t0 = time.perf_counter()
        ts = [threading.Thread(target=run, args=(items[i::threads],)) for i in range(threads)]
        [t.start() for t in ts]; [t.join() for t in ts]
        wall = time.perf_counter() - t0
        out[f"threads_{threads}"] = {"calls": n, "calls_per_s": round(n / wall, 1), "submit_latency_ms": percentiles(lat)}
        pool.close()
    return out


# ------------------------------------------------------------------------------------------------ 3. scaling
def drain_and_collect(pool, wp, n_total, timeout=280):
    t0 = time.perf_counter()
    wp.start()
    ok = wait_until_idle(pool, timeout, poll=0.02)
    wall = time.perf_counter() - t0
    wp.stop()
    return ok, wall


def collect_latencies(pool):
    with pool.connection() as c:
        qw = [float(r["queue_wait_ms"]) for r in c.execute("SELECT queue_wait_ms FROM processing_attempts WHERE attempt_no=1").fetchall()]
        dur = [float(r["duration_ms"]) for r in c.execute("SELECT duration_ms FROM processing_attempts WHERE outcome='AUDITED'").fetchall()]
        e2e = [float(r["e"]) for r in c.execute("SELECT extract(epoch from a.created_at - c.created_at)*1000 AS e FROM audits a JOIN calls c ON c.id=a.call_id").fetchall()]
        busy = float(c.execute("SELECT coalesce(sum(duration_ms),0) s FROM processing_attempts").fetchone()["s"])
        done = c.execute("SELECT count(*) n FROM audits").fetchone()["n"]
        dead = c.execute("SELECT count(*) n FROM audit_jobs WHERE state='DEAD'").fetchone()["n"]
        att = c.execute("SELECT count(*) n FROM processing_attempts").fetchone()["n"]
        retried = c.execute("SELECT count(*) n FROM audit_jobs WHERE attempts>1").fetchone()["n"]
    return qw, dur, e2e, busy, done, dead, att, retried


def bench_scaling(quick):
    n, lat_ms = (120, 100.0) if quick else (300, 100.0)
    out = {"simulated_llm_latency_ms": lat_ms, "calls_per_run": n}
    base = None
    for w in ((1, 4, 8) if quick else (1, 2, 4, 8, 16)):
        pool = fresh_pool(max_size=40)
        for i, g in enumerate(generate(n, seed=7)):
            submit_call(pool, "bench", call_in(f"s{w}-{i}", g["turns"]), "b")
        claim_lat = []
        real = wq.claim_job

        def timed(*a, **k):
            s = time.perf_counter(); r = real(*a, **k); claim_lat.append((time.perf_counter() - s) * 1000); return r
        import yubiguard.workers.worker as wmod
        wmod.q.claim_job = timed
        cpu0 = time.process_time()
        wp = WorkerPool(pool, evaluator(lat_ms), settings(), n=w)
        ok, wall = drain_and_collect(pool, wp, n)
        cpu = time.process_time() - cpu0
        wmod.q.claim_job = real
        qw, dur, e2e, busy, done, dead, att, retried = collect_latencies(pool)
        thr = done / wall
        base = base or thr
        out[f"workers_{w}"] = {"completed": done, "wall_s": round(wall, 2), "audits_per_s": round(thr, 1),
                               "speedup_vs_1_worker_x": round(thr / base, 2),
                               "worker_utilization_pct": round(100 * busy / 1000 / (wall * w), 1),
                               "queue_wait_ms": percentiles(qw), "processing_ms": percentiles(dur), "end_to_end_ms": percentiles(e2e),
                               "claim_query_ms": percentiles(claim_lat), "python_cpu_s": round(cpu, 2), "peak_rss_mb": rss_mb()}
        assert ok and dead == 0
        pool.close()
    return out


# ------------------------------------------------------------------------------------------------ 4. arrival-rate scenarios
def run_arrival(name, rate, duration, burst, workers=8, lat_ms=100.0, seed=8):
    pool = fresh_pool(max_size=40)
    total = burst or int(rate * duration)
    items = [call_in(f"{name}-{i}", g["turns"]) for i, g in enumerate(generate(total, seed=seed))]
    wp = WorkerPool(pool, evaluator(lat_ms), settings(), n=workers)
    wp.start()
    depth, stop = [], threading.Event()

    def sampler():
        while not stop.is_set():
            with pool.connection() as c:
                depth.append(c.execute("SELECT count(*) n FROM audit_jobs WHERE state IN ('QUEUED','RUNNING')").fetchone()["n"])
            time.sleep(0.25)
    st = threading.Thread(target=sampler); st.start()
    t0 = time.perf_counter()
    if burst:
        for it in items:
            submit_call(pool, "bench", it, "b")
    else:
        for i, it in enumerate(items):                       # open-loop arrivals at fixed rate
            target = t0 + i / rate
            time.sleep(max(0, target - time.perf_counter()))
            submit_call(pool, "bench", it, "b")
    submit_done = time.perf_counter() - t0
    ok = wait_until_idle(pool, 120, poll=0.02)
    total_wall = time.perf_counter() - t0
    stop.set(); st.join(); wp.stop()
    qw, dur, e2e, busy, done, dead, att, retried = collect_latencies(pool)
    pool.close()
    return {"arrival": f"{rate}/s for {duration}s" if not burst else f"burst of {burst} at t=0", "calls": total,
            "completed": done, "dead_letter": dead, "failure_rate": round((total - done) / total, 4),
            "submission_phase_s": round(submit_done, 2), "total_wall_s": round(total_wall, 2),
            "max_queue_depth": max(depth) if depth else 0, "workers": workers, "simulated_llm_latency_ms": lat_ms,
            "queue_wait_ms": percentiles(qw), "end_to_end_ms": percentiles(e2e), "peak_rss_mb": rss_mb()}


def bench_arrival(quick):
    d = 12 if quick else 30
    avg = 100_000 / 86_400
    return {"avg_rate_calls_per_s": round(avg, 3),
            "normal_1x": run_arrival("normal", round(avg, 2), d, None),
            "peak_10x": run_arrival("peak", round(avg * 10, 1), d, None),
            "burst_300": run_arrival("burst", 0, 0, 150 if quick else 300)}


# ------------------------------------------------------------------------------------------------ 5. faults
def bench_faults(quick):
    n = 150 if quick else 400
    pool = fresh_pool(max_size=40)
    for i, g in enumerate(generate(n, seed=9)):
        submit_call(pool, "bench", call_in(f"f-{i}", g["turns"]), "b")
    wp = WorkerPool(pool, evaluator(20.0, p_timeout=0.10, p_outage=0.10, p_malformed=0.10, seed=11), settings(max_attempts=5), n=8)
    ok, wall = drain_and_collect(pool, wp, n)
    qw, dur, e2e, busy, done, dead, att, retried = collect_latencies(pool)
    with pool.connection() as c:
        verdicts = {r["verdict"]: r["n"] for r in c.execute("SELECT verdict, count(*) n FROM audits GROUP BY verdict").fetchall()}
        unsound = c.execute("SELECT count(*) n FROM audits WHERE verdict='SAFE' AND (completeness<>'COMPLETE' OR llm_status<>'OK')").fetchone()["n"]
        outcomes = {r["outcome"]: r["n"] for r in c.execute("SELECT outcome, count(*) n FROM processing_attempts GROUP BY outcome").fetchall()}
    pool.close()
    return {"injected_faults": "SIMULATED: 10% timeout, 10% outage, 10% malformed JSON per provider call", "calls": n,
            "completed_audits": done, "dead_letter": dead, "wall_s": round(wall, 2), "attempts_total": att,
            "retry_rate_jobs_with_attempts_gt_1": round(retried / n, 3), "attempt_outcomes": outcomes,
            "verdict_distribution": verdicts, "unsound_SAFE_audits": unsound, "end_to_end_ms": percentiles(e2e)}


# ------------------------------------------------------------------------------------------------ 2b. HTTP API
def bench_api(quick):
    """Real HTTP throughput against a live uvicorn process (no workers running => measures ingestion + reads).
    Client and server share the same single CPU, so numbers are conservative."""
    import os
    import subprocess

    import httpx
    n = 300 if quick else 800
    fresh_pool().close()
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "YG_DATABASE_URL": BENCH_DB, "YG_API_KEYS": "bk:bench:writer",
           "YG_API_RATE_PER_SECOND": "1000000", "YG_API_RATE_BURST": "1000000", "YG_EMBEDDED_WORKERS": "0"}
    proc = subprocess.Popen([sys.executable, "-m", "yubiguard.api"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    out = {"scope": "HTTP over loopback to a live uvicorn process; no workers; client+server+PostgreSQL share 1 vCPU"}
    try:
        for _ in range(60):
            try:
                if httpx.get("http://localhost:8000/v1/health", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.5)
        else:
            raise RuntimeError("API did not start")
        hdr = {"X-API-Key": "bk"}
        for threads in (1, 4, 8):
            gens = generate(n, seed=20 + threads)
            bodies = [call_in(f"api{threads}-{i}", g["turns"]).model_dump(mode="json") for i, g in enumerate(gens)]
            lat, lock, codes = [], threading.Lock(), []

            def run(chunk):
                with httpx.Client(base_url="http://localhost:8000", headers=hdr, timeout=30) as c:
                    for b in chunk:
                        s = time.perf_counter(); r = c.post("/v1/calls", json=b); d = (time.perf_counter() - s) * 1000
                        with lock:
                            lat.append(d); codes.append(r.status_code)
            t0 = time.perf_counter()
            ts = [threading.Thread(target=run, args=(bodies[i::threads],)) for i in range(threads)]
            [t.start() for t in ts]; [t.join() for t in ts]
            wall = time.perf_counter() - t0
            out[f"POST_/v1/calls_threads_{threads}"] = {"requests": n, "status_202": codes.count(202), "other": len(codes) - codes.count(202),
                                                       "req_per_s": round(n / wall, 1), "latency_ms": percentiles(lat)}
        rl = []
        with httpx.Client(base_url="http://localhost:8000", headers={"X-API-Key": "bk"}, timeout=30) as c:
            for _ in range(200):
                s = time.perf_counter(); r = c.get("/v1/calls", params={"limit": 15}); rl.append((time.perf_counter() - s) * 1000)
                assert r.status_code == 200
        out["GET_/v1/calls_limit15_single_client"] = {"requests": 200, "latency_ms": percentiles(rl)}
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
    return out


BENCHES = {"engine": bench_engine, "ingest": bench_ingest, "api": bench_api, "scaling": bench_scaling, "arrival": bench_arrival, "faults": bench_faults}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default=",".join(BENCHES))
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    res = json.loads(RES.read_text()) if RES.exists() else {}
    res["environment"] = environment()
    res["labels"] = "measured on this machine; LLM latency and injected faults are SIMULATED (mock provider); Postgres and Python share the same CPU"
    for name in a.only.split(","):
        t = time.time()
        print(f"== {name} ...", flush=True)
        res[name] = BENCHES[name](a.quick)
        res[name]["bench_runtime_s"] = round(time.time() - t, 1)
        RES.write_text(json.dumps(res, indent=2))
        print(json.dumps(res[name], indent=1)[:1800], flush=True)
