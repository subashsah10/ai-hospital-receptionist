"""Visit progress, queue, billing, report readiness, consent and simulated notifications."""

import uuid
from datetime import datetime, time, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.db.models import Actor, Appointment, Bill, Consent, Doctor, IdempotencyRecord, Journey, Notification, Report, Slot, Stage
from app.state_machine.journey import move

from . import faults
from .errors import HISError
from .safety_service import assert_mutations_allowed, lock_journey
from .service import IST, _claim_key, _require_verified


async def verified_patient(db: AsyncSession, journey_id: uuid.UUID) -> uuid.UUID:
    journey = await db.get(Journey, journey_id)
    if journey is None:
        raise HISError(404, "JOURNEY_NOT_FOUND")
    return _require_verified(journey)


async def require_self(db: AsyncSession, journey_id: uuid.UUID, patient_id: uuid.UUID) -> None:
    """The verified patient may read only their own record."""
    if await verified_patient(db, journey_id) != patient_id:
        audit.record(db, "CROSS_PATIENT_ACCESS_DENIED", Actor.DETERMINISTIC_RULE, journey_id)
        await db.commit()
        raise HISError(403, "NOT_YOUR_RECORD")


def _when(slot: Slot) -> str:
    local = slot.starts_at.astimezone(IST)
    return f"{local:%A}, {local.day} {local:%B} at {local.hour % 12 or 12}:{local:%M %p}"


async def list_appointments(db: AsyncSession, journey_id: uuid.UUID) -> list[dict[str, Any]]:
    patient_id = await verified_patient(db, journey_id)
    rows = await db.execute(
        select(Appointment, Slot, Doctor).join(Slot, Slot.id == Appointment.slot_id)
        .join(Doctor, Doctor.id == Slot.doctor_id)
        .where(Appointment.patient_id == patient_id, Appointment.status != "CANCELLED")
        .order_by(Slot.starts_at).limit(10)
    )
    return [
        {
            "appointment_id": str(a.id), "status": a.status, "doctor_id": d.id, "doctor_name": d.name,
            "starts_at": s.starts_at.isoformat(), "when": _when(s), "token_number": a.token_number,
        }
        for a, s, d in rows
    ]


async def _own_appointment(db: AsyncSession, journey_id: uuid.UUID, appointment_id: uuid.UUID) -> Appointment:
    patient_id = await verified_patient(db, journey_id)
    appt = await db.get(Appointment, appointment_id)
    if appt is None or appt.patient_id != patient_id:
        raise HISError(404, "APPOINTMENT_NOT_FOUND")
    return appt


async def _same_day_clinic(db: AsyncSession, slot: Slot):
    """Appointments for the same doctor on the same Asia/Kolkata day."""
    start = datetime.combine(slot.starts_at.astimezone(IST).date(), time(), IST)
    return select(Appointment).join(Slot, Slot.id == Appointment.slot_id).where(
        Slot.doctor_id == slot.doctor_id, Slot.starts_at >= start, Slot.starts_at < start + timedelta(days=1)
    )


async def advance(db: AsyncSession, appointment_id: uuid.UUID) -> Appointment:
    """Staff simulation: BOOKED -> CHECKED_IN (token) -> COMPLETED."""
    journey_id = await db.scalar(select(Appointment.journey_id).where(Appointment.id == appointment_id))
    if journey_id is None:
        raise HISError(404, "APPOINTMENT_NOT_FOUND")
    journey = await lock_journey(db, journey_id)
    await assert_mutations_allowed(db, journey)
    appt = await db.get_one(Appointment, appointment_id, with_for_update=True, populate_existing=True)
    slot = await db.get_one(Slot, appt.slot_id)
    if appt.status == "BOOKED":
        # One token sequence per doctor and day; the doctor row serialises check-ins.
        await db.execute(select(Doctor.id).where(Doctor.id == slot.doctor_id).with_for_update())
        clinic = (await _same_day_clinic(db, slot)).subquery()
        appt.token_number = (await db.scalar(select(func.max(clinic.c.token_number))) or 0) + 1
        appt.status = "CHECKED_IN"
        move(db, journey, Stage.IN_HOSPITAL_COORDINATION)
    elif appt.status == "CHECKED_IN":
        appt.status = "COMPLETED"
        move(db, journey, Stage.POST_VISIT_FOLLOWUP)
    else:
        raise HISError(409, "VISIT_ALREADY_COMPLETE")
    audit.record(
        db, "VISIT_ADVANCED", Actor.HUMAN_STAFF, journey_id, appointment_id=appt.id, status=appt.status,
        token_number=appt.token_number, simulated=True,
    )
    await db.commit()
    return appt


