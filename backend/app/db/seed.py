"""Synthetic seed data. Every person, number and id here is fictional.

    python -m app.db.seed      (from backend/; safe to run again)
"""

import asyncio
import uuid
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Appointment, Bill, Department, Doctor, Journey, Patient, Report, Slot, Stage
from app.db.session import make_engine, make_sessionmaker
from app.security import phone_hmac

IST = ZoneInfo("Asia/Kolkata")

DEPARTMENTS = [
    (1, "GENERAL_MEDICINE", "General Medicine"),
    (2, "CARDIOLOGY", "Cardiology"),
    (3, "ORTHOPAEDICS", "Orthopaedics"),
    (4, "RADIOLOGY", "Radiology"),
]
DOCTORS = [
    (1, 1, "Dr. Demo Meera Iyer"),
    (2, 1, "Dr. Demo Arjun Rao"),
    (3, 2, "Dr. Demo Kavita Menon"),
    (4, 3, "Dr. Demo Sanjay Kulkarni"),
    (5, 4, "Dr. Demo Farah Khan"),
]
# 00000 prefixes cannot be real Indian mobile numbers.
PATIENTS = [
    ("UHID-DEMO-0001", "Demo Asha Verma", "+910000000001", 1984, "en-IN"),
    ("UHID-DEMO-0002", "Demo Ravi Sharma", "+910000000002", 1972, "hi-IN"),
    ("UHID-DEMO-0003", "Demo Neha Gupta", "+910000000003", 1995, "hi-IN"),
    # Easy to say aloud in the demo. Indian mobile numbers never start with 1.
    ("UHID-DEMO-0004", "Demo Priya Nair", "+911234512345", 1988, "en-IN"),
]
SLOT_TIMES = [time(10), time(10, 30), time(11), time(11, 30), time(16), time(16, 30), time(17)]


async def seed(db: AsyncSession, days: int = 7) -> None:
    async def add(model, rows):
        await db.execute(insert(model).values(rows).on_conflict_do_nothing())

    await add(Department, [dict(id=i, code=c, name=n) for i, c, n in DEPARTMENTS])
    await add(Doctor, [dict(id=i, department_id=d, name=n) for i, d, n in DOCTORS])
    await add(
        Patient,
        [
            dict(uhid=u, full_name=n, phone_hmac=phone_hmac(p), year_of_birth=y, language=lang)
            for u, n, p, y, lang in PATIENTS
        ],
    )
    ids = dict((await db.execute(select(Patient.uhid, Patient.id))).all())
    first, second, spoken = ids["UHID-DEMO-0001"], ids["UHID-DEMO-0002"], ids["UHID-DEMO-0004"]
    await add(
        Bill,
        [
            dict(patient_id=first, description="General Medicine consultation", amount_inr=600, status="PAID"),
            dict(patient_id=first, description="Ultrasound abdomen", amount_inr=1400, status="DUE"),
            dict(patient_id=second, description="Cardiology consultation", amount_inr=900, status="DUE"),
            dict(patient_id=spoken, description="Cardiology consultation", amount_inr=800, status="DUE"),
        ],
    )
    await add(
        Report,
        [
            dict(patient_id=first, name="Complete blood count", status="READY"),
            dict(patient_id=first, name="Ultrasound abdomen", status="PROCESSING"),
            dict(patient_id=second, name="Lipid profile", status="READY"),
            dict(patient_id=spoken, name="Complete blood count", status="READY"),
        ],
    )
    today = datetime.now(IST).date()
    await add(
        Slot,
        [
            dict(doctor_id=doc, starts_at=datetime.combine(today + timedelta(days=d), t, IST).astimezone(UTC))
            for doc, _, _ in DOCTORS
            for d in range(1, days + 1)
            for t in SLOT_TIMES
        ],
    )
    await db.commit()


async def demo_appointment(db: AsyncSession) -> None:
    """Demo only: the returning patient (12345 12345) always has a cardiology visit to move."""
    patient = await db.scalar(select(Patient).where(Patient.uhid == "UHID-DEMO-0004"))
    booked = select(Appointment.id).where(Appointment.patient_id == patient.id, Appointment.status == "BOOKED")
    if await db.scalar(booked.limit(1)):
        return
    free = select(Slot).where(Slot.doctor_id == 3, Slot.status == "AVAILABLE").order_by(Slot.starts_at.desc())
    slot = await db.scalar(free.limit(1).with_for_update())
    journey = Journey(id=uuid.uuid4(), patient_id=patient.id, stage=Stage.CONFIRMED_AND_PREPPED)
    db.add(journey)
    await db.flush()
    db.add(Appointment(patient_id=patient.id, journey_id=journey.id, slot_id=slot.id, status="BOOKED"))
    slot.status = "BOOKED"
    await db.commit()


async def main() -> None:
    engine = make_engine(get_settings().database_url)
    async with make_sessionmaker(engine)() as db:
        await seed(db)
        await demo_appointment(db)
    await engine.dispose()
    print("Seeded synthetic data.")


if __name__ == "__main__":
    asyncio.run(main())
