
import os
import platform
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

BENCH_DB = os.environ.get(
    "YG_BENCH_DATABASE_URL",
    "postgresql://postgres:postgres@localhost:5432/yubiguard_bench"
)


def fresh_pool(max_size=30):
    from yubiguard.database.db import make_pool, migrate, seed_default_policy

    assert BENCH_DB.rsplit("/", 1)[-1].endswith("_bench"), (
        "refusing to reset a non-bench database"
    )

    pool = make_pool(BENCH_DB, max_size=max_size)

    with pool.connection() as c:
        c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public")

    migrate(pool)
    seed_default_policy(pool)

    return pool


def call_in(ext_id, turns):
    from yubiguard.ingestion.models import CallIn

    return CallIn.model_validate({
        "external_call_id": ext_id,
        "started_at": (
            datetime.now(timezone.utc) - timedelta(minutes=10)
        ).isoformat(),
        "agent_id": "bench-agent",
        "messages": [
            {"speaker": s, "text": t}
            for s, t in turns
        ]
    })


def environment():
    cpu = "unknown"

    try:
        cpu = next(
            line.split(":")[1].strip()
            for line in open("/proc/cpuinfo")
            if line.startswith("model name")
        )
    except Exception:
        cpu = platform.processor() or "unknown"

    ram_gb = None

    try:
        if os.name == "nt":
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            memory = MEMORYSTATUSEX()
            memory.dwLength = ctypes.sizeof(memory)

            if ctypes.windll.kernel32.GlobalMemoryStatusEx(
                ctypes.byref(memory)
            ):
                ram_gb = round(
                    memory.ullTotalPhys / (1024 ** 3), 1
                )

        else:
            with open("/proc/meminfo") as f:
                total = next(
                    int(line.split()[1])
                    for line in f
                    if line.startswith("MemTotal")
                )

            ram_gb = round(total / 1048576, 1)

    except Exception:
        pass

    import psycopg

    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "cpu_model": cpu,
        "cpu_count": os.cpu_count(),
        "psycopg": psycopg.__version__,
        "ram_gb": ram_gb,
    }
