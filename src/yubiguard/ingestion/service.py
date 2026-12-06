"""Transactional ingestion with idempotency (INV-004)."""
import uuid
from dataclasses import dataclass
from typing import Optional

from psycopg.types.json import Jsonb

from yubiguard.audit.repository import record_event
from yubiguard.ingestion.models import CallIn
from yubiguard.monitoring.metrics import METRICS
from yubiguard.normalization.normalizer import normalize, payload_hash


class ConflictError(Exception):
    """Same external_call_id re-submitted with a DIFFERENT payload."""


class NoActivePolicy(RuntimeError):
    pass


@dataclass
class SubmitResult:
    call_id: uuid.UUID
    job_id: Optional[uuid.UUID]
    status: str                  # CREATED | DUPLICATE
    policy_version: str


def submit_call(pool, tenant_id: str, payload: CallIn, correlation_id: str, max_attempts: int = 3) -> SubmitResult:
    nc = normalize(payload)          # raises NormalizationError (-> 422) before any DB work
    h = payload_hash(payload)
    with pool.connection() as conn:
        pol = conn.execute("SELECT version FROM policy_sets WHERE is_active").fetchone()
        if pol is None:
            raise NoActivePolicy("no active policy version")
        call_id = uuid.uuid4()
        row = conn.execute(
            "INSERT INTO calls(id, tenant_id, external_call_id, agent_id, started_at, payload_hash, quality, message_count) "
            "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (tenant_id, external_call_id) DO NOTHING RETURNING id",
            (call_id, tenant_id, nc.external_call_id, nc.agent_id, nc.started_at, h, Jsonb(nc.quality),
             len(nc.messages))).fetchone()
        if row is None:
            ex = conn.execute("SELECT id, payload_hash FROM calls WHERE tenant_id=%s AND external_call_id=%s",
                              (tenant_id, nc.external_call_id)).fetchone()
            if ex["payload_hash"] != h:
                raise ConflictError(f"external_call_id '{nc.external_call_id}' already exists with a different payload")
            job = conn.execute("SELECT id, policy_version FROM audit_jobs WHERE call_id=%s ORDER BY created_at LIMIT 1",
                               (ex["id"],)).fetchone()
            METRICS.inc("ingest_duplicates")
            return SubmitResult(ex["id"], job["id"] if job else None, "DUPLICATE", job["policy_version"] if job else pol["version"])
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO messages(call_id, seq, speaker, text, text_sha256, ts) VALUES (%s,%s,%s,%s,%s,%s)",
                [(call_id, m.seq, m.speaker, m.text, m.sha256, m.ts) for m in nc.messages])
        job_id = uuid.uuid4()
        conn.execute(
            "INSERT INTO audit_jobs(id, call_id, tenant_id, policy_version, revision, max_attempts, correlation_id) "
            "VALUES (%s,%s,%s,%s,1,%s,%s)", (job_id, call_id, tenant_id, pol["version"], max_attempts, correlation_id))
        record_event(conn, "CALL_RECEIVED", tenant_id=tenant_id, call_id=call_id, job_id=job_id,
                     correlation_id=correlation_id,
                     detail={"messages": len(nc.messages), "quality": nc.quality, "policy_version": pol["version"]})
    METRICS.inc("ingest_created")
    return SubmitResult(call_id, job_id, "CREATED", pol["version"])


def enqueue_reevaluation(pool, tenant_id: str, call_id, policy_version: Optional[str], correlation_id: str,
                         max_attempts: int = 3) -> dict:
    with pool.connection() as conn:
        call = conn.execute("SELECT id FROM calls WHERE id=%s AND tenant_id=%s", (call_id, tenant_id)).fetchone()
        if call is None:
            raise LookupError("call not found")
        if policy_version is None:
            r = conn.execute("SELECT version FROM policy_sets WHERE is_active").fetchone()
            if r is None:
                raise NoActivePolicy("no active policy version")
            policy_version = r["version"]
        elif conn.execute("SELECT 1 FROM policy_sets WHERE version=%s", (policy_version,)).fetchone() is None:
            raise LookupError(f"policy version {policy_version} not found")
        if conn.execute("SELECT 1 FROM messages WHERE call_id=%s AND text IS NULL LIMIT 1", (call_id,)).fetchone():
            raise LookupError("raw transcript purged by retention policy; cannot re-evaluate")
        # serialise revision allocation per (call, version)
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"{call_id}:{policy_version}",))
        rev = conn.execute("SELECT COALESCE(MAX(revision),0)+1 AS r FROM audit_jobs WHERE call_id=%s AND policy_version=%s",
                           (call_id, policy_version)).fetchone()["r"]
        job_id = uuid.uuid4()
        conn.execute("INSERT INTO audit_jobs(id, call_id, tenant_id, policy_version, revision, max_attempts, correlation_id) "
                     "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                     (job_id, call_id, tenant_id, policy_version, rev, max_attempts, correlation_id))
        record_event(conn, "REEVALUATION_REQUESTED", tenant_id=tenant_id, call_id=call_id, job_id=job_id,
                     correlation_id=correlation_id, detail={"policy_version": policy_version, "revision": rev})
    return {"job_id": job_id, "policy_version": policy_version, "revision": rev}
