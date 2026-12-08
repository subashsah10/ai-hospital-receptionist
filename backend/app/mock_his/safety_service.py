"""Safety overlay on a journey: holds, clarification and escalations.

Escalation never changes journey.stage. Every function that changes safety
state locks the journey row, the same lock a booking takes first.
"""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import audit
from app.config import get_settings
from app.db.models import Actor, Escalation, Journey, PendingAction, SafetyState
from app.safety.pii_masker import mask_text
from app.safety.red_flag_gate import Decision, GateResult, Urgency, evaluate, parse_yes_no

from .errors import HISError


def now() -> datetime:
    return datetime.now(UTC)


async def lock_journey(db: AsyncSession, journey_id: uuid.UUID) -> Journey:
    j = await db.scalar(
        select(Journey).where(Journey.id == journey_id).with_for_update().execution_options(populate_existing=True)
    )
    if j is None:
        raise HISError(404, "JOURNEY_NOT_FOUND")
    return j


async def open_urgent(db: AsyncSession, journey_id: uuid.UUID) -> Escalation | None:
    return await db.scalar(
        select(Escalation).where(
            Escalation.journey_id == journey_id, Escalation.urgency == Urgency.URGENT, Escalation.status != "CLOSED"
        )
    )


async def assert_mutations_allowed(db: AsyncSession, journey: Journey) -> None:
    """Call with the journey locked."""
    if await open_urgent(db, journey.id):
        raise HISError(423, "URGENT_ESCALATION_ACTIVE")
    if journey.safety_state != SafetyState.NONE:
        raise HISError(423, "SAFETY_CHECK_IN_PROGRESS")


async def invalidate_pending(db: AsyncSession, journey_id: uuid.UUID) -> None:
    for action in await db.scalars(
        select(PendingAction).where(
            PendingAction.journey_id == journey_id, PendingAction.status.in_(("PROPOSED", "CONFIRMED"))
        )
    ):
        action.status = "INVALIDATED"


async def escalate_locked(
    db: AsyncSession, journey: Journey, reason: str, urgency: Urgency, actor: Actor, summary: str = ""
) -> Escalation:
    """Open an escalation, or return the one already open at this urgency."""
    existing = await db.scalar(
        select(Escalation).where(
            Escalation.journey_id == journey.id, Escalation.urgency == urgency, Escalation.status != "CLOSED"
        )
    )
    if urgency is Urgency.URGENT:
        journey.safety_state, journey.safety_category, journey.safety_since = SafetyState.NONE, None, None
        await invalidate_pending(db, journey.id)
    if existing:
        audit.record(db, "ESCALATION_REPEATED", actor, journey.id, escalation_id=existing.id, reason=reason)
        return existing
    esc = Escalation(
        id=uuid.uuid4(),
        journey_id=journey.id,
        reason=reason,
        urgency=urgency,
        summary=mask_text(summary or f"Reason {reason}. Journey stage {journey.stage}.")[:500],
        status="OPEN",
        ack_deadline=now() + timedelta(seconds=get_settings().escalation_ack_timeout_s),
    )
    db.add(esc)
    audit.record(
        db, "ESCALATION_OPENED", actor, journey.id,
        escalation_id=esc.id, reason=reason, urgency=urgency, stage=journey.stage, simulated=True,
    )
    return esc


