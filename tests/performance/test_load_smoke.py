"""Load smoke test (CI-sized). Full benchmarks live in benchmarks/bench_perf.py."""
import time

import pytest

import helpers
from helpers import drain, make_evaluator, one, rows
from yubiguard.evaluation.provider import MockConfig
from yubiguard.ingestion.models import CallIn
from yubiguard.ingestion.service import submit_call

pytestmark = pytest.mark.db


def test_300_calls_with_flaky_llm_complete_correctly_and_fast_enough(clean):
    n = 300
    ids = []
    for i in range(n):
        crit = i % 5 == 0
        msgs = [("agent", "We guarantee 12% returns.")] if crit else [("agent", "Your EMI is due on the 5th.")]
        ids.append((submit_call(clean, "t", CallIn.model_validate(helpers.payload(msgs)), "c").call_id, crit))
    t0 = time.time()
    drain(clean, evaluator=make_evaluator(MockConfig(latency_ms=10, p_timeout=0.1, p_outage=0.05, seed=5)), n_workers=8, timeout=90)
    wall = time.time() - t0
    got = {r["call_id"]: r["verdict"] for r in rows(clean, "SELECT call_id, verdict FROM audits")}
    assert len(got) == n
    for cid, crit in ids:
        assert (got[cid] == "CRITICAL") == crit or (not crit and got[cid] in ("SAFE", "EVALUATION_FAILED"))
    assert one(clean, "SELECT count(*) n FROM audits WHERE verdict='SAFE' AND (completeness<>'COMPLETE' OR llm_status<>'OK')")["n"] == 0
    assert one(clean, "SELECT count(*) n FROM audit_jobs WHERE state='DEAD'")["n"] == 0
    assert wall < 60, f"300 audits took {wall:.1f}s"
