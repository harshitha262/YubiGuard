"""Policy definition schema. Policies are DATA (versioned JSON), interpreted by the engine."""
import hashlib
import json
import re
from typing import Literal, Optional

import regex
from pydantic import BaseModel, Field, field_validator, model_validator

Severity = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
Enforcement = Literal["BLOCK", "ESCALATE", "FLAG"]
RuleKind = Literal["agent_pattern", "sensitive_data", "required_disclosure"]
Validator = Literal["luhn", "aadhaar"]

SEVERITY_RANK = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}
_NESTED_QUANT = re.compile(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)[+*{]")
MAX_PATTERN_LEN = 400
MAX_PATTERNS = 30


def _check_patterns(pats: list[str]) -> list[str]:
    if len(pats) > MAX_PATTERNS:
        raise ValueError(f"too many patterns (max {MAX_PATTERNS})")
    for p in pats:
        if len(p) > MAX_PATTERN_LEN:
            raise ValueError("pattern too long")
        if _NESTED_QUANT.search(p):
            raise ValueError(f"pattern rejected (nested quantifier, ReDoS risk): {p[:60]}")
        try:
            regex.compile(p, regex.IGNORECASE)
        except regex.error as e:  # pragma: no cover - message varies
            raise ValueError(f"invalid regex: {e}") from e
    return pats


class Rule(BaseModel):
    kind: RuleKind
    speakers: list[Literal["agent", "customer"]] = ["agent"]
    patterns: list[str] = []
    # negation guards: tested against the clause immediately BEFORE a match; author anchors with $
    unless_patterns: list[str] = []
    # negation guards tested against the MATCHED text itself (e.g. "returns are not guaranteed")
    unless_match_patterns: list[str] = []
    validator: Optional[Validator] = None
    requires_verification: bool = False
    verification_patterns: list[str] = []
    # required_disclosure
    trigger_patterns: list[str] = []
    disclosure_patterns: list[str] = []
    within_first_agent_messages: Optional[int] = Field(default=None, ge=1, le=50)

    @field_validator("patterns", "unless_patterns", "unless_match_patterns", "verification_patterns", "trigger_patterns",
                     "disclosure_patterns")
    @classmethod
    def _pats(cls, v):
        return _check_patterns(v)

    @model_validator(mode="after")
    def _shape(self):
        if self.kind in ("agent_pattern", "sensitive_data") and not self.patterns:
            raise ValueError(f"{self.kind} requires patterns")
        if self.kind == "required_disclosure" and not self.disclosure_patterns:
            raise ValueError("required_disclosure requires disclosure_patterns")
        if self.requires_verification and not self.verification_patterns:
            raise ValueError("requires_verification needs verification_patterns")
        return self


class PolicyTestCase(BaseModel):
    messages: list[tuple[Literal["agent", "customer"], str]]
    expect_violation: bool


class Policy(BaseModel):
    id: str = Field(pattern=r"^POL-[A-Z]{2,6}-\d{3}$")
    description: str = Field(min_length=5, max_length=300)
    category: str = Field(pattern=r"^[A-Z_]{3,30}$")
    severity: Severity
    enforcement: Enforcement
    evidence_requirement: str = "matched span in the offending message"
    rule: Rule
    test_cases: list[PolicyTestCase] = Field(min_length=2)

    @model_validator(mode="after")
    def _consistency(self):
        # INV-001 foundation: a CRITICAL severity can only be enforced as BLOCK.
        if self.severity == "CRITICAL" and self.enforcement != "BLOCK":
            raise ValueError("CRITICAL severity requires BLOCK enforcement")
        if self.enforcement == "BLOCK" and self.severity != "CRITICAL":
            raise ValueError("BLOCK enforcement requires CRITICAL severity")
        if not any(t.expect_violation for t in self.test_cases) or all(t.expect_violation for t in self.test_cases):
            raise ValueError("test_cases need at least one positive and one negative example")
        return self


class PolicySet(BaseModel):
    version: str = Field(pattern=r"^[A-Za-z0-9._-]{1,40}$")
    policies: list[Policy] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def _unique_ids(self):
        ids = [p.id for p in self.policies]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate policy ids")
        return self

    def canonical_json(self) -> str:
        return json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))

    def checksum(self) -> str:
        return hashlib.sha256(self.canonical_json().encode()).hexdigest()
