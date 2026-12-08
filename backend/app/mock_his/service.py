"""Patients, verification, proposals, booking and rescheduling."""

import hashlib
import json
import uuid
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.config import get_settings
from app.db.models import (
    Actor,
    Appointment,
    Consent,
    Doctor,
    IdempotencyRecord,
    Journey,
    Patient,
    PendingAction,
    Slot,
    Stage,
    VerificationChallenge,
)
from app.safety.red_flag_gate import Decision, Urgency, evaluate, parse_yes_no
from app.security import otp_matches, phone_hmac

from . import faults
from .errors import HISError
from .safety_service import assert_mutations_allowed, escalate_locked, invalidate_pending, lock_journey, now

IST = ZoneInfo("Asia/Kolkata")


def _set_stage(db: AsyncSession, journey: Journey, stage: Stage) -> None:
    if journey.stage != stage:
        audit.record(
            db, "STAGE_CHANGED", Actor.DETERMINISTIC_RULE, journey.id, from_stage=journey.stage, to_stage=stage
        )
        journey.stage = stage


def _require_verified(journey: Journey) -> uuid.UUID:
    if journey.patient_id is None or journey.verified_until is None or journey.verified_until <= now():
        raise HISError(403, "VERIFICATION_REQUIRED")
    return journey.patient_id


async def create_journey(db: AsyncSession) -> Journey:
    journey = Journey(id=uuid.uuid4())
    db.add(journey)
    audit.record(db, "JOURNEY_STARTED", Actor.DETERMINISTIC_RULE, journey.id)
    await db.commit()
    return journey


# --- identity ----------------------------------------------------------------


async def _find_patient(db: AsyncSession, phone: str | None, uhid: str | None) -> Patient | None:
    query = select(Patient)
    if uhid:
        query = query.where(Patient.uhid == uhid.strip().upper())
    if phone:
        query = query.where(Patient.phone_hmac == phone_hmac(phone))
    found = (await db.scalars(query.limit(2))).all()
    if len(found) > 1:
        raise HISError(409, "MULTIPLE_MATCHES_NEED_UHID")
    return found[0] if found else None


async def lookup(db: AsyncSession, journey_id: uuid.UUID, phone: str | None, uhid: str | None) -> bool:
    """Says only whether a candidate exists. Returns no patient data."""
    found = await _find_patient(db, phone, uhid) is not None
    audit.record(db, "PATIENT_LOOKUP", Actor.AI, journey_id, status="FOUND" if found else "NOT_FOUND")
    await db.commit()
    return found


async def register(
    db: AsyncSession, journey_id: uuid.UUID, *, full_name: str, phone: str, year_of_birth: int, language: str,
    consent_version: str,
) -> Patient:
    journey = await lock_journey(db, journey_id)
    await assert_mutations_allowed(db, journey)
    if journey.patient_id is not None:
        raise HISError(409, "JOURNEY_ALREADY_HAS_PATIENT")
    patient = Patient(
        id=uuid.uuid4(), uhid=f"UHID-DEMO-{uuid.uuid4().hex[:10].upper()}", full_name=full_name,
        phone_hmac=phone_hmac(phone), year_of_birth=year_of_birth, language=language,
    )
    db.add(patient)
    await db.flush()
    db.add(Consent(patient_id=patient.id, journey_id=journey_id, kind="REGISTRATION", version=consent_version))
    journey.patient_id = patient.id
    # A record created in this call belongs to this caller, so this session may use it.
    journey.verified_until = now() + timedelta(seconds=get_settings().verification_ttl_s)
    audit.record(db, "CONSENT_RECORDED", Actor.AI, journey_id, consent_version=consent_version, granted=True)
    audit.record(db, "PATIENT_REGISTERED", Actor.AI, journey_id)
    _set_stage(db, journey, Stage.PRE_VISIT_INTAKE)
    await db.commit()
    return patient


