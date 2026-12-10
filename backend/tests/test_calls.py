"""The API used by the caller's screen, the voice worker and the dashboard."""

import base64
import json

from app.config import get_settings


async def start(api):
    r = await api.http.post("/api/calls", json={})
    body = r.json()
    headers = {"X-Call-Token": body["call_token"]}

    async def req(method, path, status=200, extra=None, **kw):
        r = await api.http.request(method, f"/api/calls/{body['call_id']}{path}", headers=headers | (extra or {}), **kw)
        assert r.status_code == status, r.text
        return r.json() if r.content else None

    return body, req


async def test_voice_token_opens_one_room_and_calls_the_worker(api):
    body, _ = await start(api)
    payload = body["voice"]["token"].split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    assert claims["video"]["room"] == body["call_id"] and not claims["video"].get("roomAdmin")
    agent, = claims["roomConfig"]["agents"]
    assert agent["agentName"] == "receptionist" and json.loads(agent["metadata"])["call_id"] == body["call_id"]
    assert claims["exp"] - claims["nbf"] <= 600


async def test_greeting_and_staff_news_are_each_said_once(api):
    body, req = await start(api)
    assert [x["text"] for x in await req("GET", "/speech")] == [body["reply"]]
    assert await req("GET", "/speech") == []

    assert "112" in (await req("POST", "/turn", json={"text": "I have chest pain"}))["reply"]
    assert (await req("GET", "/state"))["urgent"] is True and await req("GET", "/speech") == []
    async with api.sessionmaker() as db:
        from sqlalchemy import text

        await db.execute(text("UPDATE escalations SET ack_deadline = now() - interval '1 minute' WHERE journey_id = :j"), {"j": body["call_id"]})
        await db.commit()
    news = await req("GET", "/speech")
    assert len(news) == 1 and "not responded in time" in news[0]["text"] and await req("GET", "/speech") == []

    esc, = [e for e in (await overview(api))["escalations"] if e["journey_id"] == body["call_id"]]
    for action, words in (("acknowledge", "has seen your request"), ("close", "have reviewed your request")):
        await api.call("POST", f"/escalations/{esc['escalation_id']}/{action}", 200, staff=True)
        news = await req("GET", "/speech")
        assert len(news) == 1 and words in news[0]["text"] and await req("GET", "/speech") == []
    assert (await req("GET", "/state"))["urgent"] is False


async def overview(api):
    return (await api.http.get("/api/staff/overview", headers=api.staff)).json()


async def test_reply_to_a_typed_code_is_queued_for_the_voice(api):
    _, req = await start(api)
    await req("GET", "/speech")
    out = await req("POST", "/verify", json={"code": "123456"})
    assert [x["text"] for x in await req("GET", "/speech")] == [out["reply"]]


async def test_overview_masks_the_patient_and_lists_their_visits(api):
    body, _ = await start(api)
    j = body["call_id"]
    await api.call("POST", "/patients/register", 201, json=dict(
        journey_id=j, full_name="Demo Zubeida", phone="0000088888", year_of_birth=1990, consent_granted=True,
        consent_version="v1", read_back_confirmed=True))
    await api.book(j, await api.confirmed(j, (await api.slots())[0]), status=200)
    raw = await api.http.get("/api/staff/overview", headers=api.staff)
    assert "Zubeida" not in raw.text
    call, = [c for c in raw.json()["calls"] if c["journey_id"] == j]
    assert call["patient"] == "D*** Z***" and call["appointments"][0]["status"] == "BOOKED"


async def test_timing_needs_the_service_token_and_is_stored(api):
    body, req = await start(api)
    await req("POST", "/timing", 401, json={"total_ms": 1})
    service = {"X-Service-Token": get_settings().service_token.get_secret_value()}
    await req("POST", "/timing", 204, service, json={"total_ms": 1234, "stt_partial_ms": 250, "interrupted": True})
    rows = await api.sql("SELECT details FROM audit_events WHERE journey_id = :j AND event_type = 'VOICE_TURN_TIMED'", j=body["call_id"])
    assert rows == [({"total_ms": 1234, "stt_partial_ms": 250, "interrupted": True, "language": "en"},)]


async def test_ending_a_call_forgets_it_but_keeps_the_journey(api):
    body, req = await start(api)
    await req("POST", "/end", 204)
    await req("GET", "/state", 404)
    await api.call("GET", f"/journeys/{body['call_id']}", 200)


async def test_an_ended_call_stays_on_the_dashboard_with_its_visits(api):
    body, req = await start(api)
    j = body["call_id"]
    await api.call("POST", "/patients/register", 201, json=dict(
        journey_id=j, full_name="Demo Yamini", phone="0000077777", year_of_birth=1991, consent_granted=True,
        consent_version="v1", read_back_confirmed=True))
    await api.book(j, await api.confirmed(j, (await api.slots())[0]), status=200)
    call, = [c for c in (await overview(api))["calls"] if c["journey_id"] == j]
    assert call["live"] is True and call["language"] == "en"

    await req("POST", "/end", 204)
    raw = await api.http.get("/api/staff/overview", headers=api.staff)
    assert "Yamini" not in raw.text and "0000077777" not in raw.text
    call, = [c for c in raw.json()["calls"] if c["journey_id"] == j]
    assert call["live"] is False and call["language"] is None and call["identified"] is True
    assert call["stage"] == "CONFIRMED_AND_PREPPED" and call["appointments"][0]["status"] == "BOOKED"


async def test_handoff_summary_tells_staff_what_was_stopped(api):
    j = await api.registered()
    slot = (await api.slots())[0]
    await api.call("POST", "/pending-actions", 201, json=dict(journey_id=j, slot_id=slot))
    esc = (await api.say(j, "I have chest pain"))["escalation"]
    assert esc["summary"] == (
        "Raised while choosing an appointment. Caller verified. "
        "A booking in progress was stopped; nothing was booked or changed."
    )
