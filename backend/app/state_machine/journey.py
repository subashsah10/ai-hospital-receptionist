"""The seven journey stages and the moves allowed between them.

Escalation is not a stage. It is an overlay (mock_his/safety_service.py) that blocks
routine changes and leaves the stage alone. Call move() with the journey row locked;
Journey.version also rejects a write based on a stale read.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.db.models import Actor, Journey, Stage
from app.mock_his.errors import HISError

S = Stage
ALLOWED: dict[Stage, frozenset[Stage]] = {
    S.INBOUND_TRIAGE: frozenset({S.VERIFYING_OR_REGISTERING, S.PRE_VISIT_INTAKE}),
    S.VERIFYING_OR_REGISTERING: frozenset({S.PRE_VISIT_INTAKE}),
    S.PRE_VISIT_INTAKE: frozenset({S.VERIFYING_OR_REGISTERING, S.APPOINTMENT_ORCHESTRATION}),
    # A declined reschedule stays here, so check-in and completion must be reachable too.
    S.APPOINTMENT_ORCHESTRATION: frozenset(
        {S.CONFIRMED_AND_PREPPED, S.IN_HOSPITAL_COORDINATION, S.POST_VISIT_FOLLOWUP}
    ),
    # Back to orchestration: a reschedule or another booking.
    S.CONFIRMED_AND_PREPPED: frozenset(
        {S.APPOINTMENT_ORCHESTRATION, S.IN_HOSPITAL_COORDINATION, S.POST_VISIT_FOLLOWUP}
    ),
    # To confirmed: staff advanced the visit while the caller was answering a read-back.
    S.IN_HOSPITAL_COORDINATION: frozenset(
        {S.POST_VISIT_FOLLOWUP, S.APPOINTMENT_ORCHESTRATION, S.CONFIRMED_AND_PREPPED}
    ),
    S.POST_VISIT_FOLLOWUP: frozenset(
        {S.APPOINTMENT_ORCHESTRATION, S.CONFIRMED_AND_PREPPED, S.IN_HOSPITAL_COORDINATION}
    ),
}
_IDENTITY = frozenset({S.INBOUND_TRIAGE, S.VERIFYING_OR_REGISTERING, S.PRE_VISIT_INTAKE})


def move(db: AsyncSession, journey: Journey, to: Stage) -> None:
    """Change the stage in the caller's transaction, or refuse."""
    current = Stage(journey.stage)
    if current is to:
        return
    if to not in ALLOWED[current]:
        raise HISError(409, "STAGE_NOT_ALLOWED")
    audit.record(db, "STAGE_CHANGED", Actor.DETERMINISTIC_RULE, journey.id, from_stage=current, to_stage=to)
    journey.stage = to


def move_for_identity(db: AsyncSession, journey: Journey, to: Stage) -> None:
    """Verifying again later in the journey must not undo its progress."""
    if Stage(journey.stage) in _IDENTITY:
        move(db, journey, to)
