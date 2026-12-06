import logging
import threading
import time

import pytest

import helpers
from helpers import (audits_of, drain, make_evaluator, make_settings, one, rows, submit)
from yubiguard.evaluation.evaluator import CircuitBreaker, LLMEvaluator, RateLimiter
from yubiguard.evaluation.provider import MockConfig, MockProvider
from yubiguard.ingestion.models import CallIn
from yubiguard.ingestion.service import ConflictError, submit_call
from yubiguard.monitoring.logging import JsonFormatter, PIIFilter
from yubiguard.monitoring.metrics import METRICS
from yubiguard.workers import queue as q
from yubiguard.workers.worker import Worker

pytestmark = pytest.mark.db


# ---------------------------------------------------------------- INV-004 duplicates
def test_inv004_duplicate_submission_has_no_extra_effects(clean):
    p = CallIn.model_validate(helpers.payload([("agent", "Your EMI is due on the 5th.")], ext_id="dup-1"))
    r1 = submit_call(clean, "t1", p, "c1")
    r2 = submit_call(clean, "t1", p, "c2")
    assert (r1.status, r2.status, r1.call_id) == ("CREATED", "DUPLICATE", r2.call_id)
    assert one(clean, "SELECT count(*) n FROM calls")["n"] == 1
    assert one(clean, "SELECT count(*) n FROM audit_jobs")["n"] == 1
    assert one(clean, "SELECT count(*) n FROM messages")["n"] == 2
    assert one(clean, "SELECT count(*) n FROM audit_events WHERE event_type='CALL_RECEIVED'")["n"] == 1


def test_inv004_same_id_different_payload_is_conflict_not_overwrite(clean):
    submit(clean, [("agent", "original")], ext_id="x-1")
    with pytest.raises(ConflictError):
        submit(clean, [("agent", "tampered")], ext_id="x-1")
    assert one(clean, "SELECT text FROM messages WHERE seq=1")["text"] == "original"


def test_same_external_id_allowed_across_tenants(clean):
    a = submit(clean, [("agent", "hi")], tenant="A", ext_id="shared")
    b = submit(clean, [("agent", "hi")], tenant="B", ext_id="shared")
    assert a.call_id != b.call_id


