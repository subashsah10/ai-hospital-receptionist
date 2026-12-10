"""PostgreSQL schema. This is the single source of truth.

Lock order, everywhere: journey -> appointment -> slots by ascending id.
"""

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, String, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Stage(StrEnum):
    INBOUND_TRIAGE = "INBOUND_TRIAGE"
    VERIFYING_OR_REGISTERING = "VERIFYING_OR_REGISTERING"
    PRE_VISIT_INTAKE = "PRE_VISIT_INTAKE"
    APPOINTMENT_ORCHESTRATION = "APPOINTMENT_ORCHESTRATION"
    CONFIRMED_AND_PREPPED = "CONFIRMED_AND_PREPPED"
    IN_HOSPITAL_COORDINATION = "IN_HOSPITAL_COORDINATION"
    POST_VISIT_FOLLOWUP = "POST_VISIT_FOLLOWUP"


class SafetyState(StrEnum):
    NONE = "NONE"
    HOLD = "HOLD"  # red flag seen in a partial; waiting for the final
    CLARIFYING = "CLARIFYING"  # caller has been asked a direct question


class Actor(StrEnum):
    AI = "AI"
    DETERMINISTIC_RULE = "DETERMINISTIC_RULE"
    HUMAN_STAFF = "HUMAN_STAFF"


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True), dict[str, Any]: JSONB}


def _in(column: str, values: str) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values.split())})"


_uuid_pk = lambda: mapped_column(primary_key=True, default=uuid.uuid4)  # noqa: E731
_now = lambda: mapped_column(server_default=func.now())  # noqa: E731


class Patient(Base):
    __tablename__ = "patients"
    id: Mapped[uuid.UUID] = _uuid_pk()
    uhid: Mapped[str] = mapped_column(String(32), unique=True)
    full_name: Mapped[str] = mapped_column(String(120))
    # Keyed HMAC only; the number itself is never stored. Families share phones.
    phone_hmac: Mapped[str] = mapped_column(String(64), index=True)
    year_of_birth: Mapped[int]
    language: Mapped[str] = mapped_column(String(8), default="en-IN")
    created_at: Mapped[datetime] = _now()


class Journey(Base):
    __tablename__ = "journeys"
    __table_args__ = (
        CheckConstraint(_in("stage", " ".join(Stage)), name="ck_journey_stage"),
        CheckConstraint(_in("safety_state", " ".join(SafetyState)), name="ck_journey_safety_state"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    # Set only by registration or a passed verification, never by lookup.
    patient_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("patients.id"), index=True)
    verified_until: Mapped[datetime | None]
    stage: Mapped[str] = mapped_column(String(40), default=Stage.INBOUND_TRIAGE)
    version: Mapped[int] = mapped_column(default=1)
    safety_state: Mapped[str] = mapped_column(String(16), default=SafetyState.NONE)
    safety_category: Mapped[str | None] = mapped_column(String(40))
    safety_since: Mapped[datetime | None]
    clarify_count: Mapped[int] = mapped_column(default=0, server_default="0")  # times the current question was asked
    routine_confirmed_at: Mapped[datetime | None]  # caller said their heart concern is routine
    created_at: Mapped[datetime] = _now()
    language: Mapped[str] = mapped_column(String(8), default="en-IN", server_default="en-IN")
    __mapper_args__ = {"version_id_col": version}


class Consent(Base):
    __tablename__ = "consents"
    id: Mapped[uuid.UUID] = _uuid_pk()
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    journey_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("journeys.id"))
    kind: Mapped[str] = mapped_column(String(24))
    version: Mapped[str] = mapped_column(String(24))
    granted_at: Mapped[datetime] = _now()


class Department(Base):
    __tablename__ = "departments"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(80))


