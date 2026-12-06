"""Persistence of audits, violations, evidence and events. All writes for one audit are ONE transaction."""
import json
import uuid
from datetime import datetime
from typing import Optional

from psycopg.types.json import Jsonb

from yubiguard.invariants.checker import assert_audit, span_hash
from yubiguard.normalization.normalizer import NMessage, NormalizedCall
from yubiguard.normalization.redaction import redact
from yubiguard.policies.models import PolicySet
from yubiguard.scoring.decision import Decision


def record_event(conn, event_type: str, *, tenant_id=None, call_id=None, job_id=None, correlation_id=None,
                 detail: Optional[dict] = None) -> None:
    conn.execute("INSERT INTO audit_events(tenant_id, call_id, job_id, event_type, correlation_id, detail) "
                 "VALUES (%s,%s,%s,%s,%s,%s)",
                 (tenant_id, call_id, job_id, event_type, correlation_id, Jsonb(detail or {})))


def load_call(conn, call_id) -> NormalizedCall:
    c = conn.execute("SELECT * FROM calls WHERE id=%s", (call_id,)).fetchone()
    if c is None:
        raise LookupError(f"call {call_id} not found")
    rows = conn.execute("SELECT seq, speaker, text, ts FROM messages WHERE call_id=%s ORDER BY seq", (call_id,)).fetchall()
    if any(r["text"] is None for r in rows):
        raise LookupError("raw transcript text has been purged by retention policy; cannot (re-)evaluate")
    msgs = [NMessage(r["seq"], r["speaker"], r["text"], r["ts"]) for r in rows]
    return NormalizedCall(c["external_call_id"], c["agent_id"], c["started_at"], msgs, c["quality"] or {})


def load_policy_set(conn, version: str) -> PolicySet:
    r = conn.execute("SELECT definition FROM policy_sets WHERE version=%s", (version,)).fetchone()
    if r is None:
        raise LookupError(f"policy version {version} not found")
    return PolicySet.model_validate(r["definition"])


def finalize_audit(conn, *, job: dict, call: NormalizedCall, decision: Decision, llm_model: str,
                   prompt_version: str, evaluation_ms: float) -> Optional[uuid.UUID]:
    """Insert the final audit. Returns None if a final audit for (call, policy_version, revision) already exists
    (INV-012: retries / duplicate deliveries never create a second final record)."""
    texts = {m.seq: m.text for m in call.messages}
    speakers = {m.seq: m.speaker for m in call.messages}

    vdicts = []
    for v in decision.violations:
        ev = [{"message_seq": e.message_seq, "span_start": e.span_start, "span_end": e.span_end, "kind": e.kind,
               "snippet_sha256": span_hash(texts[e.message_seq], e.span_start, e.span_end) if e.message_seq in texts else ""}
              for e in v.evidence]
        vdicts.append({"method": v.method, "severity": v.severity, "enforcement": v.enforcement,
                       "policy_id": v.policy_id, "evidence": ev})
    audit_view = {"verdict": decision.verdict, "completeness": decision.completeness,
                  "llm_status": decision.llm_status, "policy_version": job["policy_version"]}
    assert_audit(audit_view, vdicts, texts)             # runtime invariant gate BEFORE any write

    audit_id = uuid.uuid4()
    row = conn.execute(
        "INSERT INTO audits(id, call_id, tenant_id, policy_version, revision, job_id, verdict, completeness, "
        "max_severity, llm_status, llm_model, llm_prompt_version, decision_trace, evaluation_ms) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
        "ON CONFLICT (call_id, policy_version, revision) DO NOTHING RETURNING id",
        (audit_id, job["call_id"], job["tenant_id"], job["policy_version"], job["revision"], job["id"],
         decision.verdict, decision.completeness, decision.max_severity, decision.llm_status, llm_model,
         prompt_version, Jsonb(decision.trace), evaluation_ms)).fetchone()
    if row is None:
        return None
    for v, vd in zip(decision.violations, vdicts):
        vid = uuid.uuid4()
        conn.execute(
            "INSERT INTO violations(id, audit_id, call_id, policy_id, policy_version, category, severity, method, "
            "status, enforcement, explanation, model_confidence, evidence_quality) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (vid, audit_id, job["call_id"], v.policy_id, job["policy_version"], v.category, v.severity, v.method,
             v.status, v.enforcement, redact(v.explanation)[:500], v.model_confidence, v.evidence_quality))
        for e, ed in zip(v.evidence, vd["evidence"]):
            snippet = redact(texts[e.message_seq][e.span_start:e.span_end])
            conn.execute(
                "INSERT INTO evidence(id, violation_id, call_id, message_seq, speaker, span_start, span_end, kind, "
                "snippet_redacted, snippet_sha256) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (uuid.uuid4(), vid, job["call_id"], e.message_seq, speakers[e.message_seq], e.span_start, e.span_end,
                 e.kind, snippet, ed["snippet_sha256"]))
    record_event(conn, "AUDIT_COMPLETED", tenant_id=job["tenant_id"], call_id=job["call_id"], job_id=job["id"],
                 correlation_id=job.get("correlation_id"),
                 detail={"audit_id": str(audit_id), "verdict": decision.verdict, "completeness": decision.completeness,
                         "violations": len(decision.violations), "policy_version": job["policy_version"]})
    return audit_id
