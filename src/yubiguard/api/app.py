"""FastAPI application: auth, tenant isolation (INV-010), validation, idempotent ingestion, reporting."""
import json
import re
import threading
import uuid
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
import os
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from psycopg.types.json import Jsonb

from yubiguard import __version__
from yubiguard.audit.repository import record_event
from yubiguard.config import Settings
from yubiguard.database.db import hash_key, make_pool, migrate, seed_api_keys, seed_default_policy
from yubiguard.evaluation.evaluator import RateLimiter
from yubiguard.ingestion.models import MAX_BATCH, BatchIn, CallIn
from yubiguard.ingestion.service import ConflictError, NoActivePolicy, enqueue_reevaluation, submit_call
from yubiguard.invariants.checker import CATALOGUE, check_audit
from yubiguard.monitoring.logging import correlation_id, setup_logging
from yubiguard.monitoring.metrics import METRICS
from yubiguard.normalization.normalizer import NormalizationError
from yubiguard.normalization.redaction import redact
from yubiguard.policies.engine import PolicyEngine
from yubiguard.policies.models import PolicySet
from yubiguard.runtime import build_evaluator
from yubiguard.workers.worker import WorkerPool

ROLE_RANK = {"reader": 1, "writer": 2, "admin": 3}
_CID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
PLATFORM_TENANT = "platform"


class Principal(BaseModel):
    tenant: str
    role: str
    key_hash: str


class SubmitResponse(BaseModel):
    call_id: uuid.UUID
    job_id: Optional[uuid.UUID]
    status: str = Field(description="CREATED (202) or DUPLICATE (200, idempotent replay)")
    policy_version: str


class ReevalIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    policy_version: Optional[str] = Field(default=None, pattern=r"^[A-Za-z0-9._-]{1,40}$")


class PolicyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str
    policies: list[dict]
    activate: bool = True


