import os
import uuid
from datetime import datetime, timedelta, timezone

from yubiguard.ingestion.models import CallIn
from yubiguard.normalization.normalizer import NMessage, NormalizedCall, normalize
from yubiguard.policies.defaults import DEFAULT_POLICIES
from yubiguard.policies.engine import PolicyEngine
from yubiguard.policies.models import PolicySet

TEST_DB = os.environ.get("YG_TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/yubiguard_test")
_ENGINE = None


def default_engine() -> PolicyEngine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = PolicyEngine(PolicySet(version="2026.12.3", policies=DEFAULT_POLICIES))
    return _ENGINE


def now():
    return datetime.now(timezone.utc)


AGENT_OPEN = ("agent", "Hello, this call is being recorded. How can I help you today?")


def payload(msgs, ext_id=None, disclosure=True, started=None):
    """msgs: list of (speaker, text). Adds a recording disclosure unless disclosure=False."""
    msgs = list(msgs)
    if disclosure:
        msgs = [AGENT_OPEN] + msgs
    return {"external_call_id": ext_id or f"call-{uuid.uuid4().hex[:12]}",
            "started_at": (started or now() - timedelta(minutes=5)).isoformat(),
            "agent_id": "agent-1",
            "messages": [{"speaker": s, "text": t} for s, t in msgs]}


def ncall(msgs, disclosure=True):
    return normalize(CallIn.model_validate(payload(msgs, disclosure=disclosure)))


def detect(msgs, disclosure=True):
    return default_engine().detect(ncall(msgs, disclosure))


def policy_ids(msgs, disclosure=True):
    return {f.policy_id for f in detect(msgs, disclosure)}


# ---------------------------------------------------------------- DB-backed helpers
import time

from yubiguard.config import Settings
from yubiguard.evaluation.evaluator import CircuitBreaker, LLMEvaluator, RateLimiter
from yubiguard.evaluation.provider import MockConfig, MockProvider
from yubiguard.ingestion.service import submit_call
from yubiguard.workers.worker import Worker, WorkerPool, wait_until_idle


def make_settings(**kw):
    base = dict(max_attempts=3, backoff_base_seconds=0.01, backoff_cap_seconds=0.05, poll_interval_seconds=0.01,
                lease_seconds=60, llm_max_retries=1)
    base.update(kw)
    return Settings(**base)


def make_evaluator(cfg: MockConfig | None = None, **kw):
    prov = MockProvider(cfg or MockConfig())
    ev = LLMEvaluator(prov, timeout=kw.pop("timeout", 1.0), max_retries=kw.pop("max_retries", 1),
                      breaker=kw.pop("breaker", CircuitBreaker(10_000, 0.2)), limiter=RateLimiter(1e6),
                      retry_sleep=0.001)
    return ev


def submit(pool, msgs, tenant="t1", ext_id=None, disclosure=True, **kw):
    return submit_call(pool, tenant, CallIn.model_validate(payload(msgs, ext_id=ext_id, disclosure=disclosure)),
                       "corr-test", **kw)


def drain(pool, settings=None, evaluator=None, n_workers=1, timeout=30.0):
    settings = settings or make_settings()
    wp = WorkerPool(pool, evaluator or make_evaluator(), settings, n=n_workers)
    wp.start()
    ok = wait_until_idle(pool, timeout)
    wp.stop()
    assert ok, "queue did not drain in time"


def audits_of(pool, call_id):
    with pool.connection() as c:
        return c.execute("SELECT * FROM audits WHERE call_id=%s ORDER BY created_at", (call_id,)).fetchall()


def one(pool, sql, *args):
    with pool.connection() as c:
        return c.execute(sql, args).fetchone()


def rows(pool, sql, *args):
    with pool.connection() as c:
        return c.execute(sql, args).fetchall()
