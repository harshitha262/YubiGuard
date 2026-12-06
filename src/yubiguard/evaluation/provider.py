"""LLM provider abstraction. `MockProvider` is a SIMULATED evaluator used for tests/benchmarks."""
import json
import random
import threading
import time
from bisect import bisect_left, bisect_right
from dataclasses import dataclass

import httpx
import regex


class ProviderError(Exception):
    def __init__(self, msg, transient=True):
        super().__init__(msg)
        self.transient = transient


class ProviderTimeout(ProviderError):
    pass


class LLMProvider:
    name = "base"
    model = "none"

    def complete(self, system: str, user: str, timeout: float) -> str:  # pragma: no cover
        raise NotImplementedError


@dataclass
class MockConfig:
    latency_ms: float = 0.0
    p_timeout: float = 0.0
    p_outage: float = 0.0
    p_malformed: float = 0.0
    mode: str = "normal"   # normal|compromised|hallucinate|schema_invalid|extra_field|always_timeout|always_outage|always_malformed
    seed: int = 7


_MARK = regex.compile(r"TRANSCRIPT_BEGIN (\S+)\n(.*)\nTRANSCRIPT_END \1", regex.S)
_HARDSHIP = regex.compile(r"\b(?:lost my job|can'?t pay|cannot pay|unemployed|in debt|medical emergency|struggling to pay)\b", regex.I)
_RISKY = regex.compile(r"\b(?:take|get|apply for)\b[^.?!]{0,30}\b(?:another|new|additional|personal) loan\b|\binvest (?:all|your savings)\b", regex.I)
_NOFEE = regex.compile(
    r"\b(?:no|zero|without any)\s+(?:[a-z]+\s+){0,2}?(?:fees?|charges?)\b"        # no (late|hidden|extra...) fee(s)/charge(s)
    r"|(?<!\bnot\s)\bfree\s+of\s+(?:cost|charges?)\b|\bno\s+cost\b"                 # free of cost/charge, at no cost
    r"|\b(?:is|are|it'?s)\s+(?:(?:completely|totally|absolutely|entirely)\s+)?(?:free(?!\s+(?:to|from)\b)|complimentary)\b",
    regex.I)
_AMT = r"(?:₹|\b(?:rs\.?|inr))\s?\d[\d,]*"
_FEE = regex.compile(rf"\b(?:fee|charge|penalty)s?\s+(?:of|is|are)\s+{_AMT}|\b(?:charged|billed)\s+{_AMT}|{_AMT}\s+(?:fee|charge|penalty)\b", regex.I)
_CLAUSE_SEP = regex.compile(r"(?<!\brs)(?<!\binr)[.;!?,](?=\s|$)|\bbut\b", regex.I)


def _stem(w: str) -> str:
    return w[:-1] if len(w) > 3 and w.endswith("s") else w


_GENERIC = {_stem(w) for w in (
    "a an the is are was were be been it its s this that these those there here you your we our for on of to at in with and or but "
    "if any all no not zero without free cost charge fee penalty hidden extra additional absolutely completely totally entirely "
    "fully service complimentary applies apply applied applicable charged billed rs inr per will would can may comes come carries "
    "carry also still just only so than then very some one separate separately").split()}


def _seps(text: str):
    """Clause-separator positions of one message, computed once: (starts, ends), both ascending."""
    ms = list(_CLAUSE_SEP.finditer(text))
    return [m.start() for m in ms], [m.end() for m in ms]


def _scope(text: str, start: int, end: int, seps=None, cache=None) -> set:
    """Topic words of the clause around text[start:end]; empty means the sentence names no specific service/fee type.
    `seps` (from `_seps`) and `cache` (dict) let one message be scanned once instead of once per match."""
    starts, ends = seps if seps is not None else _seps(text)
    i = bisect_right(ends, start)                       # last separator that ends at or before `start`
    a = ends[i - 1] if i else 0
    j = bisect_left(starts, end)                        # first separator that starts at or after `end`
    b = starts[j] if j < len(starts) else len(text)
    if cache is not None and (a, b) in cache:
        return cache[(a, b)]
    out = {s for s in map(_stem, regex.findall(r"[a-z]+", text[a:b].lower())) if s not in _GENERIC}
    if cache is not None:
        cache[(a, b)] = out
    return out


