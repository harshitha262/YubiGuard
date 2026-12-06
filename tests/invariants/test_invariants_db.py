"""Database-level invariants: each test tries to VIOLATE the invariant and expects rejection."""
import uuid

import psycopg
import pytest
from psycopg.errors import CheckViolation
from psycopg.types.json import Jsonb

import helpers
from helpers import audits_of, drain, one, rows, submit

pytestmark = pytest.mark.db


def raw_audit(conn, call_id, job_id, verdict, completeness="COMPLETE", llm="OK", rev=1):
    aid = uuid.uuid4()
    conn.execute("INSERT INTO audits(id, call_id, tenant_id, policy_version, revision, job_id, verdict, completeness, "
                 "max_severity, llm_status, decision_trace) VALUES (%s,%s,'t1','2026.12.3',%s,%s,%s,%s,'NONE',%s,%s)",
                 (aid, call_id, rev, job_id, verdict, completeness, llm, Jsonb({})))
    return aid


def raw_violation(conn, audit_id, call_id, severity="CRITICAL", method="DETERMINISTIC", with_evidence=True):
    vid = uuid.uuid4()
    conn.execute("INSERT INTO violations(id, audit_id, call_id, policy_id, policy_version, category, severity, method, "
                 "status, enforcement, explanation, evidence_quality) "
                 "VALUES (%s,%s,%s,'POL-X-001','2026.12.3','C',%s,%s,'CONFIRMED','BLOCK','x','EXACT_MATCH')",
                 (vid, audit_id, call_id, severity, method))
    if with_evidence:
        conn.execute("INSERT INTO evidence(id, violation_id, call_id, message_seq, speaker, span_start, span_end, kind, "
                     "snippet_redacted, snippet_sha256) VALUES (%s,%s,%s,0,'agent',0,3,'MATCH','abc','h')",
                     (uuid.uuid4(), vid, call_id))
    return vid


def new_call(pool):
    r = submit(pool, [("agent", "Your EMI is due on the 5th.")])
    return r.call_id, r.job_id


def test_inv001_db_rejects_downgraded_critical(clean):
    cid, jid = new_call(clean)
    with pytest.raises(CheckViolation, match="INV-001"):
        with clean.connection() as c:
            a = raw_audit(c, cid, jid, "WARNING")
            raw_violation(c, a, cid, "CRITICAL", "DETERMINISTIC")


def test_inv001_db_allows_llm_claimed_critical_without_forcing_verdict(clean):
    cid, jid = new_call(clean)
    with clean.connection() as c:                       # LLM-claimed CRITICAL does not force CRITICAL (INV-016)
        a = raw_audit(c, cid, jid, "REVIEW_REQUIRED")
        raw_violation(c, a, cid, "CRITICAL", "LLM")


@pytest.mark.parametrize("kw", [dict(verdict="SAFE", completeness="INCOMPLETE"),
                                dict(verdict="SAFE", llm="FAILED"),
                                dict(verdict="SAFE", llm="INVALID")])
def test_inv002_db_rejects_safe_when_incomplete_or_llm_not_ok(clean, kw):
    cid, jid = new_call(clean)
    with pytest.raises(CheckViolation):
        with clean.connection() as c:
            raw_audit(c, cid, jid, **kw)


def test_inv003_db_rejects_violation_without_evidence(clean):
    cid, jid = new_call(clean)
    with pytest.raises(CheckViolation, match="INV-003"):
        with clean.connection() as c:
            a = raw_audit(c, cid, jid, "CRITICAL")
            raw_violation(c, a, cid, with_evidence=False)


def test_inv003_db_rejects_evidence_pointing_to_missing_message(clean):
    cid, jid = new_call(clean)
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        with clean.connection() as c:
            a = raw_audit(c, cid, jid, "CRITICAL")
            vid = raw_violation(c, a, cid)
            c.execute("INSERT INTO evidence(id, violation_id, call_id, message_seq, speaker, span_start, span_end, kind, "
                      "snippet_redacted, snippet_sha256) VALUES (%s,%s,%s,999,'agent',0,3,'MATCH','a','h')",
                      (uuid.uuid4(), vid, cid))


