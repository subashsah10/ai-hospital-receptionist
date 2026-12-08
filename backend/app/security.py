"""Keyed hashing, simulated OTP codes and token checks."""

import hashlib
import hmac
import re
import uuid

from fastapi import Header, HTTPException

from app.config import get_settings


def normalise_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    if len(digits) == 10:
        digits = "91" + digits
    elif len(digits) == 11 and digits.startswith("0"):
        digits = "91" + digits[1:]
    if len(digits) != 12 or not digits.startswith("91"):
        raise ValueError("not an Indian mobile number")
    return "+" + digits


def phone_hmac(phone: str) -> str:
    key = get_settings().phone_hmac_key.get_secret_value().encode()
    return hmac.new(key, normalise_phone(phone).encode(), hashlib.sha256).hexdigest()


def otp_code(challenge_id: uuid.UUID) -> str:
    """Six digits derived from the challenge id, so no code is stored anywhere."""
    key = get_settings().otp_hmac_key.get_secret_value().encode()
    digest = hmac.new(key, challenge_id.bytes, hashlib.sha256).digest()
    return f"{int.from_bytes(digest[:8], 'big') % 1_000_000:06d}"


def otp_matches(challenge_id: uuid.UUID, code: str) -> bool:
    return hmac.compare_digest(otp_code(challenge_id).encode(), code.encode())


def _check(given: str | None, expected: str) -> None:
    if not given or not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(401, {"code": "UNAUTHORIZED"})


async def require_service(x_service_token: str | None = Header(None)) -> None:
    _check(x_service_token, get_settings().service_token.get_secret_value())


async def require_staff(x_staff_token: str | None = Header(None)) -> None:
    _check(x_staff_token, get_settings().staff_token.get_secret_value())