async def queue_status(db: AsyncSession, journey_id: uuid.UUID, appointment_id: uuid.UUID) -> dict[str, Any]:
    appt = await _own_appointment(db, journey_id, appointment_id)
    ahead = None
    if appt.status == "CHECKED_IN":
        clinic = (await _same_day_clinic(db, await db.get_one(Slot, appt.slot_id))).subquery()
        ahead = await db.scalar(
            select(func.count()).where(clinic.c.status == "CHECKED_IN", clinic.c.token_number < appt.token_number)
        )
    return {
        "appointment_id": str(appt.id), "status": appt.status, "token_number": appt.token_number, "patients_ahead": ahead
    }


async def billing(db: AsyncSession, patient_id: uuid.UUID) -> dict[str, Any]:
    rows = (await db.scalars(select(Bill).where(Bill.patient_id == patient_id).order_by(Bill.id))).all()
    return {
        "bills": [{"description": b.description, "amount_inr": b.amount_inr, "status": b.status} for b in rows],
        "total_due_inr": sum(b.amount_inr for b in rows if b.status == "DUE"),
    }


async def reports(db: AsyncSession, patient_id: uuid.UUID) -> dict[str, Any]:
    rows = await db.scalars(select(Report).where(Report.patient_id == patient_id).order_by(Report.id))
    return {"reports": [{"name": r.name, "status": r.status} for r in rows], "note": "Readiness only. No results."}


async def grant_notifications(db: AsyncSession, journey_id: uuid.UUID, version: str) -> None:
    journey = await lock_journey(db, journey_id)
    await assert_mutations_allowed(db, journey)
    patient_id = _require_verified(journey)
    db.add(Consent(patient_id=patient_id, journey_id=journey_id, kind="NOTIFICATIONS", version=version))
    audit.record(db, "CONSENT_RECORDED", Actor.DETERMINISTIC_RULE, journey_id, kind="NOTIFICATIONS", consent_version=version, granted=True)
    await db.commit()


async def notify(
    db: AsyncSession, journey_id: uuid.UUID, appointment_id: uuid.UUID, kind: str, key: str
) -> tuple[dict[str, Any], bool]:
    """Write a message to the simulated outbox. The text is built here, never by the LLM."""
    scope = f"notify:{journey_id}"
    if stored := await _claim_key(db, scope, key, {"appointment": appointment_id, "kind": kind}):
        return stored, True
    journey = await lock_journey(db, journey_id)
    await assert_mutations_allowed(db, journey)
    patient_id = _require_verified(journey)
    if not await db.scalar(
        select(Consent.id).where(Consent.patient_id == patient_id, Consent.kind == "NOTIFICATIONS").limit(1)
    ):
        raise HISError(403, "NOTIFICATION_CONSENT_REQUIRED")
    appt = await _own_appointment(db, journey_id, appointment_id)
    slot = await db.get_one(Slot, appt.slot_id)
    doctor = await db.get_one(Doctor, slot.doctor_id)
    body = {
        "APPOINTMENT_CONFIRMATION": f"Your appointment with {doctor.name} is on {_when(slot)}.",
        "POST_VISIT_FOLLOWUP": "Thank you for visiting. Call reception to book a follow-up or ask about bills and reports.",
    }[kind]
    note = Notification(id=uuid.uuid4(), journey_id=journey_id, patient_id=patient_id, kind=kind, body=body)
    db.add(note)
    await db.flush()
    await faults.check("notifications.send")
    out = {"notification_id": str(note.id), "label": "SIMULATED", "kind": kind, "body": body}
    (await db.get_one(IdempotencyRecord, (scope, key))).response = out
    audit.record(db, "NOTIFICATION_SIMULATED", Actor.DETERMINISTIC_RULE, journey_id, kind=kind, simulated=True)
    await db.commit()
    return out, False