def test_inv004_concurrent_identical_submissions_create_exactly_one_call(clean):
    p = CallIn.model_validate(helpers.payload([("agent", "Your EMI is due on the 5th.")], ext_id="race-1"))
    res, errs = [], []

    def go():
        try:
            res.append(submit_call(clean, "t1", p, "c"))
        except Exception as e:                           # pragma: no cover
            errs.append(e)
    ts = [threading.Thread(target=go) for _ in range(25)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs and len({r.call_id for r in res}) == 1
    assert sorted(r.status for r in res).count("CREATED") == 1
    assert one(clean, "SELECT count(*) n FROM audit_jobs")["n"] == 1


# ---------------------------------------------------------------- INV-008 / INV-009 concurrency
def test_inv008_inv009_concurrent_workers_consistent(clean):
    expected = {}
    for i in range(120):
        if i % 4 == 0:
            r = submit(clean, [("agent", "We guarantee 12% returns on this bond.")])
            expected[r.call_id] = "CRITICAL"
        elif i % 4 == 1:
            r = submit(clean, [("customer", "I lost my job."), ("agent", "Take another personal loan.")])
            expected[r.call_id] = "REVIEW_REQUIRED"
        else:
            r = submit(clean, [("agent", "Your EMI is due on the 5th.")])
            expected[r.call_id] = "SAFE"
    drain(clean, evaluator=make_evaluator(MockConfig(latency_ms=5)), n_workers=6, timeout=60)
    got = {a["call_id"]: a["verdict"] for a in rows(clean, "SELECT call_id, verdict FROM audits")}
    assert got == expected                                                   # one audit per call, correct verdicts
    assert one(clean, "SELECT count(*) n FROM audits")["n"] == 120
    assert one(clean, "SELECT count(*) n FROM audit_jobs WHERE state<>'DONE'")["n"] == 0
    bad = rows(clean, "SELECT j.id FROM audit_jobs j WHERE j.attempts <> (SELECT count(*) FROM processing_attempts p WHERE p.job_id=j.id)")
    assert bad == []                                                         # INV-009
    assert rows(clean, "SELECT 1 FROM processing_attempts WHERE finished_at IS NULL") == []
    assert one(clean, "SELECT count(*) n FROM violations v WHERE NOT EXISTS (SELECT 1 FROM evidence e WHERE e.violation_id=v.id)")["n"] == 0


def test_skip_locked_no_double_claim(clean):
    for _ in range(40):
        submit(clean, [("agent", "Your EMI is due on the 5th.")])
    claimed, lock = [], threading.Lock()

    def grab():
        while True:
            j = q.claim_job(clean, threading.current_thread().name, 60)
            if j is None:
                return
            with lock:
                claimed.append(j["id"])
    ts = [threading.Thread(target=grab, name=f"g{i}") for i in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(claimed) == 40 and len(set(claimed)) == 40


# ---------------------------------------------------------------- crash recovery / INV-012
def test_worker_crash_is_recovered_by_lease_expiry(clean):
    r = submit(clean, [("agent", "We guarantee 12% returns.")])
    crashed = q.claim_job(clean, "crashing-worker", lease_seconds=0.2)       # claims then "dies"
    assert crashed["attempts"] == 1
    assert q.claim_job(clean, "other", 60) is None                           # lease still held
    time.sleep(0.3)
    w = Worker(clean, make_evaluator(), make_settings(), "survivor")
    assert w.run_once() == "AUDITED"
    assert len(audits_of(clean, r.call_id)) == 1
    outcomes = [x["outcome"] for x in rows(clean, "SELECT outcome FROM processing_attempts WHERE job_id=%s ORDER BY attempt_no", r.job_id)]
    assert outcomes == ["ABANDONED", "AUDITED"]                              # crashed attempt stays traceable


def test_inv012_stale_worker_finishing_late_cannot_create_second_final_audit(clean):
    r = submit(clean, [("agent", "We guarantee 12% returns.")])
    stale_job = q.claim_job(clean, "stale", lease_seconds=0.1)
    time.sleep(0.2)
    assert Worker(clean, make_evaluator(), make_settings(), "fresh").run_once() == "AUDITED"
    out = Worker(clean, make_evaluator(), make_settings(), "stale").process(stale_job)   # zombie finishes late
    assert out == "DUPLICATE_FINAL_SUPPRESSED"
    assert len(audits_of(clean, r.call_id)) == 1 and one(clean, "SELECT count(*) n FROM violations")["n"] >= 1
    assert one(clean, "SELECT count(*) n FROM audit_events WHERE event_type='DUPLICATE_FINAL_SUPPRESSED'")["n"] == 1


def test_inv012_redelivery_of_same_job_dict_is_idempotent(clean):
    r = submit(clean, [("agent", "Your EMI is due on the 5th.")])
    job = q.claim_job(clean, "w", 60)
    w = Worker(clean, make_evaluator(), make_settings(), "w")
    assert w.process(dict(job)) == "AUDITED"
    assert w.process(dict(job)) == "DUPLICATE_FINAL_SUPPRESSED"
    assert len(audits_of(clean, r.call_id)) == 1


# ---------------------------------------------------------------- failure injection
def test_transient_db_write_failure_is_retried_then_succeeds(clean, monkeypatch):
    import yubiguard.workers.worker as wmod
    real, calls = wmod.finalize_audit, {"n": 0}

    def flaky(*a, **kw):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise RuntimeError("simulated DB outage")
        return real(*a, **kw)
    monkeypatch.setattr(wmod, "finalize_audit", flaky)
    r = submit(clean, [("agent", "Your EMI is due on the 5th.")])
    drain(clean)
    assert audits_of(clean, r.call_id)[0]["verdict"] == "SAFE"
    assert one(clean, "SELECT attempts FROM audit_jobs WHERE id=%s", r.job_id)["attempts"] == 3
    assert METRICS.counter("job_errors") == 2


def test_poison_job_ends_in_dead_letter_with_event_not_in_limbo(clean, monkeypatch):
    import yubiguard.workers.worker as wmod
    monkeypatch.setattr(wmod, "finalize_audit", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("permanent")))
    r = submit(clean, [("agent", "Your EMI is due on the 5th.")])
    drain(clean)
    job = one(clean, "SELECT * FROM audit_jobs WHERE id=%s", r.job_id)
    assert job["state"] == "DEAD" and job["attempts"] == 3 and "permanent" in job["last_error"]
    assert audits_of(clean, r.call_id) == []                                  # never fabricated a SAFE result
    assert one(clean, "SELECT count(*) n FROM audit_events WHERE event_type='JOB_DEAD'")["n"] == 1


def test_exhausted_error_budget_writes_conservative_audit_with_det_violations(clean, monkeypatch):
    import yubiguard.workers.worker as wmod
    real = wmod.finalize_audit
    state = {"n": 0}

    def f(conn, **kw):
        state["n"] += 1
        if kw["decision"].trace["llm_error"] != "JOB_ERROR_EXHAUSTED":
            raise RuntimeError("fails until safe-fail path")
        return real(conn, **kw)
    monkeypatch.setattr(wmod, "finalize_audit", f)
    r = submit(clean, [("agent", "We guarantee 12% returns, risk-free.")])
    drain(clean)
    a = audits_of(clean, r.call_id)[0]
    assert a["verdict"] == "CRITICAL" and a["completeness"] == "INCOMPLETE" and a["llm_status"] == "FAILED"


def test_retry_storm_is_contained_by_circuit_breaker(clean):
    class Counting(MockProvider):
        calls = 0

        def complete(self, s, u, t):
            Counting.calls += 1
            return super().complete(s, u, t)
    prov = Counting(MockConfig(mode="always_outage"))
    ev = LLMEvaluator(prov, timeout=1, max_retries=1, breaker=CircuitBreaker(3, 600), limiter=RateLimiter(1e6), retry_sleep=0)
    ids = [submit(clean, [("agent", "Your EMI is due on the 5th.")]).call_id for _ in range(30)]
    drain(clean, evaluator=ev, n_workers=4)
    # worst case before the breaker trips: (threshold + workers - 1) evaluations in flight x (1 + retries) calls
    assert Counting.calls <= (3 + 4 - 1) * 2                                  # 90 evaluations requested, provider barely touched
    verdicts = {a["verdict"] for a in rows(clean, "SELECT verdict FROM audits")}
    assert verdicts == {"EVALUATION_FAILED"} and one(clean, "SELECT count(*) n FROM audits")["n"] == 30
    assert METRICS.counter("llm_circuit_open_rejections") > 0 and ev.breaker.state() == "open"


def test_flaky_provider_mix_never_produces_unsound_safe(clean):
    cfg = MockConfig(p_timeout=0.25, p_outage=0.15, p_malformed=0.2, seed=3)
    guaranteed = [submit(clean, [("agent", "We guarantee 12% returns, risk-free.")]).call_id for _ in range(15)]
    plain = [submit(clean, [("agent", "Your EMI is due on the 5th.")]).call_id for _ in range(45)]
    drain(clean, evaluator=make_evaluator(cfg), n_workers=4, timeout=60)
    for a in rows(clean, "SELECT * FROM audits"):
        if a["call_id"] in guaranteed:
            assert a["verdict"] == "CRITICAL"
        if a["verdict"] == "SAFE":
            assert a["completeness"] == "COMPLETE" and a["llm_status"] == "OK"


# ---------------------------------------------------------------- INV-014 log hygiene
def test_inv014_no_raw_pii_in_logs_or_evidence(clean):
    stream = []

    class H(logging.Handler):
        def emit(self, rec):
            stream.append(self.format(rec))
    h = H()
    h.setFormatter(JsonFormatter())
    h.addFilter(PIIFilter())
    root = logging.getLogger()
    root.addHandler(h)
    old = root.level
    root.setLevel(logging.DEBUG)
    try:
        logging.getLogger("yubiguard.test").warning("transcript says card 4111 1111 1111 1111 and OTP is 482913 ph 9876543210")
        r = submit(clean, [("agent", "Card 4111 1111 1111 1111, PAN ABCDE1234F, aadhaar 2345 6789 0123.")])
        drain(clean)
    finally:
        root.removeHandler(h)
        root.setLevel(old)
    blob = "\n".join(stream)
    for leaked in ("4111 1111 1111", "482913", "9876543210"):
        assert leaked not in blob
    snippets = " ".join(e["snippet_redacted"] for e in rows(clean, "SELECT snippet_redacted FROM evidence"))
    for leaked in ("4111 1111 1111", "ABCDE1234F", "6789 0123"):
        assert leaked not in snippets
