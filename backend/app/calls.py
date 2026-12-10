"""API for the caller's screen and the voice worker, and the staff dashboard feed."""

import asyncio
import hmac
import json
import uuid
from datetime import timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from livekit import api as livekit
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from app import audit, events
from app.config import get_settings
from app.db.models import Actor, Appointment, AuditEvent, Doctor, Escalation, Journey, Patient, Slot
from app.mock_his.router import DB, EscalationOut
from app.mock_his.safety_service import now
from app.orchestrator.engine import Engine, Session, Turn
from app.orchestrator.his_client import HISFailure, HISRefused
from app.safety.pii_masker import mask_name
from app.security import require_service, require_staff

calls = APIRouter(prefix="/api/calls", tags=["calls"])
staff = APIRouter(prefix="/api/staff", dependencies=[Depends(require_staff)], tags=["staff"])
ws = APIRouter()


class In(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class StartIn(In):
    language: Literal["en", "hi"] = "en"


class TextIn(In):
    text: str = Field(min_length=1, max_length=2000)
    heard_reply: bool = Field(True, description="False if the caller began speaking before our last reply was played")


class CodeIn(In):
    code: str = Field(pattern=r"^[0-9]{6}$")


class TimingIn(In):
    """One voice turn. total_ms is from the end of the caller's speech to sound in their browser."""

    stt_partial_ms: int | None = None
    stt_final_ms: int | None = None
    safety_ms: int | None = None
    llm_ms: int | None = None
    tool_ms: int | None = None
    turn_ms: int | None = None
    tts_ms: int | None = None
    total_ms: int | None = None
    interrupted: bool = False


AGENT_NAME = "receptionist"


def _voice_access(s: Session) -> dict[str, str]:
    """A short-lived token for one room. Joining also calls the voice worker to it."""
    cfg = get_settings()
    job = json.dumps({"call_id": s.journey_id, "call_token": s.token})
    token = (
        livekit.AccessToken(cfg.livekit_api_key, cfg.livekit_api_secret.get_secret_value())
        .with_identity("caller")
        .with_ttl(timedelta(minutes=10))
        .with_grants(livekit.VideoGrants(room_join=True, room=s.journey_id))
        .with_room_config(
            livekit.RoomConfiguration(agents=[livekit.RoomAgentDispatch(agent_name=AGENT_NAME, metadata=job)])
        )
    )
    return {"url": cfg.livekit_url, "token": token.to_jwt()}


def make_recorder(sessionmaker: Any):
    """Writes one turn's tool, citation and timing events. No caller words are included."""

    async def record_turn(journey_id: str, turn: Turn) -> None:
        jid = uuid.UUID(journey_id)
        async with sessionmaker() as db:
            for t in turn.tools:
                audit.record(db, "TOOL_CALLED", Actor.AI, jid, **t)
            for doc_id in turn.citations:
                audit.record(db, "KNOWLEDGE_CITED", Actor.AI, jid, doc_id=doc_id)
            audit.record(
                db, "TURN_COMPLETED", Actor.AI if turn.source == "AI" else Actor.DETERMINISTIC_RULE, jid,
                source=turn.source, language=turn.language, duration_ms=turn.spans_ms.get("total"),
                llm_ms=turn.spans_ms.get("llm"),
            )
            await db.commit()

    return record_turn


def _engine(request: Request) -> Engine:
    return request.app.state.engine


def _session(call_id: uuid.UUID, request: Request, x_call_token: Annotated[str | None, Header()] = None) -> Session:
    """The token is given only to the client that started the call."""
    s = _engine(request).sessions.get(str(call_id))
    if s is None or not x_call_token or not hmac.compare_digest(s.token.encode(), x_call_token.encode()):
        raise HTTPException(404, {"code": "CALL_NOT_FOUND"})
    return s


CallSession = Annotated[Session, Depends(_session)]


def _out(turn: Turn, s: Session) -> dict[str, Any]:
    return {
        "reply": turn.reply, "language": turn.language, "source": turn.source, "citations": turn.citations,
        "verification_pending": s.challenge_id is not None, "end_call": turn.end_call,
        "spans_ms": turn.spans_ms | {"tool": sum(t.get("duration_ms", 0) for t in turn.tools)},
    }


@calls.post("", status_code=201)
async def start(body: StartIn, request: Request):
    s, greeting = await _engine(request).start(body.language)
    s.outbox.append((greeting, s.language))
    return {
        "call_id": s.journey_id, "call_token": s.token, "reply": greeting, "language": s.language,
        "voice": _voice_access(s),
    }


@calls.post("/{call_id}/turn")
async def turn(body: TextIn, s: CallSession, request: Request):
    return _out(await _engine(request).turn(s, body.text, body.heard_reply), s)


@calls.post("/{call_id}/partial")
async def partial(body: TextIn, s: CallSession, request: Request):
    """Streaming partials: runs only the red-flag gate and says whether to stop speaking."""
    return {"interrupt_speech": await _engine(request).partial(s, body.text)}


@calls.post("/{call_id}/verify")
async def verify(body: CodeIn, s: CallSession, request: Request):
    out = await _engine(request).verify_code(s, body.code)
    s.outbox.append((out.reply, out.language))  # typed, not spoken, so the voice worker has not seen it
    return _out(out, s)


@calls.get("/{call_id}/speech")
async def speech(s: CallSession, request: Request):
    """Polled by the voice worker. Each item is returned once."""
    return [{"text": t, "language": lang} for t, lang in await _engine(request).speech(s)]


@calls.post("/{call_id}/timing", status_code=204, dependencies=[Depends(require_service)])
async def timing(body: TimingIn, s: CallSession, db: DB):
    audit.record(
        db, "VOICE_TURN_TIMED", Actor.DETERMINISTIC_RULE, uuid.UUID(s.journey_id), language=s.language, **body.model_dump()
    )
    await db.commit()


@calls.post("/{call_id}/end", status_code=204)
async def end(s: CallSession, request: Request, db: DB):
    """Forgets the phone number and conversation. The journey and any escalation stay in Postgres."""
    _engine(request).sessions.pop(s.journey_id, None)
    audit.record(db, "CALL_ENDED", Actor.DETERMINISTIC_RULE, uuid.UUID(s.journey_id))
    await db.commit()


@calls.get("/{call_id}/state")
async def state(s: CallSession, request: Request):
    """Everything the caller's screen shows besides captions."""
    return {
        "language": s.language, "verification_pending": s.challenge_id is not None,
        "urgent": s.urgent_escalation is not None, "inbox": await inbox(s, request),
    }


@calls.get("/{call_id}/inbox")
async def inbox(s: CallSession, request: Request):
    """The simulated phone. The code goes to the caller's screen only."""
    his = _engine(request).his
    items: list[dict[str, Any]] = []
    try:
        if s.challenge_id:
            m = await his.get(f"/demo/inbox/{s.challenge_id}")
            items.append({"label": "SIMULATED", "kind": "VERIFICATION_CODE", "body": f"Your demo code is {m['code']}."})
        items += await his.get("/notifications", journey_id=s.journey_id)
    except (HISFailure, HISRefused):
        pass
    return items


# --- staff ---------------------------------------------------------------------


RECENT_CALLS = 20  # ended calls kept on the dashboard, so a finished journey does not vanish at hang-up
RECENT_HOURS = 12


@staff.get("/overview")
async def overview(request: Request, db: DB):
    sessions = _engine(request).sessions
    live = (
        await db.scalars(
            select(Journey).where(Journey.id.in_([uuid.UUID(k) for k in sessions])).order_by(Journey.created_at.desc())
        )
    ).all()
    ended = (
        await db.scalars(
            select(Journey)
            .where(Journey.id.not_in([j.id for j in live]), Journey.created_at > now() - timedelta(hours=RECENT_HOURS))
            .order_by(Journey.created_at.desc())
            .limit(RECENT_CALLS)
        )
    ).all()
    journeys = [*live, *ended]
    people = {j.patient_id for j in journeys if j.patient_id}
    names = {i: mask_name(n) for i, n in await db.execute(select(Patient.id, Patient.full_name).where(Patient.id.in_(people)))}
    visits: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for a, slot, doctor in await db.execute(
        select(Appointment, Slot, Doctor).join(Slot, Slot.id == Appointment.slot_id).join(Doctor, Doctor.id == Slot.doctor_id)
        .where(Appointment.patient_id.in_(people), Appointment.status != "CANCELLED").order_by(Slot.starts_at)
    ):
        visits.setdefault(a.patient_id, []).append(
            {"appointment_id": a.id, "status": a.status, "doctor": doctor.name, "starts_at": slot.starts_at, "token_number": a.token_number}
        )
    escalations = await db.scalars(
        select(Escalation).where(Escalation.status != "CLOSED")
        .order_by(Escalation.urgency.desc(), Escalation.created_at)
    )
    return {
        "calls": [
            {
                "journey_id": j.id, "stage": j.stage, "safety_state": j.safety_state, "created_at": j.created_at,
                "live": str(j.id) in sessions,
                # The session's language is gone once the call ends; the journey keeps only the registration language.
                "language": sessions[str(j.id)].language if str(j.id) in sessions else None,
                "verified": bool(j.verified_until and j.verified_until > now()),
                # patient_id is set only by registration or a passed verification, never by a lookup.
                "identified": j.patient_id is not None,
                "patient": names.get(j.patient_id), "appointments": visits.get(j.patient_id, []),
            }
            for j in journeys
        ],
        "escalations": [
            EscalationOut.of(e).model_dump() | {"created_at": e.created_at, "ack_deadline": e.ack_deadline}
            for e in escalations
        ],
    }


@staff.get("/audit")
async def audit_log(
    db: DB, journey_id: uuid.UUID | None = None, event_type: str | None = None, before: int | None = None,
    limit: int = 100,
):
    q = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(min(max(limit, 1), 200))
    if journey_id:
        q = q.where(AuditEvent.journey_id == journey_id)
    if event_type:
        q = q.where(AuditEvent.event_type == event_type)
    if before:
        q = q.where(AuditEvent.id < before)
    return [events.to_dict(e) for e in await db.scalars(q)]


@ws.websocket("/ws/staff")
async def staff_feed(socket: WebSocket):
    """The first message must be the staff token, so it never appears in a URL or access log."""
    await socket.accept()
    try:
        token = await asyncio.wait_for(socket.receive_text(), 5)
    except (TimeoutError, WebSocketDisconnect):
        return
    if not hmac.compare_digest(token.encode(), get_settings().staff_token.get_secret_value().encode()):
        await socket.close(4401)
        return
    q = events.subscribe()

    async def send() -> None:
        await socket.send_json({"event_type": "CONNECTED"})
        while True:
            await socket.send_json(await q.get())

    sender = asyncio.create_task(send())
    try:
        while True:
            await socket.receive_text()  # only to notice a disconnect
    except WebSocketDisconnect:
        pass
    finally:
        events.unsubscribe(q)
        sender.cancel()
        await asyncio.gather(sender, return_exceptions=True)
