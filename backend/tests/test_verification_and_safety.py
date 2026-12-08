import asyncio
import re

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.mock_his.safety_service import escalate_expired_holds
from app.security import otp_code

PHONE = "0000000001"


def code(r):
    return r.json()["detail"]["code"]


async def _challenge(api, j, **who):
    r = await api.call("POST", "/verification/challenge", 201, json=dict(journey_id=j, **(who or {"phone": PHONE})))
    c = r.json()["challenge_id"]
    otp = (await api.call("GET", f"/demo/inbox/{c}", 200)).json()["code"]
    return r, c, otp


async def _verify(api, j, c, otp, status):
    return await api.call("POST", "/verification/verify", status, json=dict(journey_id=j, challenge_id=c, code=otp))


# --- identity ---


async def test_lookup_reveals_nothing_and_does_not_authenticate(api):
    j = await api.journey()
    r = await api.call("POST", "/patients/lookup", 200, json=dict(journey_id=j, phone=PHONE))
    assert r.json() == {"candidate_found": True, "verification_required": True}
    r = await api.call("POST", "/pending-actions", 403, json=dict(journey_id=j, slot_id=(await api.slots())[0]))
    assert code(r) == "VERIFICATION_REQUIRED"


async def test_otp_verifies_and_its_response_has_no_code(api):
    j = await api.journey()
    r, c, otp = await _challenge(api, j)
    assert otp not in r.text.replace(c, "")
    await _verify(api, j, c, otp, 200)
    await api.call("POST", "/pending-actions", 201, json=dict(journey_id=j, slot_id=(await api.slots())[0]))


async def test_wrong_codes_lock_the_challenge(api):
    j = await api.journey()
    _, c, otp = await _challenge(api, j)
    wrong = f"{(int(otp) + 1) % 1_000_000:06d}"
    assert [code(await _verify(api, j, c, wrong, 403)) for _ in range(3)] == [
        "CODE_INCORRECT", "CODE_INCORRECT", "TOO_MANY_ATTEMPTS",
    ]
    assert code(await _verify(api, j, c, otp, 410)) == "CHALLENGE_EXPIRED"


async def test_code_from_one_journey_does_not_work_in_another(api):
    j1, j2 = await api.journey(), await api.journey()
    _, c, otp = await _challenge(api, j1)
    assert code(await _verify(api, j2, c, otp, 404)) == "CHALLENGE_NOT_FOUND"


async def test_challenges_are_rate_limited(api):
    j = await api.journey()
    for _ in range(3):
        await _challenge(api, j)
    r = await api.call("POST", "/verification/challenge", 429, json=dict(journey_id=j, phone=PHONE))
    assert code(r) == "TOO_MANY_CHALLENGES"


async def test_verification_expires(api):
    j = await api.registered()
    async with api.sessionmaker() as db:
        await db.execute(text("UPDATE journeys SET verified_until = now() - interval '1 second' WHERE id = :j"), {"j": j})
        await db.commit()
    r = await api.call("POST", "/pending-actions", 403, json=dict(journey_id=j, slot_id=(await api.slots())[0]))
    assert code(r) == "VERIFICATION_REQUIRED"


@pytest.mark.parametrize("missing", ["consent_granted", "read_back_confirmed"])
async def test_registration_needs_consent_and_read_back(api, missing):
    body = dict(
        journey_id=await api.journey(), full_name="Demo Person", phone="0000077777", year_of_birth=1990,
        consent_granted=True, consent_version="v1", read_back_confirmed=True,
    )
    await api.call("POST", "/patients/register", 422, json=body | {missing: False})


async def test_consent_is_stored_with_version_and_time(api):
    j = await api.registered()
    rows = await api.sql("SELECT version, granted_at FROM consents WHERE journey_id = :j", j=j)
    assert rows[0][0] == "v1" and rows[0][1].tzinfo is not None


async def test_tokens_are_required(api):
    assert (await api.http.post("/api/his/v1/journeys")).status_code == 401
    r = await api.http.post("/api/his/v1/admin/fault-inject", headers=api.service, json={"point": "book.mid_write"})
    assert r.status_code == 401  # the service token is not a staff token


# --- safety overlay ---


async def _journey(api, j):
    return (await api.call("GET", f"/journeys/{j}", 200)).json()


