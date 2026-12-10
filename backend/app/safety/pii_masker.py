"""PII masking for audit rows, tool logs, application logs and dashboard events.

Two layers:
  filter_details()  strict field allowlist with a shape check per field
  mask_text()       pattern masking for the few free-text fields and log lines

The allowlist is the real protection. A name in free text cannot be found
reliably by pattern, so free text is kept out of events wherever possible.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime
from enum import Enum
from typing import Any

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_UHID = re.compile(r"\bUHID[-\s]?\w+\b", re.I)
_UUID = re.compile(r"\b[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\b", re.I)
_ISO_TIME = re.compile(r"\b\d{4}-\d\d-\d\d(?:[T ]\d\d:\d\d(?::\d\d(?:[.,]\d+)?)?(?:Z|[+-]\d\d:?\d\d)?)?")
# 4+ digits, allowing single separators: phones, OTPs, Aadhaar-like numbers.
# \d also matches Devanagari digits.
_DIGITS = re.compile(r"\+?\d(?:[\s().-]{0,2}\d){3,}")
_DIGIT_WORD = (
    r"(?:zero|oh|one|two|three|four|five|six|seven|eight|nine|double|triple|shunya|ek|do|teen|char|chaar|"
    r"paanch|panch|chhe|chhah|che|saat|aath|nau|शून्य|एक|दो|तीन|चार|पांच|पाँच|छह|छः|छे|सात|आठ|नौ)"
)
_SPOKEN = re.compile(rf"(?<!\w){_DIGIT_WORD}(?:[\s,.-]+{_DIGIT_WORD}){{3,}}(?!\w)", re.I)


def mask_text(text: str, names: Iterable[str] = ()) -> str:
    """Mask identifiers in free text. IDs and timestamps are left readable."""
    kept: list[str] = []

    def keep(m: re.Match[str]) -> str:
        kept.append(m.group(0))
        return f"\x00{chr(0xE000 + len(kept) - 1)}\x00"

    for name in names:
        for part in {name, *name.split()}:
            if len(part) > 1:
                text = re.sub(rf"(?<!\w){re.escape(part)}(?!\w)", "[NAME]", text, flags=re.I)
    text = _UUID.sub(keep, text)
    text = _ISO_TIME.sub(keep, text)
    text = _EMAIL.sub("[EMAIL]", text)
    text = _UHID.sub("[UHID]", text)
    text = _DIGITS.sub("[NUMBER]", text)
    text = _SPOKEN.sub("[NUMBER]", text)
    return re.sub("\x00(.)\x00", lambda m: kept[ord(m.group(1)) - 0xE000], text)


def mask_name(name: str) -> str:
    """'Asha Verma' -> 'A*** V***'"""
    return " ".join(p[0] + "***" for p in name.split() if p)


# --- field allowlist ---------------------------------------------------------


def _uuid(v: Any) -> Any:
    return str(uuid.UUID(str(v)))


def _int(v: Any) -> Any:
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError
    return v


def _bool(v: Any) -> Any:
    if not isinstance(v, bool):
        raise ValueError
    return v


def _code(v: Any) -> Any:
    v = v.value if isinstance(v, Enum) else v
    if not isinstance(v, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_./:-]{0,79}", v):
        raise ValueError
    if mask_text(v) != v:
        raise ValueError
    return v


def _time(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return datetime.fromisoformat(str(v)).isoformat()


def _text(v: Any) -> Any:
    return mask_text(str(v))[:500]


ALLOWED_FIELDS: dict[str, Callable[[Any], Any]] = {
    "journey_id": _uuid,
    "appointment_id": _uuid,
    "escalation_id": _uuid,
    "pending_action_id": _uuid,
    "challenge_id": _uuid,
    "slot_id": _int,
    "old_slot_id": _int,
    "new_slot_id": _int,
    "doctor_id": _int,
    "department_id": _int,
    "attempts_left": _int,
    "duration_ms": _int,
    "token_number": _int,
    "patients_ahead": _int,
    "count": _int,
    "status_code": _int,
    "version": _int,
    "starts_at": _time,
    "stage": _code,
    "from_stage": _code,
    "to_stage": _code,
    "status": _code,
    "kind": _code,
    "category": _code,
    "urgency": _code,
    "decision": _code,
    "reason": _code,
    "error_code": _code,
    "endpoint": _code,
    "mode": _code,
    "language": _code,
    "consent_version": _code,
    "doc_id": _code,
    "tool": _code,
    "source": _code,
    "llm_ms": _int,
    "safety_ms": _int,
    "tool_ms": _int,
    "turn_ms": _int,
    "stt_partial_ms": _int,
    "stt_final_ms": _int,
    "tts_ms": _int,
    "total_ms": _int,
    "interrupted": _bool,
    "actor_role": _code,
    "simulated": _bool,
    "is_partial": _bool,
    "verified": _bool,
    "granted": _bool,
    "replayed": _bool,
    "summary": _text,
}


def filter_details(details: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only allowlisted fields whose values have the expected shape."""
    out: dict[str, Any] = {}
    for key, value in details.items():
        check = ALLOWED_FIELDS.get(key)
        if check is None or value is None:
            continue
        try:
            out[key] = check(value)
        except (ValueError, TypeError):
            out[key] = "[REDACTED]"
    return out


# --- application logs --------------------------------------------------------


class MaskingFormatter(logging.Formatter):
    """Masks the finished line, so arguments and tracebacks are covered too."""

    def format(self, record: logging.LogRecord) -> str:
        return mask_text(super().format(record))


def install_log_masking(level: int = logging.INFO) -> None:
    formatter = MaskingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        root.addHandler(logging.StreamHandler())
    logging.getLogger("httpx").setLevel(logging.WARNING)
    for name in (None, "uvicorn", "uvicorn.error", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            handler.setFormatter(formatter)
