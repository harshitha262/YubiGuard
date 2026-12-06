from datetime import timedelta

import pytest
from pydantic import ValidationError

from helpers import now, payload
from yubiguard.ingestion.models import CallIn
from yubiguard.normalization.normalizer import NormalizationError, normalize, payload_hash, sanitize_text
from yubiguard.normalization.redaction import redact


def mk(msgs):
    return CallIn.model_validate({"external_call_id": "c1", "started_at": (now() - timedelta(minutes=1)).isoformat(),
                                  "messages": msgs})


def test_sanitize_strips_zero_width_nul_and_normalises():
    assert sanitize_text("ab\u200bc\x00d \uff21") == "abcd A"


def test_orders_by_seq_and_flags_reorder():
    c = normalize(mk([{"seq": 1, "speaker": "agent", "text": "second"}, {"seq": 0, "speaker": "customer", "text": "first"}]))
    assert [m.text for m in c.messages] == ["first", "second"] and c.quality["reordered"] is True


def test_seq_gap_detected_as_missing_message():
    c = normalize(mk([{"seq": 0, "speaker": "agent", "text": "a"}, {"seq": 3, "speaker": "agent", "text": "b"}]))
    assert c.quality["source_seq_gaps"] == [1, 2]


def test_identical_duplicate_dropped_conflicting_duplicate_rejected():
    c = normalize(mk([{"seq": 0, "speaker": "agent", "text": "a"}, {"seq": 0, "speaker": "agent", "text": "a"}]))
    assert len(c.messages) == 1 and c.quality["duplicate_messages_dropped"] == 1
    with pytest.raises(NormalizationError):
        normalize(mk([{"seq": 0, "speaker": "agent", "text": "a"}, {"seq": 0, "speaker": "agent", "text": "different"}]))


def test_message_empty_after_sanitisation_rejected():
    with pytest.raises(NormalizationError):
        normalize(mk([{"speaker": "agent", "text": "\u200b\u200b"}]))


@pytest.mark.parametrize("bad", [
    {"external_call_id": "has space", "started_at": "2026-01-01T00:00:00+00:00", "messages": [{"speaker": "agent", "text": "x"}]},
    {"external_call_id": "ok", "started_at": "2026-01-01T00:00:00", "messages": [{"speaker": "agent", "text": "x"}]},
    {"external_call_id": "ok", "started_at": "2999-01-01T00:00:00+00:00", "messages": [{"speaker": "agent", "text": "x"}]},
    {"external_call_id": "ok", "started_at": "2026-01-01T00:00:00+00:00", "messages": []},
    {"external_call_id": "ok", "started_at": "2026-01-01T00:00:00+00:00", "messages": [{"speaker": "customer", "text": "x"}]},
    {"external_call_id": "ok", "started_at": "2026-01-01T00:00:00+00:00", "messages": [{"speaker": "robot", "text": "x"}]},
    {"external_call_id": "ok", "started_at": "2026-01-01T00:00:00+00:00", "messages": [{"speaker": "agent", "text": "x" * 4001}]},
    {"external_call_id": "ok", "started_at": "2026-01-01T00:00:00+00:00", "messages": [{"speaker": "agent", "text": "x", "extra": 1}]},
])
def test_invalid_payloads_rejected(bad):
    with pytest.raises(ValidationError):
        CallIn.model_validate(bad)


def test_future_and_pre_start_message_timestamps_rejected():
    p = payload([("customer", "hi")])
    p["messages"][1]["timestamp"] = (now() + timedelta(hours=1)).isoformat()
    with pytest.raises(ValidationError):
        CallIn.model_validate(p)


def test_payload_hash_stable_across_timezone_representation():
    a = CallIn.model_validate({"external_call_id": "c", "started_at": "2026-05-01T10:00:00+00:00",
                               "messages": [{"speaker": "agent", "text": "x"}]})
    b = CallIn.model_validate({"external_call_id": "c", "started_at": "2026-05-01T15:30:00+05:30",
                               "messages": [{"speaker": "agent", "text": "x"}]})
    assert payload_hash(a) == payload_hash(b)


def test_redaction_masks_pii_but_keeps_last4_of_card():
    t = redact("Card 4111 1111 1111 1111, PAN ABCDE1234F, mail a.b@x.com, ph 9876543210, OTP is 482913, aadhaar 2345 6789 0123")
    for leaked in ("4111 1111 1111", "ABCDE1234F", "a.b@x.com", "9876543210", "482913", "6789 0123"):
        assert leaked not in t
    assert "****1111" in t
