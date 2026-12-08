"""Fault injection for tests and demos. Refused when APP_ENV is production.

Points are endpoint names ("appointments.book") or places inside a transaction
("reschedule.mid_write"). State is in memory: the backend runs as one process.
"""

import asyncio
from dataclasses import dataclass
from typing import Literal

from app.config import get_settings

from .errors import HISError

Mode = Literal["error", "timeout"]
POINTS = frozenset(
    {
        "patients.lookup", "patients.register", "verification.challenge", "verification.verify",
        "departments.list", "doctors.availability", "actions.propose", "actions.confirm",
        "appointments.book", "appointments.reschedule", "appointments.list", "appointments.advance",
        "queue.status", "billing.status", "reports.status", "notifications.send",
        "book.mid_write", "reschedule.mid_write",
    }
)  # escalation and safety endpoints are deliberately not faultable
TIMEOUT_S = 8.0


@dataclass
class _Fault:
    mode: Mode
    remaining: int


_active: dict[str, _Fault] = {}


def set_fault(point: str, mode: Mode, count: int) -> None:
    if point not in POINTS:
        raise HISError(422, "UNKNOWN_FAULT_POINT")
    _active[point] = _Fault(mode, count)


def clear() -> None:
    _active.clear()


async def check(point: str) -> None:
    fault = _active.get(point)
    if fault is None or not get_settings().is_demo:
        return
    fault.remaining -= 1
    if fault.remaining <= 0:
        _active.pop(point, None)
    if fault.mode == "timeout":
        await asyncio.sleep(TIMEOUT_S)
        raise HISError(504, "HIS_TIMEOUT")
    raise HISError(500, "HIS_UNAVAILABLE")
