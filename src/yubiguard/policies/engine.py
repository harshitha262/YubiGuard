"""Deterministic policy engine. Pure, side-effect free, bounded work, regex timeouts."""
from dataclasses import dataclass
from typing import Optional

import regex

from yubiguard.normalization.normalizer import NMessage, NormalizedCall
from yubiguard.normalization.redaction import digits_of, luhn_ok, verhoeff_ok
from yubiguard.policies.models import Policy, PolicySet

REGEX_TIMEOUT = 0.25
MAX_FINDINGS_PER_POLICY = 5
_FLAGS = regex.IGNORECASE | regex.UNICODE
_BOUNDARY = regex.compile(r"[.!?;:]|\bbut\b|\bhowever\b|\balthough\b|\bthough\b", regex.IGNORECASE)


class EngineError(RuntimeError):
    pass


@dataclass(frozen=True)
class Finding:
    policy_id: str
    category: str
    severity: str
    enforcement: str
    message_seq: int
    span_start: int
    span_end: int
    kind: str                # MATCH | ABSENCE
    explanation: str
    method: str = "DETERMINISTIC"


def _compile(pats):
    return [regex.compile(p, _FLAGS) for p in pats]


def _clause_before(text: str, start: int) -> str:
    """Text between the last clause boundary and `start` (negation scope), at most 60 chars."""
    seg = text[max(0, start - 60):start]
    last = None
    for m in _BOUNDARY.finditer(seg, timeout=REGEX_TIMEOUT):
        last = m
    return seg[last.end():] if last else seg


def _valid(validator: Optional[str], raw: str) -> bool:
    digits = digits_of(raw)
    if validator == "luhn":
        return luhn_ok(digits)
    if validator == "aadhaar":
        return len(digits) == 12 and digits[0] in "23456789" and verhoeff_ok(digits)
    return True


class _Compiled:
    def __init__(self, p: Policy):
        r = p.rule
        self.policy = p
        self.patterns = _compile(r.patterns)
        self.unless = _compile(r.unless_patterns)
        self.unless_match = _compile(r.unless_match_patterns)
        self.verify = _compile(r.verification_patterns)
        self.trigger = _compile(r.trigger_patterns)
        self.disclosure = _compile(r.disclosure_patterns)


class PolicyEngine:
    def __init__(self, policy_set: PolicySet):
        self.policy_set = policy_set
        self._compiled = [_Compiled(p) for p in policy_set.policies]

    @property
    def version(self) -> str:
        return self.policy_set.version

    def detect(self, call: NormalizedCall) -> list[Finding]:
        findings: list[Finding] = []
        try:
            for c in self._compiled:
                found = self._run(c, call.messages)
                findings.extend(found[:MAX_FINDINGS_PER_POLICY])
        except TimeoutError as e:
            raise EngineError("regex timeout while evaluating policies") from e
        return findings

    # -- rule interpreters ---------------------------------------------------------------
    def _run(self, c: _Compiled, msgs: list[NMessage]) -> list[Finding]:
        kind = c.policy.rule.kind
        if kind == "agent_pattern":
            return self._pattern(c, msgs, verification=False)
        if kind == "sensitive_data":
            return self._pattern(c, msgs, verification=c.policy.rule.requires_verification)
        return self._disclosure(c, msgs)

    def _mk(self, p: Policy, m: NMessage, s: int, e: int, kind: str, why: str) -> Finding:
        return Finding(p.id, p.category, p.severity, p.enforcement, m.seq, s, e, kind, why)

    def _pattern(self, c: _Compiled, msgs, verification: bool) -> list[Finding]:
        p, r, out = c.policy, c.policy.rule, []
        verified = False
        for m in msgs:
            if m.speaker == "agent" and verification and any(v.search(m.text, timeout=REGEX_TIMEOUT) for v in c.verify):
                verified = True  # applies to LATER matches; same-message ordering handled below
                verified_here = True
            else:
                verified_here = False
            if m.speaker not in r.speakers:
                continue
            for pat in c.patterns:
                for mt in pat.finditer(m.text, timeout=REGEX_TIMEOUT, overlapped=True):
                    if not _valid(r.validator, mt.group(0)):
                        continue
                    clause = _clause_before(m.text, mt.start())
                    if any(u.search(clause, timeout=REGEX_TIMEOUT) for u in c.unless):
                        continue
                    if any(u.search(mt.group(0), timeout=REGEX_TIMEOUT) for u in c.unless_match):
                        continue
                    if verification and (verified or verified_here):
                        continue
                    why = f"{p.description} (rule {r.kind})"
                    out.append(self._mk(p, m, mt.start(), mt.end(), "MATCH", why))
        return _dedupe(out)

    def _disclosure(self, c: _Compiled, msgs) -> list[Finding]:
        p, r = c.policy, c.policy.rule
        agent_msgs = [m for m in msgs if m.speaker == "agent"]
        if not agent_msgs:
            return []
        scope = agent_msgs[: r.within_first_agent_messages] if r.within_first_agent_messages else agent_msgs
        disclosed = any(d.search(m.text, timeout=REGEX_TIMEOUT) for m in scope for d in c.disclosure)
        if disclosed:
            return []
        if not c.trigger:  # always-required disclosure -> absence evidence on first agent message
            m = agent_msgs[0]
            return [self._mk(p, m, 0, min(len(m.text), 80), "ABSENCE", f"{p.description} (required disclosure absent)")]
        for m in agent_msgs:
            for t in c.trigger:
                mt = t.search(m.text, timeout=REGEX_TIMEOUT)
                if mt:
                    return [self._mk(p, m, mt.start(), mt.end(), "MATCH", f"{p.description} (required disclosure absent)")]
        return []

    # -- policy CI gate ----------------------------------------------------------------
    def self_test(self) -> list[str]:
        """Run every policy's embedded test cases through the engine; return failures."""
        failures = []
        for c in self._compiled:
            p = c.policy
            for i, tc in enumerate(p.test_cases):
                msgs = [NMessage(k, spk, txt, None) for k, (spk, txt) in enumerate(tc.messages)]
                got = any(f.policy_id == p.id for f in self._run(c, msgs))
                if got != tc.expect_violation:
                    failures.append(f"{p.id} test_case[{i}] expected violation={tc.expect_violation} got={got}")
        return failures


def _dedupe(fs: list[Finding]) -> list[Finding]:
    seen, out = set(), []
    for f in fs:
        k = (f.policy_id, f.message_seq, f.span_start, f.span_end)
        if k not in seen:
            seen.add(k)
            out.append(f)
    return out