async def challenge(
    db: AsyncSession, journey_id: uuid.UUID, phone: str | None, uhid: str | None
) -> VerificationChallenge:
    journey = await lock_journey(db, journey_id)
    await assert_mutations_allowed(db, journey)
    patient = await _find_patient(db, phone, uhid)
    if patient is None:
        raise HISError(404, "PATIENT_NOT_FOUND")
    if journey.patient_id not in (None, patient.id):
        raise HISError(409, "JOURNEY_ALREADY_HAS_PATIENT")
    recent = (
        await db.scalars(
            select(VerificationChallenge).where(
                VerificationChallenge.journey_id == journey_id,
                VerificationChallenge.created_at > now() - timedelta(minutes=15),
            )
        )
    ).all()
    if len(recent) >= 3:
        raise HISError(429, "TOO_MANY_CHALLENGES")
    for old in recent:
        if old.status == "PENDING":
            old.status = "FAILED"
    ch = VerificationChallenge(
        id=uuid.uuid4(), journey_id=journey_id, patient_id=patient.id,
        expires_at=now() + timedelta(seconds=get_settings().otp_ttl_s),
    )
    db.add(ch)
    audit.record(
        db, "VERIFICATION_CHALLENGE_SENT", Actor.DETERMINISTIC_RULE, journey_id, challenge_id=ch.id, simulated=True
    )
    _set_stage(db, journey, Stage.VERIFYING_OR_REGISTERING)
    await db.commit()
    return ch


async def verify(db: AsyncSession, journey_id: uuid.UUID, challenge_id: uuid.UUID, code: str) -> None:
    journey = await lock_journey(db, journey_id)
    ch = await db.get(VerificationChallenge, challenge_id, populate_existing=True)
    if ch is None or ch.journey_id != journey_id:
        raise HISError(404, "CHALLENGE_NOT_FOUND")
    if ch.status != "PENDING" or ch.expires_at <= now():
        raise HISError(410, "CHALLENGE_EXPIRED")
    s = get_settings()
    ch.attempts += 1
    ok = otp_matches(ch.id, code)
    if ok:
        ch.status = "PASSED"
        journey.patient_id = ch.patient_id
        journey.verified_until = now() + timedelta(seconds=s.verification_ttl_s)
        _set_stage(db, journey, Stage.PRE_VISIT_INTAKE)
    elif ch.attempts >= s.otp_max_attempts:
        ch.status = "FAILED"
    audit.record(
        db, "VERIFICATION_RESULT", Actor.DETERMINISTIC_RULE, journey_id,
        challenge_id=ch.id, verified=ok, attempts_left=max(0, s.otp_max_attempts - ch.attempts),
    )
    await db.commit()  # failed attempts must be counted
    if not ok:
        raise HISError(403, "CODE_INCORRECT" if ch.status == "PENDING" else "TOO_MANY_ATTEMPTS")


# --- proposal and read-back --------------------------------------------------


async def propose(
    db: AsyncSession, journey_id: uuid.UUID, slot_id: int, appointment_id: uuid.UUID | None
) -> tuple[PendingAction, str]:
    """Create the exact proposal to read back. Replaces any earlier one."""
    journey = await lock_journey(db, journey_id)
    await assert_mutations_allowed(db, journey)
    patient_id = _require_verified(journey)
    if appointment_id:
        appt = await db.get(Appointment, appointment_id)
        if appt is None or appt.patient_id != patient_id:
            raise HISError(404, "APPOINTMENT_NOT_FOUND")  # same answer for "not yours"
        if appt.status != "BOOKED":
            raise HISError(409, "APPOINTMENT_NOT_RESCHEDULABLE")
    slot = await db.get(Slot, slot_id)
    if slot is None:
        raise HISError(404, "SLOT_NOT_FOUND")
    if slot.status != "AVAILABLE" or slot.starts_at <= now():
        raise HISError(409, "SLOT_UNAVAILABLE")
    doctor = await db.get_one(Doctor, slot.doctor_id)

    await invalidate_pending(db, journey_id)
    await db.flush()
    action = PendingAction(
        id=uuid.uuid4(), journey_id=journey_id, kind="RESCHEDULE" if appointment_id else "BOOK",
        patient_id=patient_id, appointment_id=appointment_id, slot_id=slot.id, doctor_id=doctor.id,
        starts_at=slot.starts_at, status="PROPOSED",
        expires_at=now() + timedelta(seconds=get_settings().pending_action_ttl_s),
    )
    db.add(action)
    audit.record(
        db, "ACTION_PROPOSED", Actor.AI, journey_id, pending_action_id=action.id, kind=action.kind,
        slot_id=slot.id, doctor_id=doctor.id, starts_at=slot.starts_at, appointment_id=appointment_id,
    )
    _set_stage(db, journey, Stage.APPOINTMENT_ORCHESTRATION)
    await db.commit()
    local = slot.starts_at.astimezone(IST)
    when = f"{local:%A}, {local.day} {local:%B} at {local.hour % 12 or 12}:{local:%M %p}"
    verb = "move your appointment to" if appointment_id else "book"
    return action, f"I will {verb} {doctor.name} on {when}. Shall I confirm? Please say yes or no."