def test_inv011_policy_versions_immutable_and_audits_append_only(clean):
    r = submit(clean, [("agent", "Your EMI is due on the 5th.")])
    drain(clean)
    aid = audits_of(clean, r.call_id)[0]["id"]
    with pytest.raises(CheckViolation, match="immutable"):
        with clean.connection() as c:
            c.execute("UPDATE policy_sets SET definition = '{}'::jsonb WHERE version='2026.12.3'")
    with pytest.raises(CheckViolation):
        with clean.connection() as c:
            c.execute("DELETE FROM policy_sets WHERE version='2026.12.3'")
    for sql in ("UPDATE audits SET verdict='SAFE' WHERE id=%s", "DELETE FROM audits WHERE id=%s"):
        with pytest.raises(CheckViolation, match="append-only"):
            with clean.connection() as c:
                c.execute(sql, (aid,))
    with pytest.raises(CheckViolation, match="append-only"):
        with clean.connection() as c:
            c.execute("DELETE FROM audit_events")


def test_inv011_old_audits_keep_their_policy_version_after_new_policy_activation(clean):
    from yubiguard.policies.defaults import DEFAULT_POLICIES
    from yubiguard.policies.models import PolicySet
    import json
    r = submit(clean, [("agent", "Your EMI is due on the 5th.")])
    drain(clean)
    ps = PolicySet(version=f"test-{uuid.uuid4().hex[:6]}", policies=DEFAULT_POLICIES)
    with clean.connection() as c:
        c.execute("UPDATE policy_sets SET is_active=false WHERE is_active")
        c.execute("INSERT INTO policy_sets(version, definition, checksum, is_active) VALUES (%s,%s,%s,true)",
                  (ps.version, json.dumps(ps.model_dump(mode="json")), ps.checksum()))
    try:
        assert audits_of(clean, r.call_id)[0]["policy_version"] == "2026.12.3"
        r2 = submit(clean, [("agent", "Your EMI is due on the 6th.")])
        assert one(clean, "SELECT policy_version FROM audit_jobs WHERE id=%s", r2.job_id)["policy_version"] == ps.version
    finally:
        with clean.connection() as c:
            c.execute("UPDATE policy_sets SET is_active=false WHERE is_active")
            c.execute("UPDATE policy_sets SET is_active=true WHERE version='2026.12.3'")


def test_inv015_job_state_machine(clean):
    cid, jid = new_call(clean)
    with pytest.raises(CheckViolation, match="INV-015"):
        with clean.connection() as c:
            c.execute("UPDATE audit_jobs SET state='DONE' WHERE id=%s", (jid,))        # QUEUED -> DONE
    drain(clean)
    with pytest.raises(CheckViolation, match="INV-015"):
        with clean.connection() as c:
            c.execute("UPDATE audit_jobs SET state='RUNNING' WHERE id=%s", (jid,))     # DONE -> RUNNING


def test_inv012_one_final_audit_per_revision_at_db_level(clean):
    cid, jid = new_call(clean)
    with clean.connection() as c:
        raw_audit(c, cid, jid, "CRITICAL")
    with pytest.raises(psycopg.errors.UniqueViolation):
        with clean.connection() as c:
            raw_audit(c, cid, jid, "CRITICAL")


def test_inv016_checker_rejects_llm_sole_critical():
    from yubiguard.invariants.checker import check_audit
    b = check_audit({"verdict": "CRITICAL", "completeness": "COMPLETE", "llm_status": "OK", "policy_version": "v"},
                    [{"method": "LLM", "severity": "CRITICAL", "enforcement": "ESCALATE", "policy_id": "p",
                      "evidence": [{"message_seq": 0, "span_start": 0, "span_end": 1,
                                    "snippet_sha256": __import__("yubiguard.invariants.checker", fromlist=["x"]).span_hash("a", 0, 1)}]}],
                   {0: "a"})
    assert any("INV-016" in x for x in b)


def test_checker_detects_tampered_evidence_hash_and_out_of_range_span():
    from yubiguard.invariants.checker import check_audit, span_hash
    audit = {"verdict": "CRITICAL", "completeness": "COMPLETE", "llm_status": "OK", "policy_version": "v"}
    v = lambda ev: [{"method": "DETERMINISTIC", "severity": "CRITICAL", "enforcement": "BLOCK", "policy_id": "p", "evidence": [ev]}]
    good = {"message_seq": 0, "span_start": 0, "span_end": 3, "snippet_sha256": span_hash("abcdef", 0, 3)}
    assert check_audit(audit, v(good), {0: "abcdef"}) == []
    assert any("hash mismatch" in x for x in check_audit(audit, v({**good, "snippet_sha256": "bad"}), {0: "abcdef"}))
    assert any("out of range" in x for x in check_audit(audit, v({**good, "span_end": 99}), {0: "abcdef"}))
    assert any("missing message" in x for x in check_audit(audit, v({**good, "message_seq": 5}), {0: "abcdef"}))
