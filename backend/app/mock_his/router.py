"""Mock Hospital Information System, /api/his/v1. Synthetic data only."""

import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Department, Escalation, Journey, Notification, VerificationChallenge
from app.safety.red_flag_gate import Category, Decision, Urgency
from app.security import normalise_phone, otp_code, require_service, require_staff

from . import faults, safety_service, service, visit_service
from .errors import HISError
from .safety_service import now


async def get_db(request: Request):
    async with request.app.state.sessionmaker() as db:
        yield db  # closing without commit rolls back


def fault(point: str):
    async def dep() -> None:
        await faults.check(point)

    return Depends(dep)


DB = Annotated[AsyncSession, Depends(get_db)]
IdemKey = Annotated[str, Header(alias="Idempotency-Key", min_length=8, max_length=80)]
Utterance = Annotated[str, Field(max_length=2000)]
router = APIRouter(prefix="/api/his/v1", dependencies=[Depends(require_service)], tags=["mock-his"])
staff = APIRouter(prefix="/api/his/v1", dependencies=[Depends(require_staff)], tags=["staff"])


class In(BaseModel):
    # hide_input keeps rejected names, phones and codes out of error text.
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Identifier(In):
    journey_id: uuid.UUID
    phone: str | None = None
    uhid: str | None = Field(None, max_length=32)

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str | None) -> str | None:
        return normalise_phone(v) if v else None

    @model_validator(mode="after")
    def _one(self):
        if not (self.phone or self.uhid):
            raise ValueError("phone or uhid is required")
        return self


class RegisterIn(In):
    journey_id: uuid.UUID
    full_name: str = Field(min_length=2, max_length=120)
    phone: str
    year_of_birth: int = Field(ge=1900, le=2026)
    language: Literal["en-IN", "hi-IN"] = "en-IN"
    consent_granted: Literal[True]
    consent_version: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9.-]{0,23}$")
    read_back_confirmed: Literal[True]

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        return normalise_phone(v)


class VerifyIn(In):
    journey_id: uuid.UUID
    challenge_id: uuid.UUID
    code: str = Field(pattern=r"^[0-9]{6}$")


class ProposeIn(In):
    journey_id: uuid.UUID
    slot_id: int
    appointment_id: uuid.UUID | None = None


class ConfirmIn(In):
    journey_id: uuid.UUID
    utterance: Utterance


class CommitIn(In):
    journey_id: uuid.UUID
    pending_action_id: uuid.UUID
    latest_utterance: Utterance


class UtteranceIn(In):
    journey_id: uuid.UUID
    text: Utterance
    is_partial: bool
    heard_question: bool = Field(True, description="False if these words began before our question was played")


class HandoffIn(In):
    journey_id: uuid.UUID
    reason: Category | Literal["HIS_FAILURE", "MEDICAL_QUESTION", "UNKNOWN_QUESTION", "OTHER"]
    urgency: Urgency
    summary: str = Field("", max_length=500)


class ConsentIn(In):
    journey_id: uuid.UUID
    granted: Literal[True]
    version: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9.-]{0,23}$")


class NotifyIn(In):
    journey_id: uuid.UUID
    appointment_id: uuid.UUID
    kind: Literal["APPOINTMENT_CONFIRMATION", "POST_VISIT_FOLLOWUP"]


class FaultIn(In):
    point: str
    mode: faults.Mode = "error"
    count: int = Field(1, ge=1, le=20)


class AppointmentOut(BaseModel):
    appointment_id: uuid.UUID
    slot_id: int
    doctor_id: int
    starts_at: AwareDatetime
    status: str
    replayed: bool


class EscalationOut(BaseModel):
    escalation_id: uuid.UUID
    journey_id: uuid.UUID
    reason: str
    urgency: str
    status: str
    summary: str
    timed_out: bool = Field(description="Still unacknowledged after the deadline")
    transfer: Literal["SIMULATED_REQUEST_NOT_CONNECTED"] = "SIMULATED_REQUEST_NOT_CONNECTED"

    @classmethod
    def of(cls, e: Escalation) -> "EscalationOut":
        return cls(
            escalation_id=e.id, journey_id=e.journey_id, reason=e.reason, urgency=e.urgency, status=e.status,
            summary=e.summary, timed_out=e.status == "OPEN" and e.ack_deadline <= now(),
        )


# --- journeys and safety -----------------------------------------------------


@router.post("/journeys", status_code=201)
async def create_journey(db: DB):
    j = await service.create_journey(db)
    return {"journey_id": j.id, "stage": j.stage, "version": j.version}


@router.get("/journeys/{journey_id}")
async def get_journey(journey_id: uuid.UUID, db: DB):
    j = await db.get(Journey, journey_id)
    if j is None:
        raise HISError(404, "JOURNEY_NOT_FOUND")
    return {
        "journey_id": j.id, "stage": j.stage, "version": j.version, "safety_state": j.safety_state,
        "patient_id": j.patient_id,
        "verified": bool(j.verified_until and j.verified_until > now()),
        "urgent_escalation_active": await safety_service.open_urgent(db, j.id) is not None,
    }