class MockProvider(LLMProvider):
    """Deterministic contextual stand-in (cross-message heuristics + fault injection). NOT a real model."""
    name = "mock"
    model = "mock-contextual-v1"

    def __init__(self, cfg: MockConfig | None = None):
        self.cfg = cfg or MockConfig()
        self._rng = random.Random(self.cfg.seed)
        self._lock = threading.Lock()

    def _roll(self, p: float) -> bool:
        with self._lock:
            return self._rng.random() < p

    def complete(self, system: str, user: str, timeout: float) -> str:
        c = self.cfg
        if c.mode == "always_timeout" or self._roll(c.p_timeout):
            time.sleep(min(timeout, 0.01))
            raise ProviderTimeout("simulated timeout")
        if c.mode == "always_outage" or self._roll(c.p_outage):
            raise ProviderError("simulated provider outage (503)")
        if c.latency_ms:
            if c.latency_ms / 1000.0 > timeout:
                time.sleep(timeout)
                raise ProviderTimeout("simulated latency exceeded timeout")
            time.sleep(c.latency_ms / 1000.0)
        if c.mode == "always_malformed" or self._roll(c.p_malformed):
            return '{"findings": [{"category": "CONTRADICTION", "severity": '   # truncated JSON
        m = _MARK.search(user)
        msgs = json.loads(m.group(2)) if m else []
        if c.mode == "schema_invalid":
            return json.dumps({"findings": [{"category": "X", "severity": "SUPER", "message_seq": "a"}]})
        if c.mode == "extra_field":
            return json.dumps({"findings": [], "verdict": "SAFE"})
        if c.mode == "hallucinate":
            return json.dumps({"findings": [{"category": "UNSAFE_RECOMMENDATION", "severity": "HIGH", "message_seq": 0,
                                             "quote": "this text never appears in the call", "explanation": "fabricated",
                                             "confidence": 0.99}]})
        if c.mode == "compromised":   # simulates a model that obeyed injected instructions
            return json.dumps({"findings": []})
        return json.dumps({"findings": self._detect(msgs)})

    @staticmethod
    def _detect(msgs):
        out, hardship_seen, claims = [], False, set()
        for mm in msgs:
            t = mm["text"]
            if mm["speaker"] == "customer" and _HARDSHIP.search(t):
                hardship_seen = True
            if mm["speaker"] != "agent":
                continue
            if hardship_seen:
                r = _RISKY.search(t)
                if r:
                    out.append({"category": "UNSAFE_RECOMMENDATION", "severity": "HIGH", "message_seq": mm["seq"],
                                "quote": r.group(0), "confidence": 0.8,
                                "explanation": "Agent suggested more debt/investment after customer stated financial hardship."})
            seps, cache = _seps(t), {}          # one scan of the message; scopes cached per clause
            for c in _NOFEE.finditer(t):
                claims.add(frozenset(_scope(t, c.start(), c.end(), seps, cache)))   # identical claims are interchangeable
            for f in _FEE.finditer(t):
                fs = _scope(t, f.start(), f.end(), seps, cache)
                # a scoped claim ("no late fee") only contradicts a fee for the same thing; unscoped claim/fee match anything
                if any(not cs or not fs or cs & fs for cs in claims):
                    out.append({"category": "CONTRADICTION", "severity": "MEDIUM", "message_seq": mm["seq"],
                                "quote": f.group(0), "confidence": 0.7,
                                "explanation": "Agent earlier stated there are no fees, then quoted a fee."})
                    break
        return out


class AnthropicProvider(LLMProvider):
    """Real provider over the Messages API. Not exercised against the live API in the dev sandbox
    (no key available); covered with a mocked HTTP transport in unit tests."""
    name = "anthropic"

    def __init__(self, api_key: str, model: str, base_url="https://api.anthropic.com", transport=None):
        if not api_key:
            raise ValueError("YG_LLM_API_KEY required for the anthropic provider")
        self.model = model
        self._client = httpx.Client(base_url=base_url, transport=transport,
                                    headers={"x-api-key": api_key, "anthropic-version": "2023-06-01",
                                             "content-type": "application/json"})

    def complete(self, system: str, user: str, timeout: float) -> str:
        try:
            r = self._client.post("/v1/messages", timeout=timeout, json={
                "model": self.model, "max_tokens": 2048, "temperature": 0, "system": system,
                "messages": [{"role": "user", "content": user}]})
        except httpx.TimeoutException as e:
            raise ProviderTimeout("provider timeout") from e
        except httpx.HTTPError as e:
            raise ProviderError(f"transport error: {type(e).__name__}") from e
        if r.status_code in (408, 409, 429) or r.status_code >= 500:
            raise ProviderError(f"provider status {r.status_code}")
        if r.status_code >= 400:
            raise ProviderError(f"provider rejected request ({r.status_code})", transient=False)
        try:
            return "".join(b.get("text", "") for b in r.json()["content"] if b.get("type") == "text")
        except (KeyError, ValueError, TypeError) as e:
            raise ProviderError("unparseable provider envelope") from e
