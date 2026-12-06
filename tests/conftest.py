import pytest

import helpers
from yubiguard.database.db import make_pool, migrate, seed_default_policy
from yubiguard.monitoring.metrics import METRICS


def _ensure_database(url: str) -> None:
    import psycopg
    from psycopg import sql
    base, name = url.rsplit("/", 1)
    with psycopg.connect(base + "/postgres", autocommit=True) as c:
        if c.execute("SELECT 1 FROM pg_database WHERE datname=%s", (name,)).fetchone() is None:
            c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))


@pytest.fixture(scope="session")
def pool():
    assert helpers.TEST_DB.rsplit("/", 1)[-1].endswith("_test"), "refusing to reset a non-test database"
    _ensure_database(helpers.TEST_DB)
    p = make_pool(helpers.TEST_DB, max_size=40, min_size=2)
    with p.connection() as c:                      # fresh schema each session (policy versions are undeletable by design)
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
    migrate(p)
    seed_default_policy(p)
    yield p
    p.close()


@pytest.fixture
def clean(pool):
    with pool.connection() as c:
        c.execute("TRUNCATE evidence, violations, audits, audit_events, processing_attempts, audit_jobs, messages, calls "
                  "RESTART IDENTITY CASCADE")
        c.execute("DELETE FROM api_keys")
    METRICS._c.clear()
    yield pool
