"""Wiring helpers shared by API and workers."""
from yubiguard.config import Settings
from yubiguard.evaluation.evaluator import CircuitBreaker, LLMEvaluator, RateLimiter
from yubiguard.evaluation.provider import AnthropicProvider, LLMProvider, MockConfig, MockProvider


def build_provider(s: Settings) -> LLMProvider:
    if s.llm_provider == "anthropic":
        return AnthropicProvider(s.llm_api_key, s.llm_model)
    if s.llm_provider == "mock":
        return MockProvider(MockConfig())
    raise ValueError(f"unknown YG_LLM_PROVIDER '{s.llm_provider}'")


def build_evaluator(s: Settings, provider: LLMProvider | None = None) -> LLMEvaluator:
    return LLMEvaluator(provider or build_provider(s), timeout=s.llm_timeout_seconds, max_retries=s.llm_max_retries,
                        breaker=CircuitBreaker(s.breaker_threshold, s.breaker_cooldown_seconds),
                        limiter=RateLimiter(s.llm_rate_per_second))
