import uuid

from test_verification_and_safety import PHONE, _challenge, _verify


def code(r):
    return r.json()["detail"]["code"]


async def _patient(api, j):
    return (await api.call("GET", f"/journeys/{j}", 200)).json()["patient_id"]


async def _returning(api, phone=PHONE):
    j = await api.journey()
    _, c, otp = await _challenge(api, j, phone=phone)
    await _verify(api, j, c, otp, 200)
    return j


async def test_visit_moves_through_token_queue_and_completion(api):
    j, _, appt = await api.booked()
    q = f"/queue/status/{appt}"
    assert (await api.call("GET", q, 200, params={"journey_id": j})).json()["token_number"] is None
    r = (await api.call("POST", f"/appointments/{appt}/advance-stage", 200, staff=True)).json()
    assert r["status"] == "CHECKED_IN" and r["token_number"] >= 1
    assert (await api.call("GET", f"/journeys/{j}", 200)).json()["stage"] == "IN_HOSPITAL_COORDINATION"
    assert (await api.call("GET", q, 200, params={"journey_id": j})).json()["patients_ahead"] is not None
    assert (await api.call("POST", f"/appointments/{appt}/advance-stage", 200, staff=True)).json()["status"] == "COMPLETED"
    assert (await api.call("GET", f"/journeys/{j}", 200)).json()["stage"] == "POST_VISIT_FOLLOWUP"
    assert code(await api.call("POST", f"/appointments/{appt}/advance-stage", 409, staff=True)) == "VISIT_ALREADY_COMPLETE"


async def test_billing_and_reports_are_own_record_only(api):
    mine, other = await _returning(api), await _returning(api, "0000000002")
    me, them = await _patient(api, mine), await _patient(api, other)
    bill = (await api.call("GET", f"/billing/status/{me}", 200, params={"journey_id": mine})).json()
    assert bill["total_due_inr"] == 1400
    reports = (await api.call("GET", f"/reports/status/{me}", 200, params={"journey_id": mine})).json()["reports"]
    assert {r["status"] for r in reports} == {"READY", "PROCESSING"}
    for path in ("billing", "reports"):
        r = await api.call("GET", f"/{path}/status/{them}", 403, params={"journey_id": mine})
        assert code(r) == "NOT_YOUR_RECORD"
    rows = await api.sql(
        "SELECT count(*) FROM audit_events WHERE journey_id = :j AND event_type = 'CROSS_PATIENT_ACCESS_DENIED'", j=mine
    )
    assert rows[0][0] == 2


async def test_unverified_callers_get_nothing(api):
    owner = await _returning(api)
    p, j = await _patient(api, owner), await api.journey()
    for path in (f"/billing/status/{p}", f"/reports/status/{p}", "/appointments"):
        assert code(await api.call("GET", path, 403, params={"journey_id": j})) == "VERIFICATION_REQUIRED"


async def test_queue_of_someone_else_is_not_found(api):
    _, _, appt = await api.booked()
    assert code(await api.call("GET", f"/queue/status/{appt}", 404, params={"journey_id": await api.registered()})) == (
        "APPOINTMENT_NOT_FOUND"
    )


async def test_notifications_need_consent_and_do_not_duplicate(api):
    j, _, appt = await api.booked()
    body, key = dict(journey_id=j, appointment_id=appt, kind="APPOINTMENT_CONFIRMATION"), uuid.uuid4().hex
    assert code(await api.call("POST", "/notifications/send", 403, key=key, json=body)) == "NOTIFICATION_CONSENT_REQUIRED"
    await api.call("POST", "/consents/notifications", 201, json=dict(journey_id=j, granted=True, version="v1"))
    first = (await api.call("POST", "/notifications/send", 201, key=key, json=body)).json()
    second = (await api.call("POST", "/notifications/send", 201, key=key, json=body)).json()
    assert first["label"] == "SIMULATED" and second["replayed"] and first["notification_id"] == second["notification_id"]
    assert len((await api.call("GET", "/notifications", 200, params={"journey_id": j})).json()) == 1


async def test_urgent_escalation_blocks_visit_and_notifications(api):
    j, _, appt = await api.booked()
    await api.say(j, "I have chest pain")
    await api.call("POST", f"/appointments/{appt}/advance-stage", 423, staff=True)
    await api.call("POST", "/consents/notifications", 423, json=dict(journey_id=j, granted=True, version="v1"))
