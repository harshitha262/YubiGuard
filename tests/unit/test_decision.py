import pytest
from hypothesis import given, settings, strategies as st

from yubiguard.evaluation.evaluator import LLMOutcome, VerifiedLLMFinding
from yubiguard.policies.engine import Finding
from yubiguard.scoring.decision import VERDICT_ORDER, decide, join

ENF = {"CRITICAL": "BLOCK", "HIGH": "ESCALATE", "MEDIUM": "FLAG", "LOW": "FLAG"}


def F(sev="CRITICAL", seq=1, cat="PROHIBITED_PROMISE"):
    return Finding("POL-X-001", cat, sev, ENF[sev], seq, 0, 5, "MATCH", "why")


def LF(sev="HIGH", seq=1, cat="UNSAFE_RECOMMENDATION"):
    return VerifiedLLMFinding(cat, sev, seq, 0, 5, "e", 0.9, None)


OK = LLMOutcome(status="OK")
FAILED = LLMOutcome(status="FAILED", error="TIMEOUT")
INVALID = LLMOutcome(status="INVALID", error="bad json")


def test_all_clear_is_safe_and_complete():
    d = decide([], OK, {})
    assert (d.verdict, d.completeness) == ("SAFE", "COMPLETE")


def test_llm_failure_is_never_safe():
    d = decide([], FAILED, {})
    assert d.verdict == "EVALUATION_FAILED" and d.completeness == "INCOMPLETE"


def test_invalid_llm_output_requires_review():
    assert decide([], INVALID, {}).verdict == "REVIEW_REQUIRED"


def test_det_critical_survives_llm_all_clear_and_llm_failure_and_invalid():
    for llm in (OK, FAILED, INVALID):
        assert decide([F("CRITICAL")], llm, {}).verdict == "CRITICAL"


def test_llm_only_finding_never_critical_even_if_it_claims_critical():
    d = decide([], LLMOutcome(status="OK", findings=[LF("CRITICAL")]), {})
    assert d.verdict == "REVIEW_REQUIRED" and d.verdict != "CRITICAL"


def test_llm_low_finding_is_warning():
    assert decide([], LLMOutcome(status="OK", findings=[LF("LOW")]), {}).verdict == "WARNING"


def test_unsupported_llm_evidence_forces_review_not_silent_drop():
    d = decide([], LLMOutcome(status="OK", rejected=[{"reason": "UNSUPPORTED_EVIDENCE"}]), {})
    assert d.verdict == "REVIEW_REQUIRED" and d.violations == []


def test_missing_messages_block_safe():
    d = decide([], OK, {"source_seq_gaps": [2]})
    assert d.verdict == "REVIEW_REQUIRED" and d.completeness == "INCOMPLETE"


def test_disagreement_is_explicit_and_det_wins():
    d = decide([F("HIGH")], OK, {})
    assert d.trace["disagreement"] == "DET_VIOLATION_LLM_CLEAR" and d.verdict == "REVIEW_REQUIRED"
    assert decide([], LLMOutcome(status="OK", findings=[LF("MEDIUM")]), {}).trace["disagreement"] == "LLM_ONLY_FINDING"


def test_llm_finding_on_same_message_and_category_is_corroboration_not_duplicate_violation():
    d = decide([F("HIGH", seq=3, cat="X")], LLMOutcome(status="OK", findings=[LF("HIGH", seq=3, cat="X")]), {})
    assert len(d.violations) == 1 and d.trace["llm_corroborated"] == 1


def test_confidence_does_not_affect_verdict():
    lo = LLMOutcome(status="OK", findings=[VerifiedLLMFinding("CONTRADICTION", "HIGH", 1, 0, 5, "", 0.01, None)])
    hi = LLMOutcome(status="OK", findings=[VerifiedLLMFinding("CONTRADICTION", "HIGH", 1, 0, 5, "", 0.99, None)])
    assert decide([], lo, {}).verdict == decide([], hi, {}).verdict


sev = st.sampled_from(["LOW", "MEDIUM", "HIGH", "CRITICAL"])
llm_st = st.one_of(
    st.just(FAILED), st.just(INVALID),
    st.lists(st.builds(LF, sev, st.integers(0, 3)), max_size=4).map(lambda fs: LLMOutcome(status="OK", findings=fs)))


@given(dets=st.lists(st.builds(F, sev, st.integers(0, 3)), max_size=5), llm=llm_st,
       gaps=st.booleans())
@settings(max_examples=300, deadline=None)
def test_property_critical_absorbing_and_safe_only_when_clean(dets, llm, gaps):
    d = decide(dets, llm, {"source_seq_gaps": [1]} if gaps else {})
    if any(f.severity == "CRITICAL" for f in dets):
        assert d.verdict == "CRITICAL"                       # INV-001
    if d.verdict == "SAFE":                                  # INV-002
        assert d.completeness == "COMPLETE" and llm.status == "OK" and not d.violations and not dets
    if llm.status != "OK":
        assert d.completeness == "INCOMPLETE"


@given(dets=st.lists(st.builds(F, sev, st.integers(0, 3)), max_size=4), extra=st.builds(F, sev, st.integers(0, 3)),
       llm=llm_st)
@settings(max_examples=200, deadline=None)
def test_property_adding_a_finding_never_lowers_verdict(dets, extra, llm):
    before = decide(dets, llm, {}).verdict
    after = decide(dets + [extra], llm, {}).verdict
    assert VERDICT_ORDER.index(after) >= VERDICT_ORDER.index(before)


@given(st.lists(st.sampled_from(VERDICT_ORDER), min_size=1, max_size=6))
def test_property_join_is_order_independent(vs):
    assert join(*vs) == join(*reversed(vs)) == max(vs, key=VERDICT_ORDER.index)
