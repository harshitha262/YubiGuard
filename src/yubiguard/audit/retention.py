"""Data retention: purge RAW transcript text after N days while keeping audits, hashes and redacted evidence."""


def purge_raw_text(pool, older_than_days: int) -> int:
    with pool.connection() as conn:
        cur = conn.execute(
            "UPDATE messages SET text = NULL, purged_at = now() WHERE text IS NOT NULL AND call_id IN "
            "(SELECT id FROM calls WHERE created_at < now() - make_interval(days => %s))", (older_than_days,))
        return cur.rowcount
