"""Takes phone numbers and codes out of the caller's words before the LLM sees them."""

import re

from app.safety.pii_masker import mask_text
from app.security import normalise_phone

_WORDS = {
    **dict(zip("zero one two three four five six seven eight nine".split(), "0123456789", strict=True)),
    **dict(zip("shunya ek do teen chaar paanch chhe saat aath nau".split(), "0123456789", strict=True)),
    **dict(zip("शून्य एक दो तीन चार पांच छह सात आठ नौ".split(), "0123456789", strict=True)),
    "oh": "0", "char": "4", "panch": "5", "che": "6", "chhah": "6", "पाँच": "5", "छः": "6", "छे": "6", "ज़ीरो": "0", "जीरो": "0",
}
_DEVANAGARI = str.maketrans("०१२३४५६७८९", "0123456789")
_TOKEN = re.compile(r"\+?\d+|[ऀ-ॣ॰-ॿ]+|[a-z]+|\S", re.I)
_YEAR = re.compile(r"(?<!\d)(?:19[0-9]{2}|20[0-2][0-9])(?!\d)")


def _runs(text: str):
    """Yield (start, end, digits) for each run of digits, digit words and 'double five'."""
    start = end = None
    digits, repeat = "", 1
    for m in _TOKEN.finditer(text):
        tok = m.group(0).lower()
        if tok in ("double", "triple", "डबल", "ट्रिपल"):
            repeat = 2 if tok in ("double", "डबल") else 3
            start = m.start() if start is None else start
            continue
        value = tok.lstrip("+") if tok.lstrip("+").isdigit() else _WORDS.get(tok)
        if value:
            start = m.start() if start is None else start
            digits, end, repeat = digits + value * repeat, m.end(), 1
        elif tok in "-.,() " and digits:
            continue
        else:
            if digits:
                yield start, end, digits
            start, digits, repeat = None, "", 1
    if digits:
        yield start, end, digits


def spoken_digits(text: str) -> str:
    """The longest run of spoken or written digits, for a phone number said in pieces."""
    return max((d for _, _, d in _runs(text.translate(_DEVANAGARI))), key=len, default="")


def redact(text: str) -> tuple[str, str | None]:
    """Return (text safe for the LLM, phone number if one was spoken)."""
    text = text.translate(_DEVANAGARI)
    phone = None
    for start, end, digits in reversed(list(_runs(text))):
        if len(digits) >= 10:
            try:
                phone = normalise_phone(digits)
                label = "[PHONE]"
            except ValueError:
                label = "[INVALID_PHONE]"
            text = f"{text[:start]}{label}{text[end:]}"
    years: list[str] = []

    def keep(m: re.Match[str]) -> str:
        years.append(m.group(0))
        return f"\x01{chr(0xE100 + len(years) - 1)}\x01"

    text = mask_text(_YEAR.sub(keep, text))
    return re.sub("\x01(.)\x01", lambda m: years[ord(m.group(1)) - 0xE100], text), phone
