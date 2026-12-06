"""Pure invariant checker. Used pre-commit by workers and post-hoc by the verify endpoint/tests.

Input shapes are plain dicts so the same function validates in-memory drafts and persisted rows."""
import hashlib

CATALOGUE = {
    "INV-001": "A deterministic CRITICAL violation forces verdict CRITICAL (cannot be downgraded).",
    "INV-002": "SAFE implies a COMPLETE evaluation with LLM status OK and zero violations.",
    "INV-003": "Every violation references >=1 valid evidence span whose hash matches the stored text.",
    "INV-005": "Every audit records the exact policy version.",
    "INV-006": "Invalid or failed LLM output can never yield SAFE/WARNING-only verdicts.",
    "INV-016": "CRITICAL verdict requires a deterministic BLOCK violation (LLM is never sole authority).",
}


class InvariantViolation(RuntimeError):
    def __init__(self, breaches: list[str]):
        super().__init__("; ".join(breaches))
        self.breaches = breaches


def span_hash(text: str, start: int, end: int) -> str:
    return hashlib.sha256(text[start:end].encode()).hexdigest()


def check_audit(audit: dict, violations: list[dict], messages: dict[int, str]) -> list[str]:
    b: list[str] = []
    verdict = audit["verdict"]
    det_crit = any(v["method"] == "DETERMINISTIC" and v["severity"] == "CRITICAL" for v in violations)
    det_block = any(v["method"] == "DETERMINISTIC" and v.get("enforcement") == "BLOCK" for v in violations)
    if det_crit and verdict != "CRITICAL":
        b.append(f"INV-001 deterministic CRITICAL violation but verdict={verdict}")
    if verdict == "SAFE":
        if audit["completeness"] != "COMPLETE":
            b.append("INV-002 SAFE with INCOMPLETE evaluation")
        if audit["llm_status"] != "OK":
            b.append(f"INV-002 SAFE with llm_status={audit['llm_status']}")
        if violations:
            b.append("INV-002 SAFE with violations present")
    if audit["completeness"] == "INCOMPLETE" and verdict == "SAFE":
        b.append("INV-002 INCOMPLETE reported as SAFE")
    if not audit.get("policy_version"):
        b.append("INV-005 missing policy_version")
    if audit["llm_status"] == "INVALID" and verdict not in ("REVIEW_REQUIRED", "CRITICAL"):
        b.append(f"INV-006 invalid LLM output yielded verdict={verdict}")
    if audit["llm_status"] == "FAILED" and verdict not in ("EVALUATION_FAILED", "REVIEW_REQUIRED", "CRITICAL"):
        b.append(f"INV-006 failed LLM evaluation yielded verdict={verdict}")
    if verdict == "CRITICAL" and not det_block:
        b.append("INV-016 CRITICAL verdict without deterministic BLOCK violation")
    for i, v in enumerate(violations):
        ev = v.get("evidence") or []
        if not ev:
            b.append(f"INV-003 violation[{i}] {v['policy_id']} has no evidence")
        for e in ev:
            text = messages.get(e["message_seq"])
            if text is None:
                b.append(f"INV-003 violation[{i}] evidence references missing message {e['message_seq']}")
                continue
            if not (0 <= e["span_start"] < e["span_end"] <= len(text)):
                b.append(f"INV-003 violation[{i}] evidence span out of range")
            elif e.get("snippet_sha256") != span_hash(text, e["span_start"], e["span_end"]):
                b.append(f"INV-003 violation[{i}] evidence hash mismatch")
    return b


def assert_audit(audit, violations, messages):
    breaches = check_audit(audit, violations, messages)
    if breaches:
        raise InvariantViolation(breaches)
