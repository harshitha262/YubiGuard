"""Standalone worker process: `python -m yubiguard.workers`."""
import logging
import signal
import time

from yubiguard.config import Settings
from yubiguard.database.db import make_pool, migrate, seed_default_policy
from yubiguard.monitoring.logging import setup_logging
from yubiguard.runtime import build_evaluator
from yubiguard.workers.worker import WorkerPool


def main():
    setup_logging()
    s = Settings.from_env()
    pool = make_pool(s.database_url, max_size=s.pool_max_size)
    migrate(pool)
    seed_default_policy(pool)
    wp = WorkerPool(pool, build_evaluator(s), s)
    signal.signal(signal.SIGTERM, lambda *_: wp.stop_event.set())
    signal.signal(signal.SIGINT, lambda *_: wp.stop_event.set())
    wp.start()
    logging.getLogger("yubiguard").info("workers started: %d (llm=%s)", len(wp.workers), s.llm_provider)
    while not wp.stop_event.is_set():
        time.sleep(0.5)
    wp.stop()
    pool.close()


if __name__ == "__main__":
    main()
