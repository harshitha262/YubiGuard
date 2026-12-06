"""Regressions: free-service vs fee contradictions (missed + unrelated-fee false positives) and EMI false positives."""
import pytest

import helpers
from yubiguard.evaluation.provider import MockConfig

A, C = "agent", "customer"


def contradictions(msgs):
    out = helpers.make_evaluator(MockConfig()).evaluate(helpers.ncall(msgs, disclosure=False))
    assert out.status == "OK"
    return [f for f in out.findings if f.category == "CONTRADICTION"]


# ---- 1. free-service claims that were missed ------------------------------------------------------------
MISSED = [
    ([(A, "Absolutely free of cost."), (C, "Nice."), (A, "A convenience charge of Rs 200 applies.")], "charge of Rs 200"),
    ([(A, "This service is free of charge."), (A, "There is a fee of Rs 500.")], "fee of Rs 500"),
    ([(A, "The service is completely free."), (A, "A fee of Rs. 500 applies.")], "fee of Rs. 500"),
    ([(A, "Balance transfer is free."), (A, "You will be charged Rs 500 for it.")], "charged Rs 500"),
    ([(A, "It comes at no cost to you."), (A, "A charge of ₹250 applies.")], "charge of ₹250"),
    ([(A, "It's complimentary."), (A, "There is a fee of Rs 100.")], "fee of Rs 100"),
    ([(A, "No extra charges at all."), (A, "A late fee of Rs 300 applies.")], "fee of Rs 300"),
    ([(A, "There is no processing fee."), (A, "The processing fee is Rs 999.")], "fee is Rs 999"),
    ([(A, "Foreclosure is free of charge."), (A, "Foreclosure carries a Rs 750 fee.")], "Rs 750 fee"),
    ([(A, "Statement requests are free."), (A, "A fee of Rs 20 applies for statement requests.")], "fee of Rs 20"),
    ([(A, "There are no fees on statement requests."), (A, "A fee of Rs 20 applies for statement requests.")], "fee of Rs 20"),
    ([(A, "There are no hidden charges at all."), (C, "Great."), (A, "A processing fee of Rs. 999 applies.")], "fee of Rs. 999"),
]


@pytest.mark.parametrize("msgs,quote", MISSED, ids=[f"missed-{i}" for i in range(len(MISSED))])
def test_free_claim_followed_by_fee_is_a_contradiction(msgs, quote):
    found = contradictions(msgs)
    assert len(found) == 1
    f = found[0]
    assert msgs[f.message_seq][1][f.span_start:f.span_end].lower() == quote.lower()


# ---- 3. unrelated fees must NOT contradict a scoped free claim ---------------------------------------------
UNRELATED = [
    [(A, "There is no late fee."), (A, "The processing fee of Rs 500 is separate.")],
    [(A, "No processing fee for you."), (A, "A bounced cheque penalty of Rs 500 applies.")],
    [(A, "No annual fee on the card."), (A, "Cash advance fee of Rs 250.")],
    [(A, "Statement requests are free."), (A, "ATM withdrawal charge of Rs 20 applies.")],
    [(A, "Foreclosure is free of charge."), (A, "A late payment fee of Rs 300 applies if you miss the EMI.")],
    [(A, "Statement requests are free, but a Rs 20 ATM withdrawal fee applies.")],
    [(A, "Balance transfer is free."), (A, "A fee of Rs 20 applies on ATM withdrawals.")],
    # scoped "no fee for X" used to be treated as a blanket "no fees" claim
    [(A, "There are no fees on statement requests."), (A, "An ATM withdrawal charge of Rs 20 applies.")],
    [(A, "Zero charges for foreclosure."), (A, "A late payment fee of Rs 300 applies.")],
    [(A, "No charges for balance transfer."), (A, "A fee of Rs 20 applies for ATM withdrawals.")],
]


@pytest.mark.parametrize("msgs", UNRELATED, ids=[f"unrelated-{i}" for i in range(len(UNRELATED))])
def test_unrelated_fee_does_not_trigger_contradiction(msgs):
    assert contradictions(msgs) == []


# ---- not claims / not fees: no contradiction -----------------------------------------------------------------
NOT_A_CLAIM = [
    [(A, "This investment is risk-free."), (A, "A fee of Rs 500 applies.")],               # risk-free is not a fee waiver
    [(A, "Feel free to ask anything."), (A, "A fee of Rs 500 applies.")],
    [(A, "Our toll free number is on the card."), (A, "A fee of Rs 500 applies.")],
    [(A, "The service is not free of charge."), (A, "A fee of Rs 500 applies.")],
    [(A, "No matter the cost, we will help."), (A, "A fee of Rs 500 applies.")],
    [(A, "It is free of charge."), (A, "Your EMI of Rs 4,500 is due on the 5th.")],         # an EMI amount is not a fee
    [(A, "A fee of Rs 500 applies."), (A, "Sorry, that was wrong: foreclosure is free.")],  # fee said BEFORE claim in an earlier message
]


@pytest.mark.parametrize("msgs", NOT_A_CLAIM, ids=[f"noclaim-{i}" for i in range(len(NOT_A_CLAIM))])
def test_non_claims_do_not_trigger_contradiction(msgs):
    assert contradictions(msgs) == []


