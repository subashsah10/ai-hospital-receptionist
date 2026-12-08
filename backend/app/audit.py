"""The only way to write an audit event. Details are allowlisted and masked here."""

import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Actor, AuditEvent
from app.safety.pii_masker import filter_details


def record(
    db: AsyncSession, event_type: str, actor: Actor, journey_id: uuid.UUID | None = None, **details: Any
) -> None:
    """Adds the event to the caller's transaction, so it commits or rolls back with the change."""
    db.add(AuditEvent(event_type=event_type, actor=actor, journey_id=journey_id, details=filter_details(details)))