@router.post("/safety/utterance")
async def safety_utterance(body: UtteranceIn, db: DB):
    """Run the red-flag gate on one transcript chunk. Call this before any LLM or tool."""
    result, esc = await safety_service.process_utterance(
        db, body.journey_id, body.text, body.is_partial, body.heard_question
    )
    return {
        "decision": result.decision, "category": result.category, "urgency": result.urgency,
        "interrupt_speech": result.decision is Decision.ESCALATE,
        "escalation": EscalationOut.of(esc) if esc else None,
    }


# --- identity ----------------------------------------------------------------


@router.post("/patients/lookup", dependencies=[fault("patients.lookup")])
async def lookup(body: Identifier, db: DB):
    """Locates a candidate record. Does not authenticate and returns no patient data."""
    found = await service.lookup(db, body.journey_id, body.phone, body.uhid)
    return {"candidate_found": found, "verification_required": True}


@router.post("/patients/register", status_code=201, dependencies=[fault("patients.register")])
async def register(body: RegisterIn, db: DB):
    p = await service.register(
        db, body.journey_id, full_name=body.full_name, phone=body.phone, year_of_birth=body.year_of_birth,
        language=body.language, consent_version=body.consent_version,
    )
    return {"patient_id": p.id, "uhid": p.uhid}


@router.post("/verification/challenge", status_code=201, dependencies=[fault("verification.challenge")])
async def challenge(body: Identifier, db: DB):
    ch = await service.challenge(db, body.journey_id, body.phone, body.uhid)
    return {"challenge_id": ch.id, "expires_at": ch.expires_at, "delivery": "SIMULATED"}


@router.post("/verification/verify", dependencies=[fault("verification.verify")])
async def verify(body: VerifyIn, db: DB):
    await service.verify(db, body.journey_id, body.challenge_id, body.code)
    return {"verified": True}


@router.get("/demo/inbox/{challenge_id}")
async def demo_inbox(challenge_id: uuid.UUID, db: DB):
    """Demo only: the simulated SMS pane. Its content must never reach the LLM, logs or dashboard."""
    if not get_settings().is_demo:
        raise HISError(404, "NOT_FOUND")
    ch = await db.get(VerificationChallenge, challenge_id)
    if ch is None or ch.status != "PENDING" or ch.expires_at <= now():
        raise HISError(404, "CHALLENGE_NOT_FOUND")
    return {"label": "SIMULATED SMS", "code": otp_code(ch.id)}


# --- scheduling --------------------------------------------------------------


@router.get("/departments", dependencies=[fault("departments.list")])
async def departments(db: DB):
    rows = await db.scalars(select(Department).order_by(Department.id))
    return [{"department_id": d.id, "code": d.code, "name": d.name} for d in rows]


@router.get("/doctors/availability", dependencies=[fault("doctors.availability")])
async def availability(
    request: Request, db: DB, department_id: int | None = None, doctor_id: int | None = None,
    on: Annotated[date | None, Query(description="Calendar day in Asia/Kolkata")] = None,
    journey_id: uuid.UUID | None = None, limit: Annotated[int, Query(ge=1, le=300)] = 10,
):
    start = datetime.combine(on, time(), service.IST).astimezone(UTC) if on else now()
    end = start + timedelta(days=1 if on else 14)
    rows = await service.available_slots(
        db, department_id=department_id, doctor_id=doctor_id, start=start, end=end, limit=limit + 20
    )
    held = await request.app.state.holds.held_by_others([s.id for s, _ in rows], journey_id)
    return [
        {"slot_id": s.id, "doctor_id": d.id, "doctor_name": d.name, "starts_at": s.starts_at}
        for s, d in rows if s.id not in held
    ][:limit]


@router.post("/pending-actions", status_code=201, dependencies=[fault("actions.propose")])
async def propose(body: ProposeIn, request: Request, db: DB):
    """Propose a booking or reschedule. `read_back` must be spoken to the caller."""
    action, read_back = await service.propose(db, body.journey_id, body.slot_id, body.appointment_id)
    await request.app.state.holds.hold(body.slot_id, body.journey_id)
    return {"pending_action_id": action.id, "read_back": read_back, "expires_at": action.expires_at}


@router.post("/pending-actions/{action_id}/confirm", dependencies=[fault("actions.confirm")])
async def confirm(action_id: uuid.UUID, body: ConfirmIn, db: DB):
    """Takes the caller's actual words. Only an unambiguous yes confirms."""
    action = await service.confirm(db, body.journey_id, action_id, body.utterance)
    return {"pending_action_id": action.id, "status": action.status}


