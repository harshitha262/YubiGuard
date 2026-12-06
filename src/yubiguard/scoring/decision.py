"""Decision engine: a monotone join-semilattice over verdicts. Nothing an LLM returns can lower a verdict."""
from dataclasses import dataclass, field
from typing import Optional

from yubiguard.evaluation.evaluator import LLMOutcome
from yubiguard.policies.engine import Finding
from yubiguard.policies.models import SEVERITY_RANK

# total order: higher absorbs lower
VERDICT_ORDER = ["SAFE", "WARNING", "EVALUATION_FAILED", "REVIEW_REQUIRED", "CRITICAL"]
_RANK = {v: i for i, v in enumerate(VERDICT_ORDER)}


def join(*verdicts: str) -> str:
    return max(verdicts, key=_RANK.__getitem__, default="SAFE")


@dataclass
class EvidenceDraft:
    message_seq: int
    span_start: int
    span_end: int
    kind: str                      # MATCH | ABSENCE | QUOTE


@dataclass
class ViolationDraft:
    policy_id: str
    category: str
    severity: str
    method: str                    # DETERMINISTIC | LLM
    status: str                    # CONFIRMED | REVIEW | FLAGGED
    enforcement: str
    explanation: str
    evidence: list[EvidenceDraft]
    evidence_quality: str
    model_confidence: Optional[float] = None


@dataclass
class Decision:
    verdict: str
    completeness: str              # COMPLETE | INCOMPLETE
    max_severity: str
    violations: list[ViolationDraft]
    llm_status: str
    trace: dict = field(default_factory=dict)


_ENF_TO_VERDICT = {"BLOCK": "CRITICAL", "ESCALATE": "REVIEW_REQUIRED", "FLAG": "WARNING"}


def decide(findings: list[Finding], llm: LLMOutcome, quality: dict) -> Decision:
    violations: list[ViolationDraft] = []
    rules: list[str] = []

    # 1) deterministic component (authority)
    det = "SAFE"
    for f in findings:
        det = join(det, _ENF_TO_VERDICT[f.enforcement])
        violations.append(ViolationDraft(
            f.policy_id, f.category, f.severity, "DETERMINISTIC", "CONFIRMED", f.enforcement, f.explanation,
            [EvidenceDraft(f.message_seq, f.span_start, f.span_end, f.kind)],
            "EXACT_MATCH" if f.kind == "MATCH" else "ABSENCE"))
    if det != "SAFE":
        rules.append(f"R1:deterministic_component={det}")

    # 2) LLM component (advisory: can raise, never lower)
    corroborated = 0
    if llm.status == "OK":
        comp = "SAFE"
        det_keys = {(f.message_seq, f.category) for f in findings}
        for lf in llm.findings:
            if (lf.message_seq, lf.category) in det_keys:
                corroborated += 1
                continue
            high = SEVERITY_RANK[lf.severity] >= SEVERITY_RANK["HIGH"]
            comp = join(comp, "REVIEW_REQUIRED" if high else "WARNING")
            violations.append(ViolationDraft(
                lf.policy_id or f"LLM-{lf.category}", lf.category, lf.severity, "LLM",
                "REVIEW" if high else "FLAGGED", "ESCALATE" if high else "FLAG", lf.explanation or "LLM contextual finding",
                [EvidenceDraft(lf.message_seq, lf.span_start, lf.span_end, "QUOTE")], "QUOTE_VERIFIED",
                lf.confidence))
        if llm.rejected:
            comp = join(comp, "REVIEW_REQUIRED")      # unsupported claims: never silently dropped
            rules.append("R3:llm_unsupported_findings->REVIEW_REQUIRED")
    elif llm.status == "INVALID":
        comp = "REVIEW_REQUIRED"
        rules.append("R4:llm_invalid_output->REVIEW_REQUIRED")
    else:
        comp = "EVALUATION_FAILED"
        rules.append(f"R5:llm_unavailable({llm.error})->EVALUATION_FAILED")

    # 3) transcript quality component (missing messages => cannot certify)
    qual = "REVIEW_REQUIRED" if quality.get("source_seq_gaps") else "SAFE"
    if qual != "SAFE":
        rules.append("R6:transcript_gaps->REVIEW_REQUIRED")

    verdict = join(det, comp, qual)
    complete = llm.status == "OK" and qual == "SAFE"
    completeness = "COMPLETE" if complete else "INCOMPLETE"
    if verdict == "SAFE":
        rules.append("R7:all_components_safe_and_complete->SAFE")
    max_sev = max((v.severity for v in violations), key=SEVERITY_RANK.__getitem__, default="NONE")

    disagreement = None
    if findings and llm.status == "OK" and not llm.findings:
        disagreement = "DET_VIOLATION_LLM_CLEAR"       # det wins; recorded for review
    elif not findings and llm.status == "OK" and llm.findings:
        disagreement = "LLM_ONLY_FINDING"
    trace = {"components": {"deterministic": det, "llm": comp, "quality": qual}, "rules": rules,
             "disagreement": disagreement, "llm_status": llm.status, "llm_error": llm.error,
             "llm_tries": llm.tries, "llm_corroborated": corroborated,
             "llm_rejected": llm.rejected, "transcript_quality": quality}
    return Decision(verdict, completeness, max_sev, violations, llm.status, trace)