async def test_red_flag_blocks_a_confirmed_booking_and_keeps_the_stage(api):
    j = await api.registered()
    slot = (await api.slots())[0]
    a = await api.confirmed(j, slot)
    before = await _journey(api, j)
    out = await api.say(j, "wait mujhe chest mein pain ho raha hai")
    assert out["decision"] == "ESCALATE" and out["interrupt_speech"]
    assert out["escalation"]["transfer"] == "SIMULATED_REQUEST_NOT_CONNECTED"
    assert code(await api.book(j, a, status=423)) == "URGENT_ESCALATION_ACTIVE"
    after = await _journey(api, j)
    assert after["stage"] == before["stage"] == "APPOINTMENT_ORCHESTRATION"
    assert after["urgent_escalation_active"] and await api.slot_status(slot) == ["AVAILABLE"]


async def test_red_flag_in_the_final_words_stops_the_commit(api):
    """The gate runs again inside the booking call, even if the earlier check was missed."""
    j = await api.registered()
    slot = (await api.slots())[0]
    a = await api.confirmed(j, slot)
    assert code(await api.book(j, a, utterance="yes but I can't breathe", status=423)) == "URGENT_ESCALATION_ACTIVE"
    assert await api.slot_status(slot) == ["AVAILABLE"]
    assert (await _journey(api, j))["urgent_escalation_active"]


async def test_partial_red_flag_holds_bookings_before_the_final(api):
    j = await api.registered()
    a = await api.confirmed(j, (await api.slots())[0])
    out = await api.say(j, "mujhe chest mein pain", partial=True)
    assert out["interrupt_speech"] and out["escalation"] is None
    assert code(await api.book(j, a, status=423)) == "SAFETY_CHECK_IN_PROGRESS"
    assert (await api.say(j, "mujhe chest mein pain ho raha hai"))["escalation"]["urgency"] == "URGENT"


async def test_booking_racing_an_escalation_is_consistent(api):
    """Either the booking committed first or it was blocked. Never a booking after the escalation."""
    for _ in range(6):
        j = await api.registered()
        a = await api.confirmed(j, (await api.slots())[0])
        booked, _ = await asyncio.gather(api.book(j, a), api.say(j, "I have chest pain"))
        rows = await api.sql(
            "SELECT event_type FROM audit_events WHERE journey_id = :j AND event_type IN "
            "('APPOINTMENT_BOOKED', 'ESCALATION_OPENED') ORDER BY id", j=j,
        )
        order = [r[0] for r in rows]
        if booked.status_code == 200:
            assert order == ["APPOINTMENT_BOOKED", "ESCALATION_OPENED"]
        else:
            assert booked.status_code == 423 and order == ["ESCALATION_OPENED"]


async def test_negated_symptom_asks_then_releases(api):
    j = await api.registered()
    a = await api.confirmed(j, (await api.slots())[0])
    assert (await api.say(j, "chest pain nahi hai"))["decision"] == "CLARIFY"
    assert code(await api.book(j, a, status=423)) == "SAFETY_CHECK_IN_PROGRESS"
    assert (await api.say(j, "nahi"))["decision"] == "CLEAR"
    await api.book(j, a, status=200)


@pytest.mark.parametrize("answer", ["yes", "haan", "maybe a little", "kal ka appointment do"])
async def test_unclear_answer_to_the_safety_question_escalates(api, answer):
    j = await api.registered()
    await api.say(j, "I don't have chest pain")
    out = await api.say(j, answer)
    assert out["escalation"]["reason"] == "CHEST_PAIN" and out["escalation"]["urgency"] == "URGENT"


async def test_vague_symptom_asks_and_repeating_it_escalates(api):
    j = await api.journey()
    assert (await api.say(j, "my chest feels odd"))["decision"] == "CLARIFY"
    assert (await api.say(j, "my chest feels odd since morning"))["escalation"]["urgency"] == "URGENT"


async def test_vague_symptom_denied_is_released(api):
    j = await api.journey()
    await api.say(j, "my chest feels odd")
    assert (await api.say(j, "no"))["decision"] == "CLEAR"


async def test_hold_followed_by_a_different_final_asks(api):
    j = await api.journey()
    await api.say(j, "chest pain", partial=True)
    assert (await api.say(j, "chess champion"))["decision"] == "CLARIFY"


async def test_hold_without_a_final_becomes_an_escalation(api):
    j = await api.journey()
    await api.say(j, "he is unconscious", partial=True)
    async with api.sessionmaker() as db:
        await db.execute(text("UPDATE journeys SET safety_since = now() - interval '1 minute' WHERE id = :j"), {"j": j})
        await db.commit()
        await escalate_expired_holds(db)
    assert (await _journey(api, j))["urgent_escalation_active"]


async def test_human_request_does_not_block_routine_work(api):
    j = await api.registered()
    a = await api.confirmed(j, (await api.slots())[0])
    assert (await api.say(j, "I want to talk to a human"))["escalation"]["urgency"] == "ROUTINE"
    await api.book(j, a, status=200)


