import logging
import uuid

import pytest

from app.safety.pii_masker import MaskingFormatter, filter_details, mask_name, mask_text


@pytest.mark.parametrize(
    "text,secret",
    [
        ("call me on 9876543210", "9876543210"),
        ("+91 98765 43210 is my number", "98765 43210"),
        ("my code is 482913", "482913"),
        ("code 4 8 2 9 1 3", "4 8 2 9 1 3"),
        ("मेरा नंबर ९८७६५४३२१० है", "९८७६५४३२१०"),
        ("nine eight seven six five four", "nine eight seven"),
        ("chaar aath do nau", "chaar aath"),
        ("mail asha@example.com", "asha@example.com"),
        ("my id is UHID-DEMO1", "DEMO1"),
        ("1234 5678 9012", "5678"),
    ],
)
def test_identifiers_are_masked(text, secret):
    assert secret not in mask_text(text)


def test_known_names_ids_and_times():
    jid = str(uuid.uuid4())
    out = mask_text(f"Asha Verma journey {jid} at 2026-12-09T10:30:00+05:30", names=["Asha Verma"])
    assert "Asha" not in out and "Verma" not in out
    assert jid in out and "2026-12-09T10:30:00+05:30" in out
    assert mask_name("Asha Verma") == "A*** V***"


def test_allowlist_drops_unknown_fields_and_bad_shapes():
    jid = uuid.uuid4()
    out = filter_details(
        {
            "journey_id": jid, "slot_id": 7, "category": "CHEST_PAIN",
            "otp": "482913", "phone": "9876543210", "full_name": "Asha Verma", "transcript": "hello",
            "reason": "Asha Verma 9876543210", "status": "OTP482913", "version": "482913",
        }
    )
    assert out == {
        "journey_id": str(jid), "slot_id": 7, "category": "CHEST_PAIN",
        "reason": "[REDACTED]", "status": "[REDACTED]", "version": "[REDACTED]",
    }


def test_log_formatter_masks_arguments_and_tracebacks():
    try:
        raise ValueError("bad phone 9876543210")
    except ValueError as e:
        rec = logging.LogRecord("t", logging.ERROR, "f", 1, "otp %s", ("482913",), (type(e), e, e.__traceback__))
    line = MaskingFormatter("%(message)s").format(rec)
    assert "482913" not in line and "9876543210" not in line
