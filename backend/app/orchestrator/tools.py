"""Tool schemas shown to the LLM, and strict validation of what comes back.

No tool books, moves, registers or sends anything. They look things up or
propose; the server reads proposals back and acts only on the caller's own yes.
"""

from datetime import date
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.rag.knowledge import prep_guides

DEPARTMENTS = {"GENERAL_MEDICINE": 1, "CARDIOLOGY": 2, "ORTHOPAEDICS": 3, "RADIOLOGY": 4}
Procedure = StrEnum("Procedure", {k: k for k in [*prep_guides(), "OTHER"]})


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class FindSlots(Args):
    """Look up free appointment times. The server reads them to the caller. Call it again if they want something different."""

    department: Literal["GENERAL_MEDICINE", "CARDIOLOGY", "ORTHOPAEDICS", "RADIOLOGY"]
    doctor_name: str | None = Field(None, max_length=60, description="Only if the caller named a doctor")
    day: date | None = Field(None, description="YYYY-MM-DD. Leave out if the caller did not give a day")
    part_of_day: Literal["morning", "afternoon", "evening"] | None = None
    exact_time: str | None = Field(
        None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$",
        description="24-hour HH:MM, only if the caller said a clock time such as 4 PM",
    )


class ProposeAppointment(Args):
    """The caller chose one of the times from find_slots. The server reads it back and asks for a yes. This does not book."""

    slot_id: int = Field(description="slot_id from a find_slots result in this call")
    reschedule_appointment_id: str | None = Field(
        None, description="appointment_id from my_appointments, only when moving an existing appointment"
    )


class IdentifyCaller(Args):
    """Find and verify the caller's record by the mobile number they gave. Needed before booking, rescheduling, bills, reports or queue status."""


class RegisterPatient(Args):
    """Prepare a new record when identify_caller found none. The server reads it back and asks for consent."""

    full_name: str = Field(min_length=2, max_length=120)
    year_of_birth: int = Field(ge=1900, le=2026)


class MyAppointments(Args):
    """List the verified caller's own appointments. Call before rescheduling."""


class VisitStatus(Args):
    """Tell the verified caller their token and queue position, or that the visit is complete."""


class BillStatus(Args):
    """Tell the verified caller their own bills."""


class ReportStatus(Args):
    """Tell the verified caller whether their own reports are ready. Never results."""


class PrepGuide(Args):
    """Read the approved preparation guide for a test. Use OTHER if the test is not listed."""

    procedure: Procedure


class SearchKnowledge(Args):
    """Search approved hospital information: hours, visiting, parking, payment, insurance, departments, locations."""

    query: str = Field(min_length=2, max_length=200, description="In English, whatever language the caller uses")


class AnswerUnknown(Args):
    """Use when the passages from search_knowledge do not answer the question."""


class FinishCall(Args):
    """The caller says they need nothing more, or wants to hang up. The server asks before it ends the call."""


class RequestStaff(Args):
    """Ask hospital staff for help. Use URGENT at once if anyone may be in danger or seriously unwell, even if you are unsure."""

    urgency: Literal["URGENT", "ROUTINE"]
    reason: Literal[
        "CHEST_PAIN", "BREATHING", "STROKE", "UNCONSCIOUS", "SEIZURE", "PREGNANCY_BLEEDING", "HEAVY_BLEEDING",
        "ALLERGIC_SWELLING", "POISONING", "SELF_HARM", "DISTRESS", "HUMAN_REQUEST", "MEDICAL_QUESTION",
        "UNKNOWN_QUESTION", "OTHER",
    ]


TOOLS: dict[str, type[Args]] = {
    "find_slots": FindSlots,
    "propose_appointment": ProposeAppointment,
    "identify_caller": IdentifyCaller,
    "register_patient": RegisterPatient,
    "my_appointments": MyAppointments,
    "visit_status": VisitStatus,
    "bill_status": BillStatus,
    "report_status": ReportStatus,
    "prep_guide": PrepGuide,
    "search_knowledge": SearchKnowledge,
    "answer_unknown": AnswerUnknown,
    "finish_call": FinishCall,
    "request_staff": RequestStaff,
}


def declarations() -> list[dict[str, Any]]:
    out = []
    for name, model in TOOLS.items():
        schema = model.model_json_schema()
        description = schema.pop("description")
        out.append({"name": name, "description": description, "parameters": schema})
    return out
