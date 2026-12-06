"""Connection pool, migration and seeding."""
import hashlib
import json
from pathlib import Path

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

_SCHEMA = (Path(__file__).parent / "schema.sql").read_text()


def make_pool(url: str, max_size: int = 20, min_size: int = 2) -> ConnectionPool:
    pool = ConnectionPool(url, min_size=min_size, max_size=max_size, open=True,
                          kwargs={"row_factory": dict_row}, timeout=10)
    pool.wait(timeout=30)
    return pool


def migrate(pool: ConnectionPool) -> None:
    with pool.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(74610001)")   # serialise concurrent service starts
        conn.execute(_SCHEMA)


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def seed_api_keys(pool: ConnectionPool, spec: str) -> int:
    n = 0
    with pool.connection() as conn:
        for item in filter(None, (s.strip() for s in spec.split(","))):
            key, tenant, role = item.split(":")
            conn.execute("INSERT INTO api_keys(key_hash, tenant_id, role) VALUES (%s,%s,%s) "
                         "ON CONFLICT (key_hash) DO UPDATE SET tenant_id=EXCLUDED.tenant_id, role=EXCLUDED.role",
                         (hash_key(key), tenant, role))
            n += 1
    return n


def seed_default_policy(pool: ConnectionPool) -> str:
    from yubiguard.policies.defaults import DEFAULT_POLICIES, DEFAULT_POLICY_VERSION
    from yubiguard.policies.models import PolicySet
    ps = PolicySet(version=DEFAULT_POLICY_VERSION, policies=DEFAULT_POLICIES)
    with pool.connection() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(74610002)")
        if conn.execute("SELECT 1 FROM policy_sets WHERE version=%s", (ps.version,)).fetchone() is None:
            has_active = conn.execute("SELECT 1 FROM policy_sets WHERE is_active").fetchone()
            conn.execute("INSERT INTO policy_sets(version, definition, checksum, is_active, created_by) "
                         "VALUES (%s,%s,%s,%s,'system')",
                         (ps.version, json.dumps(ps.model_dump(mode="json")), ps.checksum(), has_active is None))
    return ps.version
