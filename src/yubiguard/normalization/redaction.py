"""PII redaction used for API output, evidence snippets and logs (defence in depth)."""
import re

_CARD = re.compile(r"\b(?:\d[ .-]?){12,18}\d\b")
_AADHAAR = re.compile(r"\b[2-9]\d{3}[ .-]?\d{4}[ .-]?\d{4}\b")
_PAN = re.compile(r"\b[A-Za-z]{5}\d{4}[A-Za-z]\b")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_PHONE = re.compile(r"(?<!\d)(?:\+91[ -]?)?[6-9]\d{9}(?!\d)")
_SECRET = re.compile(r"(?i)\b(otp|cvv|cvc|pin|passcode|password|code)\b((?:\W+|\b(?:is|was|are|number|no|of|the|your|my)\b){0,8}?)(\d{3,8})\b")
_LONGNUM = re.compile(r"(?<!\d)\d{9,}(?!\d)")
DIGIT_WORDS = {"zero": "0", "oh": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
               "seven": "7", "eight": "8", "nine": "9"}
_DW = "|".join(DIGIT_WORDS)
# ASR transcripts often spell numbers out; runs of >=9 digit words are redacted
_SPOKEN = re.compile(rf"(?i)\b(?:(?:{_DW})\b[\s,.-]*){{9,}}")
_DIGIT_TOKEN = re.compile(rf"(?i)\d|\b(?:{_DW})\b")


def digits_of(raw: str) -> str:
    """Digits in `raw`, whether written as numerals or spoken words ('four one one one')."""
    return "".join(t if t.isdigit() else DIGIT_WORDS[t.lower()] for t in _DIGIT_TOKEN.findall(raw))


def luhn_ok(digits: str) -> bool:
    ds = [int(c) for c in digits if c.isdigit()]
    if not 13 <= len(ds) <= 19:
        return False
    total, alt = 0, False
    for d in reversed(ds):
        if alt:
            d *= 2
            if d > 9:
                d -= 9
        total += d
        alt = not alt
    return total % 10 == 0


def _card_sub(m):
    digits = re.sub(r"\D", "", m.group(0))
    return f"[CARD ****{digits[-4:]}]" if luhn_ok(digits) else m.group(0)


def redact(text: str) -> str:
    if not text:
        return text
    t = _CARD.sub(_card_sub, text)
    t = _SECRET.sub(lambda m: f"{m.group(1)}{m.group(2)}[SECRET]", t)
    t = _EMAIL.sub("[EMAIL]", t)
    t = _PAN.sub("[PAN]", t)
    t = _AADHAAR.sub("[AADHAAR]", t)
    t = _PHONE.sub("[PHONE]", t)
    t = _LONGNUM.sub("[NUM]", t)
    t = _SPOKEN.sub("[SPOKEN-NUM] ", t)
    return t


_VD = [[0,1,2,3,4,5,6,7,8,9],[1,2,3,4,0,6,7,8,9,5],[2,3,4,0,1,7,8,9,5,6],[3,4,0,1,2,8,9,5,6,7],[4,0,1,2,3,9,5,6,7,8],
       [5,9,8,7,6,0,4,3,2,1],[6,5,9,8,7,1,0,4,3,2],[7,6,5,9,8,2,1,0,4,3],[8,7,6,5,9,3,2,1,0,4],[9,8,7,6,5,4,3,2,1,0]]
_VP = [[0,1,2,3,4,5,6,7,8,9],[1,5,7,6,2,8,3,0,9,4],[5,8,0,3,7,9,6,1,4,2],[8,9,1,6,0,4,3,5,2,7],
       [9,4,5,3,1,2,6,8,7,0],[4,2,8,6,5,7,3,9,0,1],[2,7,9,3,8,0,6,4,1,5],[7,0,4,6,9,1,3,2,5,8]]


def verhoeff_ok(digits: str) -> bool:
    """Verhoeff checksum (used by Aadhaar numbers)."""
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _VD[c][_VP[i % 8][int(ch)]]
    return c == 0


def verhoeff_append(body: str) -> str:
    for d in "0123456789":
        if verhoeff_ok(body + d):
            return body + d
    raise AssertionError("unreachable")
