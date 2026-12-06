"""Red-team attempts that target races and idempotency at the service level."""
import threading

import pytest

from helpers import audits_of, drain, make_evaluator, one, rows, submit
from yubiguard.ingestion.service import enqueue_reevaluation

pytestmark = pytest.mark.db


def test_concurrent_reevaluations_get_unique_revisions_and_exactly_one_audit_each(clean):
    r = submit(clean, [("agent", "We guarantee 12% returns.")])
    drain(clean)
    out, errs = [], []

    def go():
        try:
            out.append(enqueue_reevaluation(clean, "t1", r.call_id, None, "c")["revision"])
        except Exception as e:                      # pragma: no cover
            errs.append(e)
    ts = [threading.Thread(target=go) for _ in range(12)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs and sorted(out) == list(range(2, 14))          # no duplicate/skipped revision numbers
    drain(clean, n_workers=4)
    revs = sorted(a["revision"] for a in audits_of(clean, r.call_id))
    assert revs == list(range(1, 14))                               # one final audit per revision
    assert one(clean, "SELECT count(*) n FROM audit_jobs WHERE state<>'DONE'")["n"] == 0


def test_reevaluating_under_unknown_or_other_tenant_call_is_rejected(clean):
    r = submit(clean, [("agent", "hi")], tenant="A")
    with pytest.raises(LookupError):
        enqueue_reevaluation(clean, "B", r.call_id, None, "c")
    with pytest.raises(LookupError):
        enqueue_reevaluation(clean, "A", r.call_id, "no-such-version", "c")


def test_failed_authentication_flood_is_throttled_per_client(clean):
    from fastapi.testclient import TestClient
    from helpers import make_settings
    from yubiguard.api.app import create_app
    s = make_settings(api_keys_spec="good:A:reader", api_rate_per_second=1000.0, api_rate_burst=1000,
                      auth_fail_rate_per_second=0.5, auth_fail_burst=5)
    with TestClient(create_app(s, pool=clean)) as c:
        codes = [c.get("/v1/calls", headers={"X-API-Key": f"guess-{i}"}).status_code for i in range(40)]
        assert codes.count(401) == 5 and codes.count(429) == 35          # burst of 5 failures, then throttled
        assert c.get("/v1/calls", headers={"X-API-Key": "good"}).status_code in (200, 429)


def test_worker_refuses_lease_shorter_than_worst_case_evaluation(clean):
    from helpers import make_settings
    from yubiguard.workers.worker import Worker
    with pytest.raises(ValueError, match="lease_seconds"):
        Worker(clean, make_evaluator(), make_settings(lease_seconds=10, llm_timeout_seconds=8.0, llm_max_retries=1))


def test_stale_attempt_is_fenced_while_newer_attempt_is_still_running(clean):
    """A zombie (attempt 1, lease expired) must NOT commit an audit while attempt 2 holds the job."""
    import time
    from yubiguard.workers import queue as q
    from yubiguard.workers.worker import Worker
    from helpers import make_settings
    r = submit(clean, [("agent", "We guarantee 12% returns.")])
    zombie_job = q.claim_job(clean, "zombie", lease_seconds=0.1)          # attempt 1
    time.sleep(0.2)
    newer_job = q.claim_job(clean, "newer", lease_seconds=60)            # attempt 2 now owns the job (still RUNNING)
    assert newer_job["attempts"] == 2
    out = Worker(clean, make_evaluator(), make_settings(), "zombie").process(zombie_job)
    assert out == "FENCED_STALE_ATTEMPT"
    assert audits_of(clean, r.call_id) == []                              # zombie wrote nothing
    outcomes = {a["attempt_no"]: a["outcome"] for a in rows(clean, "SELECT attempt_no, outcome FROM processing_attempts WHERE job_id=%s", r.job_id)}
    assert outcomes[1] == "FENCED_STALE_ATTEMPT"
    assert one(clean, "SELECT count(*) n FROM audit_events WHERE event_type='STALE_ATTEMPT_FENCED'")["n"] == 1
    # the legitimate owner then completes normally
    assert Worker(clean, make_evaluator(), make_settings(), "newer").process(newer_job) == "AUDITED"
    assert len(audits_of(clean, r.call_id)) == 1


def test_stale_attempt_cannot_requeue_or_dead_letter_a_job_owned_by_a_newer_attempt(clean):
    import time
    from yubiguard.workers import queue as q
    r = submit(clean, [("agent", "hi there")])
    zombie = q.claim_job(clean, "zombie", lease_seconds=0.1)
    time.sleep(0.2)
    newer = q.claim_job(clean, "newer", lease_seconds=60)
    with clean.connection() as c:
        assert q.requeue(c, zombie, 1.0, "x", "ERROR_RETRY") is False
    with clean.connection() as c:
        assert q.mark_dead(c, zombie, "x") is False
    job = one(clean, "SELECT state, attempts, locked_by FROM audit_jobs WHERE id=%s", r.job_id)
    assert (job["state"], job["attempts"], job["locked_by"]) == ("RUNNING", 2, "newer")      # untouched
    outcomes = {a["attempt_no"]: a["outcome"] for a in rows(clean, "SELECT attempt_no, outcome FROM processing_attempts WHERE job_id=%s", r.job_id)}
    assert outcomes == {1: "FENCED_STALE_ATTEMPT", 2: "STARTED"}
