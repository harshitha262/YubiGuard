"""Environment-driven configuration. No secrets have defaults except the local-dev DB URL."""
import os
from dataclasses import dataclass, fields


def _env(name, default, cast=str):
    v = os.environ.get(name)
    return cast(v) if v not in (None, "") else default


_ALIASES = {"api_keys_spec": "YG_API_KEYS"}


@dataclass(frozen=True)
class Settings:
    database_url: str = "postgresql://postgres:postgres@localhost:5432/yubiguard"
    # "key:tenant:role,key2:tenant2:role2" (keys are hashed on seed; never stored raw)
    api_keys_spec: str = ""
    worker_count: int = 4
    lease_seconds: int = 60
    max_attempts: int = 3
    backoff_base_seconds: float = 2.0
    backoff_cap_seconds: float = 60.0
    poll_interval_seconds: float = 0.2
    llm_provider: str = "mock"          # mock | anthropic
    llm_model: str = "claude-haiku-5-5"
    llm_api_key: str = ""
    llm_timeout_seconds: float = 8.0
    llm_max_retries: int = 1            # retries inside one attempt (total tries = 1 + retries)
    llm_rate_per_second: float = 50.0
    breaker_threshold: int = 5
    breaker_cooldown_seconds: float = 15.0
    max_body_bytes: int = 2_000_000
    api_rate_per_second: float = 100.0
    api_rate_burst: int = 200
    auth_fail_rate_per_second: float = 2.0     # failed-auth throttle per client address
    auth_fail_burst: int = 20
    embedded_workers: int = 0
    pool_max_size: int = 20

    @classmethod
    def env_name(cls, field_name: str) -> str:
        return _ALIASES.get(field_name, "YG_" + field_name.upper())

    @classmethod
    def from_env(cls) -> "Settings":
        kwargs = {}
        for f in fields(cls):
            env_name = cls.env_name(f.name)
            raw = os.environ.get(env_name)
            if raw not in (None, ""):
                kwargs[f.name] = type(f.default)(raw)
        return cls(**kwargs)
