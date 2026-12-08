import asyncio
import uuid

import pytest


def code(r):
    return r.json()["detail"]["code"]


async def _race(api, n=2):
    slot = (await api.slots())[0]
    js = [await api.registered() for _ in range(n)]
    actions = [await api.confirmed(j, slot) for j in js]
    rs = await asyncio.gather(*(api.book(j, a) for j, a in zip(js, actions, strict=True)))
    rows = await api.sql("SELECT count(*) FROM appointments WHERE slot_id = :s AND status <> 'CANCELLED'", s=slot)
    assert rows[0][0] == 1
    return sorted(r.status_code for r in rs), [code(r) for r in rs if r.status_code != 200]


async def test_concurrent_bookings_give_one_winner(api):
    assert await _race(api) == ([200, 409], ["SLOT_UNAVAILABLE"])


async def test_concurrent_bookings_eight_callers(api):
    statuses, codes = await _race(api, 8)
    assert statuses == [200] + [409] * 7 and set(codes) == {"SLOT_UNAVAILABLE"}


async def test_concurrent_bookings_with_redis_down(api_redis_down):
    assert await _race(api_redis_down) == ([200, 409], ["SLOT_UNAVAILABLE"])


async def test_row_lock_alone_prevents_double_booking(api):
    """The unique index and the row lock must each be enough without the other."""
    from sqlalchemy import text

    async def ddl(stmt):
        async with api.sessionmaker() as db:
            await db.execute(text(stmt))
            await db.commit()

    await ddl("DROP INDEX uq_active_appointment_slot")
    try:
        for _ in range(3):
            assert (await _race(api, 6))[0] == [200] + [409] * 5
    finally:
        await ddl(
            "CREATE UNIQUE INDEX uq_active_appointment_slot ON appointments (slot_id) WHERE status <> 'CANCELLED'"
        )


async def test_database_refuses_a_second_active_appointment(api):
    j, slot, _ = await api.booked()
    async with api.sessionmaker() as db:
        from sqlalchemy import text
        from sqlalchemy.exc import IntegrityError

        with pytest.raises(IntegrityError, match="uq_active_appointment_slot"):
            await db.execute(
                text(
                    "INSERT INTO appointments (id, patient_id, journey_id, slot_id, status) "
                    "SELECT gen_random_uuid(), patient_id, journey_id, slot_id, 'BOOKED' FROM appointments "
                    "WHERE slot_id = :s"
                ),
                {"s": slot},
            )


async def test_retry_with_same_key_replays(api):
    j = await api.registered()
    a = await api.confirmed(j, (await api.slots())[0])
    key = uuid.uuid4().hex
    first, second = await api.book(j, a, key, status=200), await api.book(j, a, key, status=200)
    assert (first.json()["replayed"], second.json()["replayed"]) == (False, True)
    assert first.json()["appointment_id"] == second.json()["appointment_id"]
    assert (await api.sql("SELECT count(*) FROM appointments WHERE journey_id = :j", j=j))[0][0] == 1


async def test_simultaneous_retries_with_same_key(api):
    j = await api.registered()
    a = await api.confirmed(j, (await api.slots())[0])
    key = uuid.uuid4().hex
    rs = await asyncio.gather(*(api.book(j, a, key) for _ in range(4)))
    assert [r.status_code for r in rs] == [200] * 4
    assert len({r.json()["appointment_id"] for r in rs}) == 1
    assert sum(not r.json()["replayed"] for r in rs) == 1


async def test_key_reuse_for_a_different_action_is_rejected(api):
    j = await api.registered()
    s1, s2 = await api.slots(2)
    key = uuid.uuid4().hex
    await api.book(j, await api.confirmed(j, s1), key, status=200)
    r = await api.book(j, await api.confirmed(j, s2), key, status=422)
    assert code(r) == "IDEMPOTENCY_KEY_REUSED"
    assert await api.slot_status(s2) == ["AVAILABLE"]


async def test_key_is_required(api):
    j = await api.registered()
    a = await api.confirmed(j, (await api.slots())[0])
    await api.call(
        "POST", "/appointments/book", 422, json=dict(journey_id=j, pending_action_id=a, latest_utterance="yes")
    )


async def test_booking_needs_read_back(api):
    j = await api.registered()
    slot = (await api.slots())[0]
    r = await api.call("POST", "/pending-actions", 201, json=dict(journey_id=j, slot_id=slot))
    assert "Shall I confirm" in r.json()["read_back"]
    assert code(await api.book(j, r.json()["pending_action_id"], status=409)) == "READ_BACK_REQUIRED"
    assert await api.slot_status(slot) == ["AVAILABLE"]


@pytest.mark.parametrize("answer", ["no", "yes but make it 5 pm", "hmm", "nahi doctor change karo"])
async def test_anything_but_a_clear_yes_does_not_confirm(api, answer):
    j = await api.registered()
    slot = (await api.slots())[0]
    a = (await api.call("POST", "/pending-actions", 201, json=dict(journey_id=j, slot_id=slot))).json()[
        "pending_action_id"
    ]
    r = await api.call("POST", f"/pending-actions/{a}/confirm", 409, json=dict(journey_id=j, utterance=answer))
    assert code(r) == "NOT_CONFIRMED"
    assert code(await api.book(j, a, status=409)) == "READ_BACK_REQUIRED"


