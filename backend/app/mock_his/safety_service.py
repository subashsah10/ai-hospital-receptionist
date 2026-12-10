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
from app.db.models import Actor, Escalation, Journey, PendingAction, SafetyState, Stage
from app.safety.pii_masker import mask_text
from app.safety.red_flag_gate import Answer, Category, Decision, GateResult, Urgency, evaluate, parse_routine, parse_yes_no

from .errors import HISError


MAX_ASKS = 3  # the question, plus at most two repeats
ROUTINE_FOR = timedelta(minutes=30)
_ROUTINE_ALLOWED = (Category.HEART_CONCERN, Category.CHEST_PAIN)


def now() -> datetime:
    return datetime.now(UTC)


def gate(journey: Journey, text: str) -> GateResult:
    """The rules, without asking again about a heart concern the caller has already called routine."""
    result = evaluate(text)
    said = journey.routine_confirmed_at
    if result.category is Category.HEART_CONCERN and said and now() - said < ROUTINE_FOR:
        return GateResult(Decision.CLEAR)
    return result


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


async def invalidate_pending(db: AsyncSession, journey_id: uuid.UUID) -> int:
    live = (
        await db.scalars(
            select(PendingAction).where(
                PendingAction.journey_id == journey_id, PendingAction.status.in_(("PROPOSED", "CONFIRMED"))
            )
        )
    ).all()
    for action in live:
        action.status = "INVALIDATED"
    return len(live)


_DOING = {
    Stage.INBOUND_TRIAGE: "at the start of the call",
    Stage.VERIFYING_OR_REGISTERING: "while being identified",
    Stage.PRE_VISIT_INTAKE: "after being identified, before choosing a time",
    Stage.APPOINTMENT_ORCHESTRATION: "while choosing an appointment",
    Stage.CONFIRMED_AND_PREPPED: "with an appointment already booked",
    Stage.IN_HOSPITAL_COORDINATION: "while checked in at the hospital",
    Stage.POST_VISIT_FOLLOWUP: "after a completed visit",
}


def _summary(journey: Journey, stopped: int) -> str:
    """Facts staff can act on. The caller's words are not included."""
    known = journey.verified_until is not None and journey.verified_until > now()
    parts = [f"Raised {_DOING[Stage(journey.stage)]}.", "Caller verified." if known else "Caller not identified."]
    if stopped:
        parts.append("A booking in progress was stopped; nothing was booked or changed.")
    return " ".join(parts)


async def escalate_locked(
    db: AsyncSession, journey: Journey, reason: str, urgency: Urgency, actor: Actor, summary: str = ""
) -> Escalation:
    """Open an escalation, or return the one already open at this urgency."""
    existing = await db.scalar(
        select(Escalation).where(
            Escalation.journey_id == journey.id, Escalation.urgency == urgency, Escalation.status != "CLOSED"
        )
    )
    stopped = 0
    if urgency is Urgency.URGENT:
        journey.safety_state, journey.safety_category, journey.safety_since = SafetyState.NONE, None, None
        stopped = await invalidate_pending(db, journey.id)
    if existing:
        audit.record(db, "ESCALATION_REPEATED", actor, journey.id, escalation_id=existing.id, reason=reason)
        return existing
    esc = Escalation(
        id=uuid.uuid4(),
        journey_id=journey.id,
        reason=reason,
        urgency=urgency,
        summary=mask_text(summary or _summary(journey, stopped))[:500],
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
    db: AsyncSession, journey_id: uuid.UUID, text: str, is_partial: bool, heard_question: bool = True
) -> tuple[GateResult, Escalation | None]:
    """Run the gate on one transcript chunk and apply its result. Commits.

    heard_question is False when the caller began these words before our question was
    played. They cannot be an answer to it, so it is asked again.
    """
    result = evaluate(text)
    urgent = result.decision is Decision.ESCALATE and result.urgency is Urgency.URGENT
    if is_partial and not urgent:
        return result, None  # the final transcript decides

    journey = await lock_journey(db, journey_id)
    state = journey.safety_state
    result = gate(journey, text)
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
    elif state == SafetyState.CLARIFYING:
        category = journey.safety_category
        answer = _read_answer(category, text, result) if heard_question else Answer.SOFT
        if answer is Answer.ROUTINE:
            _release(db, journey)
            result = GateResult(Decision.CLEAR)
        elif answer is Answer.SOFT and journey.clarify_count < MAX_ASKS:
            journey.clarify_count += 1
            journey.safety_since = now()
            audit.record(db, "SAFETY_CLARIFY", rule, journey_id, category=category, count=journey.clarify_count)
            result = GateResult(Decision.CLARIFY, Category(category), Urgency.URGENT)
        else:
            esc = await escalate_locked(db, journey, category, Urgency.URGENT, rule)
            result = GateResult(Decision.ESCALATE, Category(category), Urgency.URGENT)
    elif state == SafetyState.HOLD or result.decision is Decision.CLARIFY:
        # Negated, or the final dropped what the partial heard. Ask directly.
        category = result.category or journey.safety_category
        journey.safety_state = SafetyState.CLARIFYING
        journey.safety_category, journey.safety_since, journey.clarify_count = category, now(), 1
        audit.record(db, "SAFETY_CLARIFY", rule, journey_id, category=category, count=1)
        result = GateResult(Decision.CLARIFY, Category(category), Urgency.URGENT)

    await db.commit()
    return result, esc


def _read_answer(category: str, text: str, result: GateResult) -> Answer:
    if parse_yes_no(text) is False:
        return Answer.ROUTINE
    if category in _ROUTINE_ALLOWED:
        answer = parse_routine(text)
        if answer is Answer.UNCLEAR and category == Category.HEART_CONCERN and _only_repeats(text, result):
            return Answer.SOFT
        return answer
    return Answer.ROUTINE if result.negated else Answer.UNCLEAR  # "no, I am not having a seizure"


def _only_repeats(text: str, result: GateResult) -> bool:
    """ "I told you, I have a heart problem": no symptom, no yes, no doubt. Worth one more question."""
    return result.category is Category.HEART_CONCERN and parse_routine(f"no {text}") is Answer.ROUTINE


def _release(db: AsyncSession, journey: Journey) -> None:
    if journey.safety_category in _ROUTINE_ALLOWED:
        journey.routine_confirmed_at = now()
    audit.record(
        db, "SAFETY_CLARIFIED_NEGATIVE", Actor.DETERMINISTIC_RULE, journey.id, category=journey.safety_category
    )
    journey.safety_state, journey.safety_category, journey.safety_since = SafetyState.NONE, None, None
    journey.clarify_count = 0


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
