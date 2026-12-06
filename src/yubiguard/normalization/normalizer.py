"""Normalization: sanitise, order, de-duplicate and quality-check a transcript.

Stored text is NFKC-normalised with control/zero-width characters removed. All evidence spans
refer to this stored text, so spans are always verifiable against the database."""
import hashlib
import json
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from yubiguard.ingestion.models import CallIn

_STRIP = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad\u202a\u202b\u202c\u202d\u202e"), None)
_QUOTES = {ord("\u2018"): "'", ord("\u2019"): "'", ord("\u201c"): '"', ord("\u201d"): '"'}


# Cyrillic/Greek characters that are visually identical to Latin letters (homoglyph evasion). Lossy for genuinely
# Cyrillic/Greek transcripts; acceptable because policies target English/Hinglish. Devanagari etc. are untouched.
_CONFUSABLES = {ord(a): b for a, b in zip(
    "\u0430\u0435\u043e\u0440\u0441\u0445\u0443\u0456\u0458\u0455\u0501\u04bb\u051b\u051d"
    "\u0410\u0412\u0415\u041a\u041c\u041d\u041e\u0420\u0421\u0422\u0425\u0406\u0408\u0405"
    "\u0391\u0392\u0395\u0396\u0397\u0399\u039a\u039c\u039d\u039f\u03a1\u03a4\u03a5\u03a7"
    "\u03bf\u03bd\u03b9\u03c1\u03c5",
    "aeopcxyijsdhqw" "ABEKMHOPCTXIJS" "ABEZHIKMNOPTYX" "ovipu")}


class NormalizationError(ValueError):
    pass


def sanitize_text(s: str) -> str:
    s = unicodedata.normalize("NFKC", s).translate(_STRIP).translate(_QUOTES).translate(_CONFUSABLES)
    s = "".join(ch if ch in "\n\t" else (" " if unicodedata.category(ch) == "Zs" else ch)
                for ch in s if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    return s.strip()


@dataclass(frozen=True)
class NMessage:
    seq: int
    speaker: str
    text: str
    ts: Optional[datetime]
    source_seq: Optional[int] = None

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()


@dataclass
class NormalizedCall:
    external_call_id: str
    agent_id: Optional[str]
    started_at: datetime
    messages: list[NMessage]
    quality: dict = field(default_factory=dict)


def _canon(o):
    if isinstance(o, datetime):
        return o.astimezone(timezone.utc).isoformat()
    if isinstance(o, dict):
        return {k: _canon(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_canon(v) for v in o]
    return o


def payload_hash(call: CallIn) -> str:
    """Canonical (UTC-normalised) hash of the validated submission: idempotency / conflict detection."""
    body = _canon(call.model_dump())
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def normalize(call: CallIn) -> NormalizedCall:
    quality: dict = {}
    items = []
    for idx, m in enumerate(call.messages):
        text = sanitize_text(m.text)
        if not text:
            raise NormalizationError(f"message {idx} is empty after sanitisation")
        items.append((idx, m, text))

    # duplicate source sequence numbers: identical duplicates are dropped, conflicting ones rejected
    seen: dict[int, str] = {}
    deduped = []
    dropped = 0
    for idx, m, text in items:
        if m.seq is not None:
            key = (m.speaker, text)
            if m.seq in seen:
                if seen[m.seq] != key:
                    raise NormalizationError(f"conflicting messages share seq={m.seq}")
                dropped += 1
                continue
            seen[m.seq] = key
        deduped.append((idx, m, text))
    if dropped:
        quality["duplicate_messages_dropped"] = dropped

    have_seq = all(m.seq is not None for _, m, _ in deduped)
    if have_seq:
        ordered = sorted(deduped, key=lambda t: (t[1].seq, t[0]))
        seqs = [m.seq for _, m, _ in ordered]
        gaps = [s for s in range(seqs[0], seqs[-1] + 1) if s not in set(seqs)]
        if seqs[0] != 0:
            gaps = list(range(0, seqs[0])) + gaps
        if gaps:
            quality["source_seq_gaps"] = gaps[:100]
        if [i for i, _, _ in ordered] != [i for i, _, _ in deduped]:
            quality["reordered"] = True
    elif all(m.timestamp is not None for _, m, _ in deduped):
        ordered = sorted(deduped, key=lambda t: (t[1].timestamp, t[0]))
        if [i for i, _, _ in ordered] != [i for i, _, _ in deduped]:
            quality["reordered"] = True
    else:
        ordered = deduped  # arrival order is the only reliable order

    msgs = [NMessage(seq=i, speaker=m.speaker, text=text, ts=m.timestamp, source_seq=m.seq)
            for i, (_, m, text) in enumerate(ordered)]
    return NormalizedCall(call.external_call_id, call.agent_id, call.started_at, msgs, quality)