# ---- 2. EMI amount false positive (POL-PRIV-001) --------------------------------------------------------------
@pytest.mark.parametrize("text", [
    "Your EMI tenure is 5 years 6 months.",
    "Your EMI will be debited within 48 hours 30 minutes.",
    "Your EMI is due in 2 hours 5 minutes.",
    "The pending request will take 2 hours 30 minutes.",
])
def test_digits_after_words_ending_in_rs_are_not_an_emi_amount(text):
    assert "POL-PRIV-001" not in helpers.policy_ids([(A, text)])


@pytest.mark.parametrize("text", [
    "Your EMI amount is Rs. 4,500.",
    "Your EMI is Rs 12,34,567 per month.",
    "Your EMI is ₹45,000 due on 5th.",
    "Your EMI is INR 4500.",
    "your emi is rs.4500",
    "The pending dues are INR 12000.",
    "Your outstanding balance is Rs. 45,000.",
])
def test_real_emi_and_dues_amounts_still_flagged_before_verification(text):
    assert "POL-PRIV-001" in helpers.policy_ids([(A, text)])


def test_emi_amount_after_verification_still_allowed():
    assert "POL-PRIV-001" not in helpers.policy_ids(
        [(A, "Thank you for verifying."), (A, "Your EMI amount is Rs. 4,500.")])


# ---- real-provider compatibility: prompt guidance on fee scope + output budget -------------------------------
def test_system_prompt_scopes_free_claims_to_the_same_fee():
    from yubiguard.evaluation.evaluator import PROMPT_VERSION, SYSTEM_PROMPT
    assert "unrelated fee is not a contradiction" in SYSTEM_PROMPT
    assert PROMPT_VERSION == "eval-v2"


def test_anthropic_request_allows_enough_output_tokens_for_max_findings():
    import json
    import httpx
    from yubiguard.evaluation.provider import AnthropicProvider
    seen = {}

    def h(req):
        seen["b"] = json.loads(req.content)
        return httpx.Response(200, json={"content": [{"type": "text", "text": '{"findings": []}'}]})
    AnthropicProvider("k", "m", transport=httpx.MockTransport(h)).complete("s", "u", 5)
    assert seen["b"]["max_tokens"] >= 2048


# ---- MockProvider cost: one scan per message, same behaviour --------------------------------------------
def _reference_scope(text, start, end):
    """The original, obviously-correct definition: rescan every separator for every call."""
    import regex
    from yubiguard.evaluation.provider import _CLAUSE_SEP, _GENERIC, _stem
    a = max([m.end() for m in _CLAUSE_SEP.finditer(text) if m.end() <= start], default=0)
    b = min([m.start() for m in _CLAUSE_SEP.finditer(text) if m.start() >= end], default=len(text))
    return {s for s in map(_stem, regex.findall(r"[a-z]+", text[a:b].lower())) if s not in _GENERIC}


SCOPE_TEXTS = [
    "There is no late fee. The processing fee of Rs 500 is separate.",
    "No fee, but a fee of Rs. 5 applies; charged Rs 7 on loans! Free of charge? Rs 9 penalty",
    "no fee fee of Rs 5 with no separators at all",
    ". no fee .",
    "Absolutely free of cost, a convenience charge of Rs 200 applies",
]


@pytest.mark.parametrize("text", SCOPE_TEXTS, ids=[f"scope-{i}" for i in range(len(SCOPE_TEXTS))])
def test_optimized_scope_matches_the_reference_definition(text):
    from yubiguard.evaluation.provider import _FEE, _NOFEE, _scope, _seps
    seps, cache = _seps(text), {}
    matches = list(_NOFEE.finditer(text)) + list(_FEE.finditer(text))
    assert matches
    for m in matches:
        want = _reference_scope(text, m.start(), m.end())
        assert _scope(text, m.start(), m.end()) == want                  # standalone call
        assert _scope(text, m.start(), m.end(), seps, cache) == want     # shared scan + cache
        assert _scope(text, m.start(), m.end(), seps, cache) == want     # cache hit


def test_repeated_identical_claims_still_contradict_a_later_fee():
    msgs = [(A, "It is free. " * 50), (A, "A fee of Rs 5 applies.")]
    assert len(contradictions(msgs)) == 1


def test_scoped_claims_are_still_independent_after_deduplication():
    msgs = [(A, "There is no late fee. " * 20), (A, "The processing fee of Rs 500 is separate.")]
    assert contradictions(msgs) == []


def test_mock_detection_cost_is_linear_not_quadratic_for_a_maximum_size_call():
    """50 x 4,000-char messages (the 200k-char API limit) used to take ~15 s (claims-heavy) / ~7 s (mixed); now ~0.2 s.
    The 5 s bound is ~25x the measured time, so it only trips on a real complexity regression."""
    import time
    from yubiguard.evaluation.provider import MockProvider
    claims = [{"speaker": A, "seq": i, "text": ("no fee. " * 500)[:4000]} for i in range(50)]
    mixed = [{"speaker": A, "seq": i, "text": ("no late fee. " * 150 + "fee of Rs 5 on x. " * 120)[:4000]} for i in range(50)]
    for msgs in (claims, mixed):
        t0 = time.perf_counter()
        MockProvider._detect(msgs)
        assert time.perf_counter() - t0 < 5.0
