"""Thread-safe in-process counters and latency reservoirs (exposed via /v1/metrics)."""
import threading
from collections import defaultdict, deque


class Metrics:
    def __init__(self):
        self._lock = threading.Lock()
        self._c = defaultdict(int)
        self._h = defaultdict(lambda: deque(maxlen=20000))

    def inc(self, name: str, n: int = 1):
        with self._lock:
            self._c[name] += n

    def observe(self, name: str, value: float):
        with self._lock:
            self._h[name].append(value)

    def counter(self, name: str) -> int:
        with self._lock:
            return self._c[name]

    def snapshot(self) -> dict:
        with self._lock:
            return {"counters": dict(self._c),
                    "latency_ms": {k: percentiles(list(v)) for k, v in self._h.items()}}


def percentiles(vals: list[float]) -> dict:
    if not vals:
        return {"n": 0}
    s = sorted(vals)
    n = len(s)

    def q(p):
        return round(s[min(n - 1, max(0, int(round(p * (n - 1)))))], 3)
    return {"n": n, "p50": q(0.50), "p95": q(0.95), "p99": q(0.99), "max": round(s[-1], 3)}


METRICS = Metrics()
