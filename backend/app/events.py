"""In-process event bus for the dashboard.

Audit rows are published only after their transaction commits, so the dashboard
never shows something that was rolled back. Details are already masked.
One backend process, so no external broker is needed.
"""

import asyncio
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session

from app.db.models import AuditEvent

_subscribers: set[asyncio.Queue[dict[str, Any]]] = set()


def to_dict(e: AuditEvent) -> dict[str, Any]:
    return {
        "id": e.id,
        "journey_id": str(e.journey_id) if e.journey_id else None,
        "event_type": e.event_type,
        "actor": str(e.actor),
        "details": e.details,
        "created_at": e.created_at.isoformat(),
    }


def subscribe() -> asyncio.Queue[dict[str, Any]]:
    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=500)
    _subscribers.add(q)
    return q


def unsubscribe(q: asyncio.Queue[dict[str, Any]]) -> None:
    _subscribers.discard(q)


@event.listens_for(Session, "after_flush")
def _hold(session: Session, _ctx: Any) -> None:
    # Keep strong references: the session itself holds flushed objects only weakly.
    session.info.setdefault("audit", []).extend(o for o in session.new if isinstance(o, AuditEvent))


@event.listens_for(Session, "after_flush_postexec")
def _convert(session: Session, _ctx: Any) -> None:
    # Ids and timestamps from the database are available here, before commit expires anything.
    session.info["audit"] = [to_dict(o) if isinstance(o, AuditEvent) else o for o in session.info.get("audit", [])]


@event.listens_for(Session, "after_commit")
def _publish(session: Session) -> None:
    for item in session.info.pop("audit", []):
        for q in list(_subscribers):
            if q.full():
                unsubscribe(q)  # a stuck client reconnects and reloads from the database
            else:
                q.put_nowait(item)


@event.listens_for(Session, "after_rollback")
def _discard(session: Session) -> None:
    session.info.pop("audit", None)