async def process_utterance(
    db: AsyncSession, journey_id: uuid.UUID, text: str, is_partial: bool
) -> tuple[GateResult, Escalation | None]:
    """Run the gate on one transcript chunk and apply its result. Commits."""
    result = evaluate(text)
    urgent = result.decision is Decision.ESCALATE and result.urgency is Urgency.URGENT
    if is_partial and not urgent:
        return result, None  # the final transcript decides

    journey = await lock_journey(db, journey_id)
    state = journey.safety_state
    esc: Escalation | None = None
    rule = Actor.DETERMINISTIC_RULE

    if is_partial:
        if state == SafetyState.NONE and not await open_urgent(db, journey_id):
            journey.safety_state = SafetyState.HOLD
            journey.safety_category, journey.safety_since = result.category, now()
            audit.record(db, "SAFETY_HOLD", rule, journey_id, category=result.category, is_partial=True)
    elif result.decision is Decision.ESCALATE:
        # Asking for a person while a red flag is unresolved is urgent.
        urgency = Urgency.URGENT if state != SafetyState.NONE else result.urgency
        esc = await escalate_locked(db, journey, result.category, urgency, rule)
    elif state == SafetyState.CLARIFYING and result.negated:
        _release(db, journey)  # a second explicit denial: "no, I don't have chest pain"
        result = GateResult(Decision.CLEAR)
    elif state == SafetyState.CLARIFYING:
        if parse_yes_no(text) is False:
            _release(db, journey)
        else:
            category = journey.safety_category
            esc = await escalate_locked(db, journey, category, Urgency.URGENT, rule)
            result = GateResult(Decision.ESCALATE, category, Urgency.URGENT)
    elif state == SafetyState.HOLD or result.decision is Decision.CLARIFY:
        # Negated, or the final dropped what the partial heard. Ask directly.
        category = result.category or journey.safety_category
        journey.safety_state = SafetyState.CLARIFYING
        journey.safety_category, journey.safety_since = category, now()
        audit.record(db, "SAFETY_CLARIFY", rule, journey_id, category=category)
        result = GateResult(Decision.CLARIFY, category, Urgency.URGENT)

    await db.commit()
    return result, esc


def _release(db: AsyncSession, journey: Journey) -> None:
    audit.record(
        db, "SAFETY_CLARIFIED_NEGATIVE", Actor.DETERMINISTIC_RULE, journey.id, category=journey.safety_category
    )
    journey.safety_state, journey.safety_category, journey.safety_since = SafetyState.NONE, None, None


async def escalate_expired_holds(db: AsyncSession) -> int:
    """A hold whose final transcript never arrived becomes an escalation. Commits."""
    cutoff = now() - timedelta(seconds=get_settings().safety_hold_timeout_s)
    ids = list(
        await db.scalars(
            select(Journey.id).where(Journey.safety_state == SafetyState.HOLD, Journey.safety_since < cutoff)
        )
    )
    await db.rollback()
    count = 0
    for journey_id in ids:
        journey = await lock_journey(db, journey_id)
        if journey.safety_state == SafetyState.HOLD and journey.safety_since < cutoff:
            await escalate_locked(
                db, journey, journey.safety_category, Urgency.URGENT, Actor.DETERMINISTIC_RULE
            )
            count += 1
        await db.commit()
    return count


async def handoff(
    db: AsyncSession, journey_id: uuid.UUID, reason: str, urgency: Urgency, summary: str
) -> Escalation:
    journey = await lock_journey(db, journey_id)
    esc = await escalate_locked(db, journey, reason, urgency, Actor.AI, summary)
    await db.commit()
    return esc


async def staff_update(db: AsyncSession, escalation_id: uuid.UUID, close: bool) -> Escalation:
    journey_id = await db.scalar(select(Escalation.journey_id).where(Escalation.id == escalation_id))
    if journey_id is None:
        raise HISError(404, "ESCALATION_NOT_FOUND")
    await lock_journey(db, journey_id)
    esc = await db.get_one(Escalation, escalation_id, populate_existing=True)
    if esc.status == "CLOSED":
        raise HISError(409, "ESCALATION_CLOSED")
    if close:
        esc.status, esc.closed_at = "CLOSED", now()
        audit.record(db, "ESCALATION_CLOSED", Actor.HUMAN_STAFF, journey_id, escalation_id=esc.id)
    elif esc.status == "OPEN":
        esc.status, esc.acknowledged_at = "ACKNOWLEDGED", now()
        audit.record(db, "ESCALATION_ACKNOWLEDGED", Actor.HUMAN_STAFF, journey_id, escalation_id=esc.id)
    await db.commit()
    return esc
