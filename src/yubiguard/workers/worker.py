"""Audit worker. Claim -> evaluate (no DB connection held during LLM I/O) -> decide -> fenced finalize."""
import logging
import random
import threading
import time
import uuid
from typing import Optional

from yubiguard.audit.repository import finalize_audit, load_call, load_policy_set, record_event
from yubiguard.config import Settings
from yubiguard.evaluation.evaluator import LLMEvaluator, LLMOutcome, PROMPT_VERSION
from yubiguard.invariants.checker import InvariantViolation
from yubiguard.monitoring.logging import correlation_id
from yubiguard.monitoring.metrics import METRICS
from yubiguard.policies.engine import PolicyEngine
from yubiguard.scoring.decision import decide
from yubiguard.workers import queue as q

log = logging.getLogger("yubiguard.worker")


class Worker:
    def __init__(self, pool, evaluator: LLMEvaluator, settings: Settings, worker_id: Optional[str] = None):
        worst_case = settings.llm_timeout_seconds * (1 + settings.llm_max_retries) + 5.0
        if settings.lease_seconds <= worst_case:        # otherwise a slow evaluation could outlive its lease (double work)
            raise ValueError(f"lease_seconds={settings.lease_seconds} must exceed worst-case evaluation time {worst_case:.1f}s "
                             "(llm_timeout_seconds x (1+llm_max_retries) + 5)")
        self.pool, self.evaluator, self.s = pool, evaluator, settings
        self.worker_id = worker_id or f"w-{uuid.uuid4().hex[:8]}"
        self._engines: dict[str, PolicyEngine] = {}
        self._lock = threading.Lock()

    # -- helpers ------------------------------------------------------------------------------
    def _engine(self, version: str) -> PolicyEngine:
        with self._lock:
            eng = self._engines.get(version)
        if eng is None:
            with self.pool.connection() as conn:
                eng = PolicyEngine(load_policy_set(conn, version))   # versions are immutable => cache is safe
            with self._lock:
                self._engines[version] = eng
        return eng

    def _event(self, etype, job, detail):
        try:
            with self.pool.connection() as conn:
                record_event(conn, etype, tenant_id=job["tenant_id"], call_id=job["call_id"], job_id=job["id"],
                             correlation_id=job.get("correlation_id"), detail=detail)
        except Exception:                                   # observability must not break processing
            log.warning("failed to record event %s", etype)

    # -- main loop ----------------------------------------------------------------------------
    def run_once(self) -> Optional[str]:
        job = q.claim_job(self.pool, self.worker_id, self.s.lease_seconds)
        if job is None:
            return None
        METRICS.inc("jobs_claimed")
        METRICS.observe("queue_wait_ms", float(job["queue_wait_ms"] or 0))
        return self.process(job)

    def run_forever(self, stop: threading.Event):
        while not stop.is_set():
            try:
                if self.run_once() is None:
                    stop.wait(self.s.poll_interval_seconds)
            except Exception:                               # e.g. DB outage: keep the loop alive, back off
                METRICS.inc("worker_loop_errors")
                log.exception("worker loop error")
                stop.wait(min(5.0, self.s.poll_interval_seconds * 10))

    # -- processing ---------------------------------------------------------------------------
    def process(self, job: dict) -> str:
        tok = correlation_id.set(job.get("correlation_id") or str(job["id"]))
        t0 = time.perf_counter()
        try:
            with self.pool.connection() as conn:
                call = load_call(conn, job["call_id"])
            engine = self._engine(job["policy_version"])
            findings = engine.detect(call)
            if job["attempts"] > job["max_attempts"]:       # lease-expiry beyond budget: no more LLM tries
                llm = LLMOutcome(status="FAILED", model=self.evaluator.provider.model, error="MAX_ATTEMPTS_EXHAUSTED")
            else:
                llm = self.evaluator.evaluate(call, {p.id for p in engine.policy_set.policies})
            decision = decide(findings, llm, call.quality)
            if llm.status == "FAILED":                       # INV-007: outages are observable
                METRICS.inc("evaluator_outage_events")
                self._event("LLM_UNAVAILABLE", job, {"error": llm.error, "attempt": job["attempts"]})
            if llm.status != "OK" and decision.verdict != "CRITICAL" and job["attempts"] < job["max_attempts"]:
                delay = q.backoff_seconds(job["attempts"], self.s.backoff_base_seconds, self.s.backoff_cap_seconds)
                with self.pool.connection() as conn:
                    if not q.requeue(conn, job, delay, llm.error or "llm unusable", "LLM_RETRY_SCHEDULED", llm.status):
                        return self._fenced(conn, job, llm.status, "superseded")
                    record_event(conn, "JOB_REQUEUED", tenant_id=job["tenant_id"], call_id=job["call_id"],
                                 job_id=job["id"], correlation_id=job.get("correlation_id"),
                                 detail={"reason": llm.error, "delay_s": round(delay, 2), "attempt": job["attempts"]})
                METRICS.inc("jobs_requeued")
                return "REQUEUED"
            return self._finalize(job, call, decision, llm, (time.perf_counter() - t0) * 1000)
        except Exception as exc:
            return self._on_error(job, exc)
        finally:
            correlation_id.reset(tok)

    def _fenced(self, conn, job, llm_status, now_state) -> str:
        q.close_attempt(conn, job, "FENCED_STALE_ATTEMPT", llm_status, f"lost lease: job is now {now_state}")
        record_event(conn, "STALE_ATTEMPT_FENCED", tenant_id=job["tenant_id"], call_id=job["call_id"], job_id=job["id"],
                     correlation_id=job.get("correlation_id"), detail={"attempt": job["attempts"], "job_state": now_state})
        METRICS.inc("stale_attempts_fenced")
        return "FENCED_STALE_ATTEMPT"

    def _finalize(self, job, call, decision, llm, elapsed_ms) -> str:
        with self.pool.connection() as conn:
            cur = conn.execute("SELECT state, attempts FROM audit_jobs WHERE id=%s FOR UPDATE", (job["id"],)).fetchone()
            owns = cur is not None and cur["state"] == "RUNNING" and cur["attempts"] == job["attempts"]
            if not owns and not (cur is not None and cur["state"] == "DONE"):   # DONE: idempotent path below suppresses
                return self._fenced(conn, job, llm.status, f"{cur['state']}/attempt {cur['attempts']}" if cur else "missing")
            audit_id = finalize_audit(conn, job=job, call=call, decision=decision, llm_model=llm.model,
                                      prompt_version=llm.prompt_version, evaluation_ms=elapsed_ms)
            outcome = "AUDITED" if audit_id else "DUPLICATE_FINAL_SUPPRESSED"
            still_owner = q.complete(conn, job, outcome, llm.status, elapsed_ms)
            if audit_id is None:
                record_event(conn, "DUPLICATE_FINAL_SUPPRESSED", tenant_id=job["tenant_id"], call_id=job["call_id"],
                             job_id=job["id"], correlation_id=job.get("correlation_id"), detail={})
            elif not still_owner:
                record_event(conn, "LEASE_LOST_BUT_FINALIZED", tenant_id=job["tenant_id"], call_id=job["call_id"],
                             job_id=job["id"], correlation_id=job.get("correlation_id"), detail={})
        METRICS.inc("jobs_done" if audit_id else "duplicate_finals_suppressed")
        METRICS.observe("audit_total_ms", elapsed_ms)
        return outcome

    def _on_error(self, job, exc: Exception) -> str:
        METRICS.inc("job_errors")
        log.error("job %s attempt %s failed: %s", job["id"], job["attempts"], type(exc).__name__)
        if isinstance(exc, InvariantViolation):
            METRICS.inc("invariant_breaches")
            self._event("INVARIANT_BREACH", job, {"breaches": exc.breaches})
        try:
            if job["attempts"] < job["max_attempts"]:
                delay = q.backoff_seconds(job["attempts"], self.s.backoff_base_seconds, self.s.backoff_cap_seconds)
                with self.pool.connection() as conn:
                    if not q.requeue(conn, job, delay, f"{type(exc).__name__}: {exc}", "ERROR_RETRY"):
                        return self._fenced(conn, job, None, "superseded")
                    record_event(conn, "JOB_REQUEUED", tenant_id=job["tenant_id"], call_id=job["call_id"],
                                 job_id=job["id"], correlation_id=job.get("correlation_id"),
                                 detail={"reason": type(exc).__name__, "attempt": job["attempts"]})
                METRICS.inc("jobs_requeued")
                return "REQUEUED_ERROR"
            return self._safe_fail(job, exc)
        except Exception:
            log.exception("error handler failed; lease expiry will recover job %s", job["id"])
            return "ERROR_HANDLER_FAILED"

    def _safe_fail(self, job, exc: Exception) -> str:
        """Retry budget exhausted: persist a conservative audit (never SAFE) or dead-letter."""
        try:
            with self.pool.connection() as conn:
                call = load_call(conn, job["call_id"])
            findings = self._engine(job["policy_version"]).detect(call)
            llm = LLMOutcome(status="FAILED", model=self.evaluator.provider.model, error="JOB_ERROR_EXHAUSTED")
            decision = decide(findings, llm, call.quality)
            return self._finalize(job, call, decision, llm, 0.0)
        except Exception as e2:
            with self.pool.connection() as conn:
                if not q.mark_dead(conn, job, f"{type(exc).__name__}: {exc}; safe-fail: {type(e2).__name__}"):
                    return self._fenced(conn, job, None, "superseded")
                record_event(conn, "JOB_DEAD", tenant_id=job["tenant_id"], call_id=job["call_id"], job_id=job["id"],
                             correlation_id=job.get("correlation_id"), detail={"error": type(exc).__name__})
            METRICS.inc("jobs_dead")
            return "DEAD"


class WorkerPool:
    def __init__(self, pool, evaluator, settings: Settings, n: Optional[int] = None):
        self.stop_event = threading.Event()
        self.workers = [Worker(pool, evaluator, settings, f"w{i}-{uuid.uuid4().hex[:4]}") for i in range(n or settings.worker_count)]
        self.threads: list[threading.Thread] = []

    def start(self):
        for w in self.workers:
            t = threading.Thread(target=w.run_forever, args=(self.stop_event,), name=w.worker_id, daemon=True)
            t.start()
            self.threads.append(t)

    def stop(self, timeout: float = 30.0):
        self.stop_event.set()                                # graceful: threads finish their current job
        for t in self.threads:
            t.join(timeout)


def wait_until_idle(pool, timeout: float = 60.0, poll: float = 0.05) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with pool.connection() as conn:
            n = conn.execute("SELECT count(*) AS n FROM audit_jobs WHERE state IN ('QUEUED','RUNNING')").fetchone()["n"]
        if n == 0:
            return True
        time.sleep(poll)
    return False