async def test_acknowledging_does_not_unblock_but_closing_does(api):
    j = await api.registered()
    esc = (await api.say(j, "I have chest pain"))["escalation"]["escalation_id"]
    slot = (await api.slots())[0]
    propose = dict(journey_id=j, slot_id=slot)
    r = await api.call("POST", f"/escalations/{esc}/acknowledge", 200, staff=True)
    assert r.json()["status"] == "ACKNOWLEDGED"
    await api.call("POST", "/pending-actions", 423, json=propose)
    await api.call("POST", f"/escalations/{esc}/close", 200, staff=True)
    await api.call("POST", "/pending-actions", 201, json=propose)


async def test_unacknowledged_escalation_reports_a_timeout(api):
    j = await api.journey()
    esc = (await api.say(j, "I have chest pain"))["escalation"]
    assert esc["timed_out"] is False
    async with api.sessionmaker() as db:
        await db.execute(text("UPDATE escalations SET ack_deadline = now() - interval '1 minute' WHERE journey_id = :j"), {"j": j})
        await db.commit()
    assert (await api.call("GET", f"/escalations/{esc['escalation_id']}", 200)).json()["timed_out"] is True


async def test_repeated_red_flags_make_one_escalation(api):
    j = await api.journey()
    ids = {
        (await api.say(j, t))["escalation"]["escalation_id"] for t in ("I have chest pain", "I can't breathe", "chest pain")
    }
    assert len(ids) == 1


# --- audit and privacy ---


@pytest.mark.parametrize(
    "stmt", ["UPDATE audit_events SET event_type = 'X'", "DELETE FROM audit_events", "TRUNCATE audit_events"]
)
async def test_audit_is_append_only(api, stmt):
    await api.journey()
    async with api.sessionmaker() as db:
        with pytest.raises(DBAPIError, match="append-only"):
            await db.execute(text(stmt))


async def test_audit_writer_applies_the_allowlist(api):
    import uuid

    from app import audit
    from app.db.models import Actor

    j = uuid.uuid4()
    async with api.sessionmaker() as db:
        audit.record(db, "TEST", Actor.AI, j, slot_id=3, phone="0000088888", otp="482913", full_name="Demo Person")
        await db.commit()
    assert (await api.sql("SELECT details FROM audit_events WHERE journey_id = :j", j=j))[0][0] == {"slot_id": 3}


async def test_no_pii_or_otp_in_audit_or_logs(api, raw_logs):
    name, phone = "Zubeida Quillfeather", "0000088888"
    j = await api.registered(name, phone)
    uhid = (await api.sql("SELECT uhid FROM patients WHERE full_name = :n", n=name))[0][0]

    j2 = await api.journey()
    _, c, otp = await _challenge(api, j2, uhid=uhid)
    await _verify(api, j2, c, otp, 200)
    await api.call(
        "POST", "/escalations/handoff", 201,
        json=dict(journey_id=j2, reason="OTHER", urgency="ROUTINE", summary=f"call {phone}, code {otp}, {uhid}"),
    )
    # Rejected input must not be echoed back or logged.
    bad = await api.call("POST", "/patients/lookup", 422, json=dict(journey_id=j2, phone=f"{phone}123"))
    bad2 = await api.call("POST", "/verification/verify", 422, json=dict(journey_id=j2, challenge_id=c, code=f"{otp}9"))

    audit = await api.sql("SELECT details::text FROM audit_events WHERE journey_id IN (:a, :b)", a=j, b=j2)
    esc = await api.sql("SELECT summary FROM escalations WHERE journey_id = :j", j=j2)
    assert len(audit) >= 6
    haystack = "\n".join([*(r[0] for r in audit), *(r[0] for r in esc), *raw_logs, bad.text, bad2.text])
    haystack = re.sub(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", "", haystack)  # ids may contain any digits
    for secret in ("Zubeida", "Quillfeather", phone, otp, uhid):
        assert secret not in haystack


async def test_phone_and_otp_are_not_stored(api):
    j = await api.journey()
    _, c, otp = await _challenge(api, j)
    assert otp == otp_code(__import__("uuid").UUID(c))
    cols = await api.sql(
        "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public' "
        "AND (column_name LIKE '%phone%' OR column_name LIKE '%otp%' OR column_name LIKE '%code%')"
    )
    assert sorted(map(tuple, cols)) == [("departments", "code"), ("patients", "phone_hmac")]


async def test_fault_injection_is_refused_in_production(api, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "app_env", "production")
    await api.call("POST", "/admin/fault-inject", 404, staff=True, json=dict(point="book.mid_write"))
    await api.call("GET", "/demo/inbox/00000000-0000-0000-0000-000000000000", 404)