async def test_new_proposal_invalidates_the_confirmed_one(api):
    j = await api.registered()
    s1, s2 = await api.slots(2)
    old = await api.confirmed(j, s1)
    await api.call("POST", "/pending-actions", 201, json=dict(journey_id=j, slot_id=s2))
    assert code(await api.book(j, old, status=409)) == "READ_BACK_REQUIRED"


async def test_slot_changed_after_read_back_is_rejected(api):
    j = await api.registered()
    slot = (await api.slots())[0]
    a = await api.confirmed(j, slot)
    async with api.sessionmaker() as db:
        from sqlalchemy import text

        await db.execute(text("UPDATE slots SET starts_at = starts_at + interval '7 minutes' WHERE id = :s"), {"s": slot})
        await db.commit()
    assert code(await api.book(j, a, status=409)) == "READ_BACK_REQUIRED"


async def test_failed_booking_rolls_back_and_the_same_key_can_retry(api):
    j = await api.registered()
    slot = (await api.slots())[0]
    a = await api.confirmed(j, slot)
    key = uuid.uuid4().hex
    await api.call("POST", "/admin/fault-inject", 200, staff=True, json=dict(point="book.mid_write"))
    assert code(await api.book(j, a, key, status=500)) == "HIS_UNAVAILABLE"
    assert await api.slot_status(slot) == ["AVAILABLE"]
    assert (await api.sql("SELECT count(*) FROM appointments WHERE journey_id = :j", j=j))[0][0] == 0
    assert (await api.book(j, a, key, status=200)).json()["replayed"] is False


# --- reschedule ---


async def test_reschedule_swaps_slots(api):
    j, old, appt = await api.booked()
    new = (await api.slots())[0]
    r = await api.reschedule(j, appt, await api.confirmed(j, new, appt), status=200)
    assert r.json()["slot_id"] == new
    assert await api.slot_status(old, new) == ["AVAILABLE", "BOOKED"]


async def test_reschedule_mid_write_failure_keeps_the_original(api):
    j, old, appt = await api.booked()
    new = (await api.slots())[0]
    a = await api.confirmed(j, new, appt)
    await api.call("POST", "/admin/fault-inject", 200, staff=True, json=dict(point="reschedule.mid_write"))
    await api.reschedule(j, appt, a, status=500)
    assert await api.slot_status(old, new) == ["BOOKED", "AVAILABLE"]
    assert (await api.sql("SELECT slot_id, status FROM appointments WHERE id = :a", a=appt))[0] == (old, "BOOKED")
    events = await api.sql("SELECT 1 FROM audit_events WHERE journey_id = :j AND event_type = 'APPOINTMENT_RESCHEDULED'", j=j)
    assert events == []


async def test_reschedule_to_a_slot_that_was_just_taken_keeps_the_original(api):
    j, old, appt = await api.booked()
    new = (await api.slots())[0]
    a = await api.confirmed(j, new, appt)
    other = await api.registered()
    await api.book(other, await api.confirmed(other, new), status=200)
    assert code(await api.reschedule(j, appt, a, status=409)) == "SLOT_UNAVAILABLE"
    assert (await api.sql("SELECT slot_id FROM appointments WHERE id = :a", a=appt))[0][0] == old


async def test_opposite_reschedules_do_not_deadlock(api):
    """Two patients each want the other's slot: both must fail cleanly, with no deadlock or lock timeout."""
    (j1, s1, a1), (j2, s2, a2) = await api.booked(), await api.booked()
    for _ in range(5):
        # Proposals need a free slot, so point confirmed proposals at the occupied ones directly.
        free = await api.slots(2)
        p1, p2 = await api.confirmed(j1, free[0], a1), await api.confirmed(j2, free[1], a2)
        async with api.sessionmaker() as db:
            from sqlalchemy import text

            for p, s in ((p1, s2), (p2, s1)):
                await db.execute(text("UPDATE pending_actions SET slot_id = :s WHERE id = :p"), {"s": s, "p": p})
            await db.commit()
        rs = await asyncio.gather(api.reschedule(j1, a1, p1), api.reschedule(j2, a2, p2))
        assert [code(r) for r in rs] == ["SLOT_UNAVAILABLE"] * 2


async def test_cannot_touch_another_patients_appointment(api):
    _, _, appt = await api.booked()
    intruder = await api.registered()
    r = await api.call(
        "POST", "/pending-actions", 404,
        json=dict(journey_id=intruder, slot_id=(await api.slots())[0], appointment_id=appt),
    )
    assert code(r) == "APPOINTMENT_NOT_FOUND"


async def test_redis_down_availability_still_works(api_redis_down):
    r = await api_redis_down.call("GET", "/doctors/availability", 200, params={"department_id": 1})
    assert r.json()


async def test_slot_hold_hides_a_slot_from_others_only(api):
    j = await api.registered()
    slot = (await api.call("GET", "/doctors/availability", 200, params={"doctor_id": 2})).json()[0]["slot_id"]
    await api.call("POST", "/pending-actions", 201, json=dict(journey_id=j, slot_id=slot))

    async def visible(**params):
        r = await api.call("GET", "/doctors/availability", 200, params={"doctor_id": 2, **params})
        return slot in [s["slot_id"] for s in r.json()]

    assert await visible(journey_id=j) and not await visible()