async def confirm(db: AsyncSession, journey_id: uuid.UUID, action_id: uuid.UUID, utterance: str) -> PendingAction:
    """Only an unambiguous yes confirms. Anything else invalidates the proposal."""
    journey = await lock_journey(db, journey_id)
    await assert_mutations_allowed(db, journey)
    action = await db.get(PendingAction, action_id, populate_existing=True)
    if action is None or action.journey_id != journey_id:
        raise HISError(404, "PENDING_ACTION_NOT_FOUND")
    if action.status != "PROPOSED" or action.expires_at <= now():
        raise HISError(409, "PENDING_ACTION_NOT_LIVE")
    await _recheck_safety(db, journey, utterance)
    yes = parse_yes_no(utterance) is True
    action.status = "CONFIRMED" if yes else "INVALIDATED"
    audit.record(
        db, "READ_BACK_ANSWERED", Actor.DETERMINISTIC_RULE, journey_id, pending_action_id=action.id, status=action.status
    )
    await db.commit()
    if not yes:
        raise HISError(409, "NOT_CONFIRMED")
    return action


# --- booking -----------------------------------------------------------------


async def _recheck_safety(db: AsyncSession, journey: Journey, utterance: str) -> None:
    """Gate the newest words again. A red flag commits an escalation and stops the write."""
    result = evaluate(utterance)
    if result.decision is Decision.CLEAR or result.urgency is Urgency.ROUTINE:
        return
    await escalate_locked(db, journey, result.category, Urgency.URGENT, Actor.DETERMINISTIC_RULE)
    await db.commit()
    raise HISError(423, "URGENT_ESCALATION_ACTIVE")


async def _claim_key(db: AsyncSession, scope: str, key: str, request: dict[str, Any]) -> dict[str, Any] | None:
    """Claim an idempotency key in this transaction, or return the stored response.

    A second request with the same key waits on the unique index until the first
    commits or rolls back. A rollback frees the key, so a retry can succeed.
    """
    digest = hashlib.sha256(json.dumps(request, sort_keys=True, default=str).encode()).hexdigest()
    claimed = await db.scalar(
        insert(IdempotencyRecord)
        .values(scope=scope, key=key, request_hash=digest)
        .on_conflict_do_nothing()
        .returning(IdempotencyRecord.key)
    )
    if claimed:
        return None
    rec = await db.get_one(IdempotencyRecord, (scope, key), populate_existing=True)
    if rec.request_hash != digest:
        raise HISError(422, "IDEMPOTENCY_KEY_REUSED")
    return rec.response


async def _take_action(db: AsyncSession, journey: Journey, action_id: uuid.UUID, kind: str) -> PendingAction:
    action = await db.get(PendingAction, action_id, populate_existing=True)
    if action is None or action.journey_id != journey.id or action.kind != kind:
        raise HISError(404, "PENDING_ACTION_NOT_FOUND")
    if action.status != "CONFIRMED" or action.expires_at <= now():
        raise HISError(409, "READ_BACK_REQUIRED")
    if action.patient_id != _require_verified(journey):
        raise HISError(403, "VERIFICATION_REQUIRED")
    return action


async def _lock_slots(db: AsyncSession, *ids: int) -> dict[int, Slot]:
    rows = await db.scalars(
        select(Slot).where(Slot.id.in_(ids)).order_by(Slot.id).with_for_update()
        .execution_options(populate_existing=True)
    )
    return {s.id: s for s in rows}


def _check_slot(slot: Slot | None, action: PendingAction) -> Slot:
    if slot is None or slot.status != "AVAILABLE" or slot.starts_at <= now():
        raise HISError(409, "SLOT_UNAVAILABLE")
    if slot.doctor_id != action.doctor_id or slot.starts_at != action.starts_at:
        raise HISError(409, "READ_BACK_REQUIRED")  # the slot changed after it was read back
    return slot


def _response(appt: Appointment, slot: Slot) -> dict[str, Any]:
    return {
        "appointment_id": str(appt.id), "slot_id": slot.id, "doctor_id": slot.doctor_id,
        "starts_at": slot.starts_at.isoformat(), "status": appt.status,
    }


async def _finish(
    db: AsyncSession, journey: Journey, action: PendingAction, scope: str, key: str, body: dict[str, Any]
) -> None:
    action.status = "CONSUMED"
    _set_stage(db, journey, Stage.CONFIRMED_AND_PREPPED)
    rec = await db.get_one(IdempotencyRecord, (scope, key))
    rec.response = body
    try:
        await db.commit()
    except IntegrityError:
        raise HISError(409, "SLOT_UNAVAILABLE") from None


