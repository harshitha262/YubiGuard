"""Postgres-backed job queue: at-least-once delivery, leases, SKIP LOCKED claiming, fenced completion."""
import random
from typing import Optional

CLAIM_SQL = """
WITH picked AS (
  SELECT id FROM audit_jobs
  WHERE (state = 'QUEUED' AND run_after <= now()) OR (state = 'RUNNING' AND locked_until < now())
  ORDER BY run_after, created_at
  FOR UPDATE SKIP LOCKED LIMIT 1)
UPDATE audit_jobs j
   SET state = 'RUNNING', locked_by = %(worker)s, locked_until = now() + make_interval(secs => %(lease)s),
       attempts = j.attempts + 1, updated_at = now()
  FROM picked
 WHERE j.id = picked.id
RETURNING j.*, (EXTRACT(EPOCH FROM (clock_timestamp() - j.run_after)) * 1000) AS queue_wait_ms
"""


def claim_job(pool, worker_id: str, lease_seconds: float) -> Optional[dict]:
    with pool.connection() as conn:
        job = conn.execute(CLAIM_SQL, {"worker": worker_id, "lease": lease_seconds}).fetchone()
        if job is None:
            return None
        # INV-009: every attempt is recorded in the same transaction as the claim; crashed ones are marked
        conn.execute("UPDATE processing_attempts SET outcome='ABANDONED', finished_at=now() "
                     "WHERE job_id=%s AND outcome='STARTED' AND attempt_no < %s", (job["id"], job["attempts"]))
        conn.execute("INSERT INTO processing_attempts(job_id, attempt_no, worker_id, queue_wait_ms, correlation_id) "
                     "VALUES (%s,%s,%s,%s,%s)",
                     (job["id"], job["attempts"], worker_id, job["queue_wait_ms"], job["correlation_id"]))
        return job


def backoff_seconds(attempt: int, base: float, cap: float, rng=random) -> float:
    """Exponential backoff with jitter in [0.5, 1.0]."""
    return min(cap, base * (2 ** max(0, attempt - 1))) * rng.uniform(0.5, 1.0)


def requeue(conn, job: dict, delay: float, error: str, outcome: str, llm_status: Optional[str] = None) -> bool:
    """Requeue only if this attempt still owns the job (fencing). Returns False if it was superseded."""
    cur = conn.execute("UPDATE audit_jobs SET state='QUEUED', locked_by=NULL, locked_until=NULL, last_error=%s, "
                       "run_after = now() + make_interval(secs => %s), updated_at=now() "
                       "WHERE id=%s AND state='RUNNING' AND attempts=%s", (error[:500], delay, job["id"], job["attempts"]))
    if cur.rowcount != 1:
        close_attempt(conn, job, "FENCED_STALE_ATTEMPT", llm_status, "superseded by a newer attempt; requeue ignored")
        return False
    close_attempt(conn, job, outcome, llm_status, error)
    return True


def complete(conn, job: dict, outcome: str, llm_status: Optional[str], duration_ms: float) -> bool:
    cur = conn.execute("UPDATE audit_jobs SET state='DONE', locked_by=NULL, locked_until=NULL, updated_at=now() "
                       "WHERE id=%s AND state='RUNNING' AND attempts=%s", (job["id"], job["attempts"]))
    close_attempt(conn, job, outcome, llm_status, None, duration_ms)
    return cur.rowcount == 1          # False => lease lost (another worker took over)


def mark_dead(conn, job: dict, error: str) -> bool:
    cur = conn.execute("UPDATE audit_jobs SET state='DEAD', locked_by=NULL, locked_until=NULL, last_error=%s, updated_at=now() "
                       "WHERE id=%s AND state='RUNNING' AND attempts=%s", (error[:500], job["id"], job["attempts"]))
    if cur.rowcount != 1:
        close_attempt(conn, job, "FENCED_STALE_ATTEMPT", None, "superseded by a newer attempt; dead-letter ignored")
        return False
    close_attempt(conn, job, "DEAD_LETTERED", None, error)
    return True


def close_attempt(conn, job, outcome, llm_status, error, duration_ms=None):
    conn.execute("UPDATE processing_attempts SET finished_at=now(), outcome=%s, llm_status=%s, error=%s, duration_ms=%s "
                 "WHERE job_id=%s AND attempt_no=%s", (outcome, llm_status, (error or None) and error[:500],
                                                       duration_ms, job["id"], job["attempts"]))