@router.post("/appointments/book", response_model=AppointmentOut, dependencies=[fault("appointments.book")])
async def book(body: CommitIn, key: IdemKey, db: DB):
    result, replayed = await service.book(db, body.journey_id, body.pending_action_id, body.latest_utterance, key)
    return {**result, "replayed": replayed}


@router.patch(
    "/appointments/{appointment_id}/reschedule", response_model=AppointmentOut,
    dependencies=[fault("appointments.reschedule")],
)
async def reschedule(appointment_id: uuid.UUID, body: CommitIn, key: IdemKey, db: DB):
    result, replayed = await service.reschedule(
        db, body.journey_id, appointment_id, body.pending_action_id, body.latest_utterance, key
    )
    return {**result, "replayed": replayed}


# --- visit, billing, reports, notifications ----------------------------------


@router.get("/appointments", dependencies=[fault("appointments.list")])
async def appointments(journey_id: uuid.UUID, db: DB):
    """The verified patient's own appointments."""
    return await visit_service.list_appointments(db, journey_id)


@router.get("/queue/status/{appointment_id}", dependencies=[fault("queue.status")])
async def queue_status(appointment_id: uuid.UUID, journey_id: uuid.UUID, db: DB):
    return await visit_service.queue_status(db, journey_id, appointment_id)


@router.get("/billing/status/{patient_id}", dependencies=[fault("billing.status")])
async def billing_status(patient_id: uuid.UUID, journey_id: uuid.UUID, db: DB):
    await visit_service.require_self(db, journey_id, patient_id)
    return await visit_service.billing(db, patient_id)


@router.get("/reports/status/{patient_id}", dependencies=[fault("reports.status")])
async def report_status(patient_id: uuid.UUID, journey_id: uuid.UUID, db: DB):
    """Readiness only. Results are not stored in this system."""
    await visit_service.require_self(db, journey_id, patient_id)
    return await visit_service.reports(db, patient_id)


@router.post("/consents/notifications", status_code=201)
async def notification_consent(body: ConsentIn, db: DB):
    await visit_service.grant_notifications(db, body.journey_id, body.version)
    return {"granted": True, "version": body.version}


@router.post("/notifications/send", status_code=201)
async def send_notification(body: NotifyIn, key: IdemKey, db: DB):
    """Stores a message in the simulated outbox. Nothing is sent to anyone."""
    out, replayed = await visit_service.notify(db, body.journey_id, body.appointment_id, body.kind, key)
    return {**out, "replayed": replayed}


@router.get("/notifications")
async def notifications(journey_id: uuid.UUID, db: DB):
    rows = await db.scalars(
        select(Notification).where(Notification.journey_id == journey_id).order_by(Notification.created_at)
    )
    return [{"notification_id": n.id, "label": n.label, "kind": n.kind, "body": n.body} for n in rows]


@staff.post("/appointments/{appointment_id}/advance-stage", dependencies=[fault("appointments.advance")])
async def advance_stage(appointment_id: uuid.UUID, db: DB):
    """Simulates the visit: check-in with a token, then visit complete."""
    a = await visit_service.advance(db, appointment_id)
    return {"appointment_id": a.id, "status": a.status, "token_number": a.token_number, "simulated": True}


# --- escalation --------------------------------------------------------------


@router.post("/escalations/handoff", status_code=201, response_model=EscalationOut)
async def handoff(body: HandoffIn, db: DB):
    """Creates a handoff request. It does not connect the caller to anyone."""
    return EscalationOut.of(
        await safety_service.handoff(db, body.journey_id, body.reason, body.urgency, body.summary)
    )


@router.get("/escalations/{escalation_id}", response_model=EscalationOut)
async def get_escalation(escalation_id: uuid.UUID, db: DB):
    esc = await db.get(Escalation, escalation_id)
    if esc is None:
        raise HISError(404, "ESCALATION_NOT_FOUND")
    return EscalationOut.of(esc)


@staff.post("/escalations/{escalation_id}/acknowledge", response_model=EscalationOut)
async def acknowledge(escalation_id: uuid.UUID, db: DB):
    return EscalationOut.of(await safety_service.staff_update(db, escalation_id, close=False))


@staff.post("/escalations/{escalation_id}/close", response_model=EscalationOut)
async def close(escalation_id: uuid.UUID, db: DB):
    """Staff only. Closing an urgent escalation lets routine actions resume."""
    return EscalationOut.of(await safety_service.staff_update(db, escalation_id, close=True))


@staff.post("/admin/fault-inject")
async def fault_inject(body: FaultIn):
    if not get_settings().is_demo:
        raise HISError(404, "NOT_FOUND")
    faults.set_fault(body.point, body.mode, body.count)
    return {"point": body.point, "mode": body.mode, "count": body.count}


@staff.delete("/admin/fault-inject", status_code=204)
async def fault_clear():
    faults.clear()