class Doctor(Base):
    __tablename__ = "doctors"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    department_id: Mapped[int] = mapped_column(ForeignKey("departments.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))


class Slot(Base):
    __tablename__ = "slots"
    __table_args__ = (
        UniqueConstraint("doctor_id", "starts_at", name="uq_slot_doctor_time"),
        CheckConstraint(_in("status", "AVAILABLE BOOKED"), name="ck_slot_status"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id"))
    starts_at: Mapped[datetime] = mapped_column(index=True)
    status: Mapped[str] = mapped_column(String(16), default="AVAILABLE")


class Appointment(Base):
    __tablename__ = "appointments"
    __table_args__ = (
        CheckConstraint(_in("status", "BOOKED CHECKED_IN COMPLETED CANCELLED"), name="ck_appointment_status"),
        # The last line of defence against double booking.
        Index("uq_active_appointment_slot", "slot_id", unique=True, postgresql_where=text("status <> 'CANCELLED'")),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"), index=True)
    journey_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("journeys.id"), index=True)
    slot_id: Mapped[int] = mapped_column(ForeignKey("slots.id"))
    status: Mapped[str] = mapped_column(String(16), default="BOOKED")
    token_number: Mapped[int | None]  # set at check-in
    created_at: Mapped[datetime] = _now()


class PendingAction(Base):
    """A proposed booking or reschedule, tied to exact values that were read back."""

    __tablename__ = "pending_actions"
    __table_args__ = (
        CheckConstraint(_in("kind", "BOOK RESCHEDULE"), name="ck_pending_kind"),
        CheckConstraint(_in("status", "PROPOSED CONFIRMED CONSUMED INVALIDATED"), name="ck_pending_status"),
        Index(
            "uq_live_pending_action", "journey_id", unique=True,
            postgresql_where=text("status IN ('PROPOSED', 'CONFIRMED')"),
        ),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    journey_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("journeys.id"))
    kind: Mapped[str] = mapped_column(String(16))
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"))
    appointment_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("appointments.id"))
    slot_id: Mapped[int] = mapped_column(ForeignKey("slots.id"))
    doctor_id: Mapped[int] = mapped_column(ForeignKey("doctors.id"))
    starts_at: Mapped[datetime]
    status: Mapped[str] = mapped_column(String(16), default="PROPOSED")
    expires_at: Mapped[datetime]
    created_at: Mapped[datetime] = _now()


class VerificationChallenge(Base):
    """The code is derived from the id with a server key, so it is never stored."""

    __tablename__ = "verification_challenges"
    __table_args__ = (CheckConstraint(_in("status", "PENDING PASSED FAILED"), name="ck_challenge_status"),)
    id: Mapped[uuid.UUID] = _uuid_pk()
    journey_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("journeys.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"))
    status: Mapped[str] = mapped_column(String(16), default="PENDING")
    attempts: Mapped[int] = mapped_column(default=0)
    expires_at: Mapped[datetime]
    created_at: Mapped[datetime] = _now()


class Escalation(Base):
    __tablename__ = "escalations"
    __table_args__ = (
        CheckConstraint(_in("status", "OPEN ACKNOWLEDGED CLOSED"), name="ck_escalation_status"),
        CheckConstraint(_in("urgency", "URGENT ROUTINE"), name="ck_escalation_urgency"),
        Index("uq_open_escalation", "journey_id", "urgency", unique=True, postgresql_where=text("status <> 'CLOSED'")),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    journey_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("journeys.id"))
    reason: Mapped[str] = mapped_column(String(40))
    urgency: Mapped[str] = mapped_column(String(16))
    summary: Mapped[str] = mapped_column(String(500))
    status: Mapped[str] = mapped_column(String(16), default="OPEN")
    ack_deadline: Mapped[datetime]
    acknowledged_at: Mapped[datetime | None]
    closed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = _now()


class Bill(Base):
    __tablename__ = "bills"
    __table_args__ = (
        CheckConstraint(_in("status", "DUE PAID"), name="ck_bill_status"),
        UniqueConstraint("patient_id", "description", name="uq_bill"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"))
    description: Mapped[str] = mapped_column(String(80))
    amount_inr: Mapped[int]
    status: Mapped[str] = mapped_column(String(8))


class Report(Base):
    """Readiness only. Results are deliberately not stored, so they cannot be read out or interpreted."""

    __tablename__ = "reports"
    __table_args__ = (
        CheckConstraint(_in("status", "PROCESSING READY"), name="ck_report_status"),
        UniqueConstraint("patient_id", "name", name="uq_report"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"))
    name: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(16))


class Notification(Base):
    """Simulated outbox. Nothing here is ever sent."""

    __tablename__ = "notifications"
    id: Mapped[uuid.UUID] = _uuid_pk()
    journey_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("journeys.id"), index=True)
    patient_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("patients.id"))
    kind: Mapped[str] = mapped_column(String(32))
    body: Mapped[str] = mapped_column(String(500))
    label: Mapped[str] = mapped_column(String(16), default="SIMULATED")
    created_at: Mapped[datetime] = _now()


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"
    scope: Mapped[str] = mapped_column(String(80), primary_key=True)
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    response: Mapped[dict[str, Any] | None]
    created_at: Mapped[datetime] = _now()


class AuditEvent(Base):
    """Append-only: a trigger in the migration rejects UPDATE, DELETE and TRUNCATE."""

    __tablename__ = "audit_events"
    __table_args__ = (CheckConstraint(_in("actor", " ".join(Actor)), name="ck_audit_actor"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # No foreign key: the trail must outlive the rows it describes.
    journey_id: Mapped[uuid.UUID | None] = mapped_column(index=True)
    event_type: Mapped[str] = mapped_column(String(48))
    actor: Mapped[str] = mapped_column(String(24))
    details: Mapped[dict[str, Any]]
    created_at: Mapped[datetime] = _now()