async def book(
    db: AsyncSession, journey_id: uuid.UUID, action_id: uuid.UUID, latest_utterance: str, key: str
) -> tuple[dict[str, Any], bool]:
    """Returns (response, replayed). Success is returned only after commit."""
    scope = f"book:{journey_id}"
    if stored := await _claim_key(db, scope, key, {"action": action_id}):
        return stored, True
    journey = await lock_journey(db, journey_id)
    await assert_mutations_allowed(db, journey)
    action = await _take_action(db, journey, action_id, "BOOK")
    slot = _check_slot((await _lock_slots(db, action.slot_id)).get(action.slot_id), action)

    appt = Appointment(
        id=uuid.uuid4(), patient_id=action.patient_id, journey_id=journey_id, slot_id=slot.id, status="BOOKED"
    )
    # Checked before anything is written, so the escalation commits without a booking.
    await _recheck_booking_safety(db, journey, latest_utterance, scope, key)
    db.add(appt)
    try:
        await db.flush()
    except IntegrityError:
        raise HISError(409, "SLOT_UNAVAILABLE") from None
    await faults.check("book.mid_write")
    slot.status = "BOOKED"
    body = _response(appt, slot)
    audit.record(
        db, "APPOINTMENT_BOOKED", Actor.DETERMINISTIC_RULE, journey_id, appointment_id=appt.id,
        pending_action_id=action.id, slot_id=slot.id, doctor_id=slot.doctor_id, starts_at=slot.starts_at,
    )
    await _finish(db, journey, action, scope, key, body)
    return body, False


async def _recheck_booking_safety(
    db: AsyncSession, journey: Journey, utterance: str, scope: str, key: str
) -> None:
    result = evaluate(utterance)
    if result.decision is Decision.CLEAR or result.urgency is Urgency.ROUTINE:
        return
    # The escalation is about to commit; do not leave a claimed key with no response.
    await db.delete(await db.get_one(IdempotencyRecord, (scope, key)))
    await _recheck_safety(db, journey, utterance)


async def reschedule(
    db: AsyncSession, journey_id: uuid.UUID, appointment_id: uuid.UUID, action_id: uuid.UUID,
    latest_utterance: str, key: str,
) -> tuple[dict[str, Any], bool]:
    scope = f"reschedule:{journey_id}"
    if stored := await _claim_key(db, scope, key, {"action": action_id, "appointment": appointment_id}):
        return stored, True
    journey = await lock_journey(db, journey_id)
    await assert_mutations_allowed(db, journey)
    action = await _take_action(db, journey, action_id, "RESCHEDULE")
    appt = await db.scalar(
        select(Appointment).where(Appointment.id == appointment_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if appt is None or appt.patient_id != action.patient_id or action.appointment_id != appt.id:
        raise HISError(404, "APPOINTMENT_NOT_FOUND")
    if appt.status != "BOOKED":
        raise HISError(409, "APPOINTMENT_NOT_RESCHEDULABLE")
    slots = await _lock_slots(db, appt.slot_id, action.slot_id)
    old, new = slots[appt.slot_id], _check_slot(slots.get(action.slot_id), action)
    await _recheck_booking_safety(db, journey, latest_utterance, scope, key)

    old.status = "AVAILABLE"
    await db.flush()
    await faults.check("reschedule.mid_write")
    new.status = "BOOKED"
    appt.slot_id = new.id
    try:
        await db.flush()
    except IntegrityError:
        raise HISError(409, "SLOT_UNAVAILABLE") from None
    body = _response(appt, new)
    audit.record(
        db, "APPOINTMENT_RESCHEDULED", Actor.DETERMINISTIC_RULE, journey_id, appointment_id=appt.id,
        pending_action_id=action.id, old_slot_id=old.id, new_slot_id=new.id, starts_at=new.starts_at,
    )
    await _finish(db, journey, action, scope, key, body)
    return body, False


async def available_slots(
    db: AsyncSession, *, department_id: int | None, doctor_id: int | None, start: datetime, end: datetime, limit: int
) -> list[tuple[Slot, Doctor]]:
    query = (
        select(Slot, Doctor).join(Doctor, Doctor.id == Slot.doctor_id)
        .where(Slot.status == "AVAILABLE", Slot.starts_at > now(), Slot.starts_at >= start, Slot.starts_at < end)
        .order_by(Slot.starts_at, Slot.id).limit(limit)
    )
    if department_id is not None:
        query = query.where(Doctor.department_id == department_id)
    if doctor_id is not None:
        query = query.where(Doctor.id == doctor_id)
    return [(s, d) for s, d in (await db.execute(query)).all()]