def create_app(settings: Optional[Settings] = None, pool=None, evaluator=None) -> FastAPI:
    s = settings or Settings.from_env()
    owns_pool = pool is None
    state: dict = {"pool": pool, "workers": None, "limiters": {}, "fail_limiters": {}, "lock": threading.Lock()}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        setup_logging()
        if state["pool"] is None:
            state["pool"] = make_pool(s.database_url, max_size=s.pool_max_size)
        migrate(state["pool"])
        seed_default_policy(state["pool"])
        if s.api_keys_spec:
            seed_api_keys(state["pool"], s.api_keys_spec)
        if s.embedded_workers > 0:
            ev = evaluator or build_evaluator(s)
            state["evaluator"] = ev
            state["workers"] = WorkerPool(state["pool"], ev, s, n=s.embedded_workers)
            state["workers"].start()
        yield
        if state["workers"]:
            state["workers"].stop()
        if owns_pool:
            state["pool"].close()

    app = FastAPI(title="YubiGuard", version=__version__, lifespan=lifespan,
                  description="Continuous audit of autonomous voice-agent conversations (transcript-based).")
    P = lambda: state["pool"]  # noqa: E731

    # ------------------------------------------------------------------ middleware
    @app.middleware("http")
    async def guard(request: Request, call_next):
        cid = request.headers.get("x-correlation-id", "")
        cid = cid if _CID.match(cid) else uuid.uuid4().hex[:16]
        tok = correlation_id.set(cid)
        try:
            cl = request.headers.get("content-length")
            if cl and cl.isdigit() and int(cl) > s.max_body_bytes:
                resp = JSONResponse({"detail": "request body too large"}, status_code=413)
            else:
                resp = await call_next(request)
            resp.headers["x-correlation-id"] = cid
            return resp
        finally:
            correlation_id.reset(tok)

    # ------------------------------------------------------------------ auth
    def _auth_failed(request: Request):
        """Throttle repeated failed authentication per client address (key-guessing / unauthenticated flood)."""
        host = request.client.host if request.client else "unknown"
        with state["lock"]:
            lim = state["fail_limiters"].setdefault(host, RateLimiter(s.auth_fail_rate_per_second, s.auth_fail_burst))
        if not lim.try_acquire():
            METRICS.inc("auth_failures_throttled")
            raise HTTPException(429, "too many failed authentication attempts", headers={"Retry-After": "5"})
        METRICS.inc("auth_failures")
        raise HTTPException(401, "missing or invalid API key")

    def principal(request: Request, x_api_key: Optional[str] = Header(default=None)) -> Principal:
        if not x_api_key or len(x_api_key) > 200:
            _auth_failed(request)
        kh = hash_key(x_api_key)
        with P().connection() as c:
            row = c.execute("SELECT tenant_id, role FROM api_keys WHERE key_hash=%s", (kh,)).fetchone()
        if row is None:
            _auth_failed(request)
        with state["lock"]:
            lim = state["limiters"].setdefault(kh, RateLimiter(s.api_rate_per_second, s.api_rate_burst))
        if not lim.try_acquire():
            METRICS.inc("api_rate_limited")
            raise HTTPException(429, "rate limit exceeded", headers={"Retry-After": "1"})
        return Principal(tenant=row["tenant_id"], role=row["role"], key_hash=kh)

    def need(role: str):
        def dep(p: Principal = Depends(principal)) -> Principal:
            if ROLE_RANK[p.role] < ROLE_RANK[role]:
                raise HTTPException(403, f"role '{role}' required")
            return p
        return dep

    def own_call(conn, call_id: uuid.UUID, tenant: str) -> dict:
        r = conn.execute("SELECT * FROM calls WHERE id=%s AND tenant_id=%s", (call_id, tenant)).fetchone()
        if r is None:
            raise HTTPException(404, "call not found")           # same answer for 'absent' and 'not yours'
        return r

    # ------------------------------------------------------------------ error mapping
    def _submit(p: Principal, body: CallIn) -> tuple[int, SubmitResponse]:
        try:
            r = submit_call(P(), p.tenant, body, correlation_id.get(), s.max_attempts)
        except NormalizationError as e:
            raise HTTPException(422, str(e))
        except ConflictError as e:
            raise HTTPException(409, str(e))
        except NoActivePolicy as e:
            raise HTTPException(503, str(e))
        return (202 if r.status == "CREATED" else 200), SubmitResponse(**r.__dict__)

    # ------------------------------------------------------------------ ingestion
    @app.post("/v1/calls", response_model=SubmitResponse, status_code=202, tags=["ingestion"],
              responses={200: {"description": "idempotent replay of an identical submission"},
                         409: {"description": "same external_call_id, different payload"},
                         422: {"description": "validation error"}})
    def post_call(body: CallIn, request: Request, p: Principal = Depends(need("writer"))):
        code, resp = _submit(p, body)
        return JSONResponse(resp.model_dump(mode="json"), status_code=code)

    @app.post("/v1/calls/batch", tags=["ingestion"])
    def post_batch(body: BatchIn, p: Principal = Depends(need("writer"))):
        results = []
        for i, raw in enumerate(body.calls):
            ext = raw.get("external_call_id") if isinstance(raw, dict) else None
            try:
                item = CallIn.model_validate(raw)
                _, r = _submit(p, item)
                results.append({"index": i, "external_call_id": ext, **r.model_dump(mode="json")})
            except ValidationError as e:
                results.append({"index": i, "external_call_id": ext, "status": "REJECTED",
                                "errors": [{"loc": list(x["loc"]), "msg": x["msg"]} for x in e.errors()]})
            except HTTPException as e:
                results.append({"index": i, "external_call_id": ext,
                                "status": "CONFLICT" if e.status_code == 409 else "REJECTED", "errors": [e.detail]})
        summary: dict[str, int] = {}
        for r in results:
            summary[r["status"]] = summary.get(r["status"], 0) + 1
        return {"summary": summary, "results": results}

    # ------------------------------------------------------------------ reads
    @app.get("/v1/calls", tags=["reporting"])
    def list_calls(verdict: Optional[str] = Query(None, pattern="^(SAFE|WARNING|CRITICAL|REVIEW_REQUIRED|EVALUATION_FAILED)$"),
                   processing_status: Optional[str] = Query(None, pattern="^(QUEUED|RUNNING|DONE|DEAD)$"),
                   q: Optional[str] = Query(None, max_length=128),
                   limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0, le=1_000_000),
                   p: Principal = Depends(need("reader"))):
        where, args = ["c.tenant_id=%s"], [p.tenant]
        if verdict:
            where.append("a.verdict=%s"); args.append(verdict)
        if processing_status:
            where.append("j.state=%s"); args.append(processing_status)
        if q:
            where.append("position(lower(%s) in lower(c.external_call_id)) > 0"); args.append(q)
        base = ("FROM calls c LEFT JOIN LATERAL (SELECT * FROM audits WHERE call_id=c.id ORDER BY created_at DESC LIMIT 1) a ON true "
                "LEFT JOIN LATERAL (SELECT state FROM audit_jobs WHERE call_id=c.id ORDER BY created_at DESC LIMIT 1) j ON true "
                "WHERE " + " AND ".join(where))
        with P().connection() as c:
            total = c.execute("SELECT count(*) n " + base, args).fetchone()["n"]
            items = c.execute("SELECT c.id, c.external_call_id, c.agent_id, c.started_at, c.created_at, c.message_count, "
                              "a.id AS audit_id, a.verdict, a.completeness, a.max_severity, a.policy_version, a.revision, "
                              "j.state AS processing_status " + base + " ORDER BY c.created_at DESC LIMIT %s OFFSET %s",
                              args + [limit, offset]).fetchall()
        return {"total": total, "limit": limit, "offset": offset, "items": items}

    @app.get("/v1/calls/{call_id}", tags=["reporting"])
    def get_call(call_id: uuid.UUID, include_raw: bool = False, p: Principal = Depends(need("reader"))):
        if include_raw and ROLE_RANK[p.role] < ROLE_RANK["admin"]:
            raise HTTPException(403, "raw transcript requires admin role")
        with P().connection() as c:
            call = own_call(c, call_id, p.tenant)
            msgs = c.execute("SELECT seq, speaker, text, ts FROM messages WHERE call_id=%s ORDER BY seq", (call_id,)).fetchall()
            job = c.execute("SELECT state FROM audit_jobs WHERE call_id=%s ORDER BY created_at DESC LIMIT 1", (call_id,)).fetchone()
            if include_raw:
                record_event(c, "RAW_TRANSCRIPT_ACCESSED", tenant_id=p.tenant, call_id=call_id, correlation_id=correlation_id.get())
        for m in msgs:
            m["text"] = m["text"] if include_raw else (redact(m["text"]) if m["text"] is not None else None)
        call.pop("payload_hash", None)
        return {**call, "processing_status": job["state"] if job else None, "redacted": not include_raw, "messages": msgs}

    def _audits(c, call_id) -> list[dict]:
        audits = c.execute("SELECT * FROM audits WHERE call_id=%s ORDER BY created_at DESC, revision DESC", (call_id,)).fetchall()
        for a in audits:
            vs = c.execute("SELECT * FROM violations WHERE audit_id=%s ORDER BY severity DESC, policy_id", (a["id"],)).fetchall()
            for v in vs:
                v["evidence"] = c.execute("SELECT message_seq, speaker, span_start, span_end, kind, snippet_redacted, snippet_sha256 "
                                          "FROM evidence WHERE violation_id=%s ORDER BY message_seq", (v["id"],)).fetchall()
            a["violations"] = vs
        return audits

    @app.get("/v1/calls/{call_id}/audit", tags=["reporting"])
    def get_audit(call_id: uuid.UUID, p: Principal = Depends(need("reader"))):
        with P().connection() as c:
            own_call(c, call_id, p.tenant)
            return {"call_id": call_id, "audits": _audits(c, call_id)}

    @app.get("/v1/calls/{call_id}/violations", tags=["reporting"])
    def get_violations(call_id: uuid.UUID, p: Principal = Depends(need("reader"))):
        with P().connection() as c:
            own_call(c, call_id, p.tenant)
            a = _audits(c, call_id)
        return {"call_id": call_id, "audit_id": a[0]["id"] if a else None,
                "violations": [{k: v for k, v in x.items() if k != "evidence"} for x in (a[0]["violations"] if a else [])]}

    @app.get("/v1/calls/{call_id}/evidence", tags=["reporting"])
    def get_evidence(call_id: uuid.UUID, p: Principal = Depends(need("reader"))):
        with P().connection() as c:
            own_call(c, call_id, p.tenant)
            a = _audits(c, call_id)
        ev = [{"violation_id": v["id"], "policy_id": v["policy_id"], "policy_version": v["policy_version"],
               "method": v["method"], "severity": v["severity"], **e}
              for v in (a[0]["violations"] if a else []) for e in v["evidence"]]
        return {"call_id": call_id, "evidence": ev}

    @app.get("/v1/calls/{call_id}/status", tags=["reporting"])
    def get_status(call_id: uuid.UUID, p: Principal = Depends(need("reader"))):
        with P().connection() as c:
            own_call(c, call_id, p.tenant)
            jobs = c.execute("SELECT id, policy_version, revision, state, attempts, max_attempts, run_after, last_error, created_at, updated_at "
                             "FROM audit_jobs WHERE call_id=%s ORDER BY created_at", (call_id,)).fetchall()
            for j in jobs:
                j["attempts_log"] = c.execute("SELECT attempt_no, worker_id, started_at, finished_at, outcome, llm_status, error, duration_ms, queue_wait_ms "
                                              "FROM processing_attempts WHERE job_id=%s ORDER BY attempt_no", (j["id"],)).fetchall()
            events = c.execute("SELECT event_type, correlation_id, detail, created_at FROM audit_events WHERE call_id=%s ORDER BY id", (call_id,)).fetchall()
        return {"call_id": call_id, "jobs": jobs, "events": events}

    @app.get("/v1/audits/{audit_id}/verify", tags=["invariants"])
    def verify_audit(audit_id: uuid.UUID, p: Principal = Depends(need("reader"))):
        """Re-run the invariant checker against the persisted record (continuous verification)."""
        with P().connection() as c:
            a = c.execute("SELECT * FROM audits WHERE id=%s AND tenant_id=%s", (audit_id, p.tenant)).fetchone()
            if a is None:
                raise HTTPException(404, "audit not found")
            vs = c.execute("SELECT * FROM violations WHERE audit_id=%s", (audit_id,)).fetchall()
            for v in vs:
                v["evidence"] = c.execute("SELECT * FROM evidence WHERE violation_id=%s", (v["id"],)).fetchall()
            msgs = {m["seq"]: m["text"] for m in c.execute("SELECT seq, text FROM messages WHERE call_id=%s", (a["call_id"],)).fetchall()}
        if any(t is None for t in msgs.values()):
            return {"audit_id": audit_id, "ok": None, "note": "raw text purged by retention; hash re-verification unavailable",
                    "checked": list(CATALOGUE)}
        breaches = check_audit(a, vs, msgs)
        return {"audit_id": audit_id, "ok": not breaches, "breaches": breaches, "checked": list(CATALOGUE)}

    @app.post("/v1/calls/{call_id}/re-evaluate", status_code=202, tags=["ingestion"])
    def reevaluate(call_id: uuid.UUID, body: Optional[ReevalIn] = None, p: Principal = Depends(need("writer"))):
        try:
            r = enqueue_reevaluation(P(), p.tenant, call_id, body.policy_version if body else None,
                                     correlation_id.get(), s.max_attempts)
        except LookupError as e:
            raise HTTPException(404 if "not found" in str(e) else 409, str(e))
        except NoActivePolicy as e:
            raise HTTPException(503, str(e))
        return r

    # ------------------------------------------------------------------ policies
    @app.get("/v1/policies", tags=["policies"])
    def list_policies(p: Principal = Depends(need("reader"))):
        with P().connection() as c:
            return {"versions": c.execute("SELECT version, checksum, is_active, created_by, created_at, "
                                          "jsonb_array_length(definition->'policies') AS policy_count FROM policy_sets ORDER BY created_at DESC").fetchall()}

    @app.get("/v1/policies/{version}", tags=["policies"])
    def get_policy(version: str, p: Principal = Depends(need("reader"))):
        with P().connection() as c:
            r = c.execute("SELECT version, checksum, is_active, created_at, definition FROM policy_sets WHERE version=%s", (version,)).fetchone()
        if r is None:
            raise HTTPException(404, "policy version not found")
        return r

    @app.post("/v1/policies", status_code=201, tags=["policies"])
    def create_policy(body: PolicyCreate, p: Principal = Depends(need("admin"))):
        if p.tenant != PLATFORM_TENANT:
            raise HTTPException(403, "policy management is restricted to platform administrators")
        try:
            ps = PolicySet.model_validate({"version": body.version, "policies": body.policies})
        except ValidationError as e:
            raise HTTPException(422, [{"loc": list(x["loc"]), "msg": x["msg"]} for x in e.errors()][:20])
        failures = PolicyEngine(ps).self_test()                 # policy CI gate: its own test cases must pass
        if failures:
            raise HTTPException(422, {"policy_self_test_failed": failures})
        with P().connection() as c:
            if c.execute("SELECT 1 FROM policy_sets WHERE version=%s", (ps.version,)).fetchone():
                raise HTTPException(409, "policy version already exists (versions are immutable)")
            c.execute("INSERT INTO policy_sets(version, definition, checksum, is_active, created_by) VALUES (%s,%s,%s,false,%s)",
                      (ps.version, json.dumps(ps.model_dump(mode="json")), ps.checksum(), p.key_hash[:8]))
            if body.activate:
                c.execute("UPDATE policy_sets SET is_active=false WHERE is_active")
                c.execute("UPDATE policy_sets SET is_active=true WHERE version=%s", (ps.version,))
            record_event(c, "POLICY_VERSION_CREATED", tenant_id=p.tenant, correlation_id=correlation_id.get(),
                         detail={"version": ps.version, "activated": body.activate, "checksum": ps.checksum()})
        return {"version": ps.version, "checksum": ps.checksum(), "active": body.activate}

    # ------------------------------------------------------------------ observability
    @app.get("/v1/metrics", tags=["observability"])
    def metrics(p: Principal = Depends(need("reader"))):
        t = p.tenant
        with P().connection() as c:
            by_verdict = c.execute("SELECT verdict, count(*) n FROM audits WHERE tenant_id=%s GROUP BY verdict", (t,)).fetchall()
            jobs = c.execute("SELECT state, count(*) n FROM audit_jobs WHERE tenant_id=%s GROUP BY state", (t,)).fetchall()
            totals = c.execute("SELECT (SELECT count(*) FROM calls WHERE tenant_id=%s) calls, "
                               "(SELECT count(*) FROM audit_jobs WHERE tenant_id=%s AND attempts>1) retried_jobs, "
                               "(SELECT count(*) FROM audit_jobs WHERE tenant_id=%s) jobs, "
                               "(SELECT count(*) FROM violations v JOIN audits a ON a.id=v.audit_id WHERE a.tenant_id=%s) violations, "
                               "(SELECT coalesce(extract(epoch from now()-min(run_after)),0) FROM audit_jobs WHERE tenant_id=%s AND state='QUEUED') oldest_queued_s",
                               (t, t, t, t, t)).fetchone()
            lat = c.execute("""SELECT percentile_cont(ARRAY[0.5,0.95,0.99]) WITHIN GROUP (ORDER BY pa.queue_wait_ms) AS qw,
                                      percentile_cont(ARRAY[0.5,0.95,0.99]) WITHIN GROUP (ORDER BY pa.duration_ms) AS dur
                               FROM processing_attempts pa JOIN audit_jobs j ON j.id=pa.job_id
                               WHERE j.tenant_id=%s AND pa.outcome='AUDITED'""", (t,)).fetchone()
            e2e = c.execute("""SELECT percentile_cont(ARRAY[0.5,0.95,0.99]) WITHIN GROUP (ORDER BY extract(epoch from a.created_at - c.created_at)*1000) AS e
                               FROM audits a JOIN calls c ON c.id=a.call_id WHERE a.tenant_id=%s""", (t,)).fetchone()
            ev = c.execute("SELECT event_type, count(*) n FROM audit_events WHERE tenant_id=%s AND event_type IN "
                           "('LLM_UNAVAILABLE','JOB_REQUEUED','JOB_DEAD','INVARIANT_BREACH','DUPLICATE_FINAL_SUPPRESSED') GROUP BY event_type", (t,)).fetchall()
            sev = c.execute("SELECT v.category, v.severity, count(*) n FROM violations v JOIN audits a ON a.id=v.audit_id "
                            "WHERE a.tenant_id=%s GROUP BY 1,2 ORDER BY 3 DESC", (t,)).fetchall()
        pct = lambda arr: dict(zip(("p50", "p95", "p99"), [round(x, 2) for x in arr])) if arr and arr[0] is not None else None  # noqa: E731
        return {"calls": totals["calls"], "violations": totals["violations"], "audits_by_verdict": {r["verdict"]: r["n"] for r in by_verdict},
                "jobs_by_state": {r["state"]: r["n"] for r in jobs}, "oldest_queued_seconds": round(float(totals["oldest_queued_s"]), 2),
                "retry_rate": round(totals["retried_jobs"] / totals["jobs"], 4) if totals["jobs"] else 0.0,
                "latency_ms": {"queue_wait": pct(lat["qw"]), "processing": pct(lat["dur"]), "end_to_end": pct(e2e["e"])},
                "reliability_events": {r["event_type"]: r["n"] for r in ev}, "violations_by_category_severity": sev,
                "process": METRICS.snapshot()}

    @app.get("/v1/health", tags=["observability"])
    def health():
        out: dict = {"version": __version__}
        try:
            with P().connection() as c:
                c.execute("SELECT 1")
                q = c.execute("SELECT count(*) FILTER (WHERE state='QUEUED') queued, count(*) FILTER (WHERE state='RUNNING') running, "
                              "count(*) FILTER (WHERE state='DEAD') dead FROM audit_jobs").fetchone()
                pol = c.execute("SELECT version FROM policy_sets WHERE is_active").fetchone()
                llm = c.execute("SELECT count(*) n FROM audit_events WHERE event_type='LLM_UNAVAILABLE' AND created_at > now() - interval '5 minutes'").fetchone()["n"]
            out.update(db="ok", queue=q, active_policy=pol["version"] if pol else None, llm_unavailable_events_5m=llm)
            ev = state.get("evaluator")
            if ev:
                out["llm_circuit"] = ev.breaker.state()
            out["status"] = "ok" if pol and not q["dead"] and llm == 0 else "degraded"
            return out
        except Exception:
            return JSONResponse({**out, "status": "down", "db": "unreachable"}, status_code=503)

    @app.get("/v1/invariants", tags=["invariants"])
    def invariants(p: Principal = Depends(need("reader"))):
        return CATALOGUE

    ui_dir = Path(os.environ.get("YG_FRONTEND_DIR", "frontend/dist"))
    if ui_dir.is_dir():                      # dashboard (built React app); mounted LAST so /v1 and /docs take precedence
        app.mount("/", StaticFiles(directory=str(ui_dir), html=True), name="ui")
    return app
