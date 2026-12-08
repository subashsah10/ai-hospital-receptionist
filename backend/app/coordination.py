"""Redis: short advisory slot holds only.

A hold hides a slot from other callers while it is being read back. It never
decides whether a booking succeeds; PostgreSQL does. Every call fails open.
"""

import logging
import uuid
from collections.abc import Iterable

from redis.asyncio import Redis
from redis.exceptions import RedisError

log = logging.getLogger(__name__)
HOLD_TTL_S = 120


class SlotHolds:
    def __init__(self, url: str) -> None:
        self._redis = Redis.from_url(
            url, decode_responses=True, socket_connect_timeout=0.3, socket_timeout=0.3
        )

    async def hold(self, slot_id: int, journey_id: uuid.UUID) -> None:
        try:
            await self._redis.set(f"hold:slot:{slot_id}", str(journey_id), nx=True, ex=HOLD_TTL_S)
        except (RedisError, OSError, TimeoutError):
            log.warning("redis unavailable; continuing without a slot hold")

    async def held_by_others(self, slot_ids: Iterable[int], journey_id: uuid.UUID | None) -> set[int]:
        ids = list(slot_ids)
        if not ids:
            return set()
        try:
            owners = await self._redis.mget([f"hold:slot:{i}" for i in ids])
        except (RedisError, OSError, TimeoutError):
            log.warning("redis unavailable; showing slots without holds")
            return set()
        return {i for i, owner in zip(ids, owners, strict=True) if owner and owner != str(journey_id)}

    async def close(self) -> None:
        await self._redis.aclose()
