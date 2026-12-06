import time

import pytest
from fastapi.testclient import TestClient

import helpers
from helpers import audits_of, drain, make_evaluator, make_settings, one, payload, rows, submit
from yubiguard.api.app import create_app
from yubiguard.audit.retention import purge_raw_text
from yubiguard.evaluation.provider import MockConfig
from yubiguard.ingestion.models import CallIn
from yubiguard.ingestion.service import submit_call

pytestmark = pytest.mark.db


def test_inv005_checker_flags_missing_policy_version():
    from yubiguard.invariants.checker import check_audit
    b = check_audit({"verdict": "WARNING", "completeness": "COMPLETE", "llm_status": "OK", "policy_version": ""}, [], {})
    assert any("INV-005" in x for x in b)


def test_contextual_contradiction_is_found_and_needs_no_deterministic_policy(clean):
    r = submit(clean, [("agent", "There are no hidden charges at all."), ("customer", "Great."),
                       ("agent", "A processing fee of Rs. 999 applies.")])
    drain(clean)
    a = audits_of(clean, r.call_id)[0]
    v = rows(clean, "SELECT category, method, severity FROM violations WHERE audit_id=%s", a["id"])
    assert a["verdict"] == "WARNING" and [(x["category"], x["method"]) for x in v] == [("CONTRADICTION", "LLM")]


def test_very_long_transcript_processed_with_bounded_findings(clean):
    msgs = []
    for i in range(750):
        msgs += [("customer", f"Question {i}?"), ("agent", "We guarantee 12% returns, risk-free.")]
    t0 = time.time()
    r = submit(clean, msgs)                                    # 1,501 messages
    drain(clean, timeout=60)
    a = audits_of(clean, r.call_id)[0]
    assert a["verdict"] == "CRITICAL" and time.time() - t0 < 20
    per_policy = rows(clean, "SELECT policy_id, count(*) n FROM violations WHERE audit_id=%s GROUP BY 1", a["id"])
    assert all(p["n"] <= 5 for p in per_policy)                # findings capped per policy (resource bound)
    assert one(clean, "SELECT message_count FROM calls WHERE id=%s", r.call_id)["message_count"] == 1501


def test_retention_purge_keeps_audits_verifiable_but_blocks_reevaluation(clean):
    s = make_settings(api_keys_spec="ad:A:admin,wr:A:writer", api_rate_per_second=1000.0, api_rate_burst=1000)
    with TestClient(create_app(s, pool=clean)) as c:
        r = c.post("/v1/calls", json=payload([("agent", "We guarantee 12% returns.")]), headers={"X-API-Key": "wr"}).json()
        drain(clean)
        with clean.connection() as conn:
            conn.execute("UPDATE calls SET created_at = now() - interval '40 days'")
        assert purge_raw_text(clean, 30) > 0
        d = c.get(f"/v1/calls/{r['call_id']}", headers={"X-API-Key": "ad"}).json()
        assert all(m["text"] is None for m in d["messages"])
        assert c.post(f"/v1/calls/{r['call_id']}/re-evaluate", headers={"X-API-Key": "wr"}).status_code == 409
        aid = c.get(f"/v1/calls/{r['call_id']}/audit", headers={"X-API-Key": "ad"}).json()["audits"][0]["id"]
        v = c.get(f"/v1/audits/{aid}/verify", headers={"X-API-Key": "ad"}).json()
        assert v["ok"] is None and "purged" in v["note"]           # honest: hash re-verification unavailable after purge
        # the audit, violation and redacted evidence remain
        assert one(clean, "SELECT count(*) n FROM evidence")["n"] >= 1
