from yubiguard.config import Settings


def test_documented_env_vars_are_honoured(monkeypatch):
    monkeypatch.setenv("YG_API_KEYS", "k:t:writer")
    monkeypatch.setenv("YG_DATABASE_URL", "postgresql://x/y")
    monkeypatch.setenv("YG_WORKER_COUNT", "7")
    monkeypatch.setenv("YG_LLM_TIMEOUT_SECONDS", "2.5")
    monkeypatch.setenv("YG_MAX_ATTEMPTS", "5")
    s = Settings.from_env()
    assert (s.api_keys_spec, s.database_url, s.worker_count, s.llm_timeout_seconds, s.max_attempts) == \
           ("k:t:writer", "postgresql://x/y", 7, 2.5, 5)


def test_defaults_when_unset(monkeypatch):
    for f in ("YG_API_KEYS", "YG_WORKER_COUNT"):
        monkeypatch.delenv(f, raising=False)
    s = Settings.from_env()
    assert s.api_keys_spec == "" and s.worker_count == 4 and s.llm_provider == "mock"
