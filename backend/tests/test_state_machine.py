"""Stage moves, against real Postgres."""

import uuid

import pytest
from sqlalchemy.orm.exc import StaleDataError

from app.db.models import Journey, Stage
from app.mock_his.errors import HISError
from app.state_machine.journey import ALLOWED, move

PHONE = "0000000003"  # seeded patient


async def stage(api, j):
    return (await api.call("GET", f"/journeys/{j}", 200)).json()["stage"]


async def verify(api, j, phone):
    ch = (await api.call("POST", "/verification/challenge", 201, json=dict(journey_id=j, phone=phone))).json()
    code = (await api.call("GET", f"/demo/inbox/{ch['challenge_id']}", 200)).json()["code"]
    during = await stage(api, j)
    await api.call(
        "POST", "/verification/verify", 200, json=dict(journey_id=j, challenge_id=ch["challenge_id"], code=code)
    )
    return during


def test_every_stage_is_covered_and_none_goes_back_to_triage():
    assert set(ALLOWED) == set(Stage)
    assert all(Stage.INBOUND_TRIAGE not in targets for targets in ALLOWED.values())


async def test_illegal_jump_is_refused_and_changes_nothing(api):
    j = await api.journey()
    async with api.sessionmaker() as db:
        row = await db.get(Journey, uuid.UUID(j))
        with pytest.raises(HISError, match="STAGE_NOT_ALLOWED"):
            move(db, row, Stage.CONFIRMED_AND_PREPPED)
    assert await stage(api, j) == "INBOUND_TRIAGE"


async def test_stale_version_cannot_overwrite_a_newer_stage(api):
    j = uuid.UUID(await api.journey())
    async with api.sessionmaker() as first, api.sessionmaker() as second:
        a, b = await first.get(Journey, j), await second.get(Journey, j)
        move(first, a, Stage.PRE_VISIT_INTAKE)
        await first.commit()
        move(second, b, Stage.VERIFYING_OR_REGISTERING)
        with pytest.raises(StaleDataError):
            await second.commit()
    assert await stage(api, j) == "PRE_VISIT_INTAKE"


async def test_reschedule_moves_back_then_forward(api):
    j, _, appt = await api.booked()
    assert await stage(api, j) == "CONFIRMED_AND_PREPPED"
    action = await api.confirmed(j, (await api.slots())[0], appt)
    assert await stage(api, j) == "APPOINTMENT_ORCHESTRATION"
    await api.reschedule(j, appt, action, status=200)
    assert await stage(api, j) == "CONFIRMED_AND_PREPPED"


async def test_verifying_again_mid_visit_keeps_the_stage(api):
    j = await api.journey()
    assert await verify(api, j, PHONE) == "VERIFYING_OR_REGISTERING"
    assert await stage(api, j) == "PRE_VISIT_INTAKE"
    slot = (await api.slots())[0]
    appt = (await api.book(j, await api.confirmed(j, slot), status=200)).json()["appointment_id"]
    await api.call("POST", f"/appointments/{appt}/advance-stage", 200, staff=True)
    assert await verify(api, j, PHONE) == "IN_HOSPITAL_COORDINATION"
    assert await stage(api, j) == "IN_HOSPITAL_COORDINATION"
