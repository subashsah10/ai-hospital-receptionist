"""The three demo journeys and key failures, through the real engine, HIS API and Postgres.

The model is scripted, so these prove the server's behaviour, not Gemini's.
eval/runner.py runs the same engine with the real model.
"""

import re
import uuid

import httpx
import pytest
from sqlalchemy import text

from app import events
from app.mock_his import faults
from app.orchestrator.engine import Engine
from app.orchestrator.his_client import HISClient
from app.orchestrator.llm import Call, LLMUnavailable, Reply
from app.rag.knowledge import Doc


class Script:
    """Plays back replies. A function gets the tool results so far and returns the next reply."""

    def __init__(self):
        self.queue, self.seen = [], []

    def then(self, *items):
        self.queue += items

    async def generate(self, system, history, steps):
        self.seen.append((system, list(history), list(steps)))
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item(steps[-1][0].result if steps else None) if callable(item) else item


def call(name, **args):
    return Reply(calls=[Call(name, args)])


def propose_first(result):
    return call("propose_appointment", slot_id=result["slots"][0]["slot_id"])


class FakeKnowledge:
    docs: list[Doc] = []

    async def search(self, query):
        return self.docs


@pytest.fixture
async def desk(api):
    his = HISClient(httpx.ASGITransport(app=api.http._transport.app))
    llm = Script()
    engine = Engine(his, llm, FakeKnowledge())

    class Desk:
        async def start(self):
            self.s, _ = await engine.start()
            return self

        async def say(self, words):
            return await engine.turn(self.s, words)

        async def verify(self):
            code = (await his.get(f"/demo/inbox/{self.s.challenge_id}"))["code"]
            return await engine.verify_code(self.s, code)

        async def stage(self):
            return (await his.get(f"/journeys/{self.s.journey_id}"))["stage"]

        async def appointments(self):
            return await api.sql("SELECT id, slot_id, status FROM appointments WHERE journey_id = :j", j=self.s.journey_id)

    d = Desk()
    d.llm, d.engine, d.api = llm, engine, api
    yield await d.start()
    await his.close()


def new_phone():
    return "00" + str(uuid.uuid4().int)[:8]


async def book_as_new_patient(d):
    d.llm.then(call("find_slots", department="GENERAL_MEDICINE"), Reply("I have a time at 10 AM. What is your mobile number?"))
    await d.say("I need a general doctor")
    d.llm.then(call("identify_caller"), Reply("You are new here. What is your full name and year of birth?"))
    await d.say(f"my number is {new_phone()}")
    d.llm.then(call("register_patient", full_name="Demo Caller", year_of_birth=1990))
    assert "Is that correct" in (await d.say("Demo Caller, born in 1990")).reply
    assert "May I save" in (await d.say("yes")).reply
    d.llm.then(call("find_slots", department="GENERAL_MEDICINE"), propose_first)
    assert "Shall I confirm" in (await d.say("yes")).reply
    assert await d.appointments() == []  # nothing is booked before the caller says yes
    return await d.say("yes please")


async def verified(d, phone="0000000001"):
    d.llm.then(call("identify_caller"))
    assert (await d.say(f"my mobile is {phone}")).challenge_id
    d.llm.then(Reply("What would you like to do?"))
    assert "verified" in (await d.verify()).reply


# --- journey A: new patient, start to finish -----------------------------------


async def test_new_patient_full_journey(desk):
    d = desk
    out = await book_as_new_patient(d)
    assert "is booked for" in out.reply
    (appt, _, status), = await d.appointments()
    assert status == "BOOKED" and await d.stage() == "CONFIRMED_AND_PREPPED"
    assert "simulated message" in (await d.say("yes")).reply
    d.llm.then(call("prep_guide", procedure="PREP-FASTING-BLOOD-TEST"))
    out = await d.say("how do I prepare for my fasting blood test")
    assert out.citations == ["PREP-FASTING-BLOOD-TEST"] and "8 hours" in out.reply

    await d.api.call("POST", f"/appointments/{appt}/advance-stage", 200, staff=True)
    d.llm.then(call("visit_status"))
    assert "token number is" in (await d.say("what is my token")).reply
    assert await d.stage() == "IN_HOSPITAL_COORDINATION"
    await d.api.call("POST", f"/appointments/{appt}/advance-stage", 200, staff=True)
    d.llm.then(call("visit_status"))
    assert "visit is complete" in (await d.say("am I done")).reply
    assert await d.stage() == "POST_VISIT_FOLLOWUP"
    assert d.llm.queue == []


# --- journey B: returning patient ----------------------------------------------


async def test_returning_patient_verifies_reschedules_and_gets_prep(desk):
    d = desk
    await verified(d)
    d.llm.then(call("find_slots", department="CARDIOLOGY"), propose_first)
    await d.say("book a heart doctor")
    await d.say("yes")
    (appt, old_slot, _), = await d.appointments()

    d.llm.then(
        call("my_appointments"),
        call("find_slots", department="CARDIOLOGY"),
        lambda r: call("propose_appointment", slot_id=r["slots"][-1]["slot_id"], reschedule_appointment_id=str(appt)),
    )
    # The last tool result is what the lambda needs, so look at the newest step.
    d.llm.generate, original = _newest(d.llm), d.llm.generate
    out = await d.say("no message please, I want to change the time of my appointment")
    assert "move your appointment" in out.reply
    assert (await d.appointments())[0][1] == old_slot
    d.s.language = "en"
    assert "is now with" in (await d.say("yes")).reply
    (same, new_slot, _), = await d.appointments()
    assert same == appt and new_slot != old_slot
    d.llm.generate = original
    d.llm.then(call("prep_guide", procedure="PREP-ECG"))
    assert (await d.say("how do I prepare for an ECG")).citations == ["PREP-ECG"]


def _newest(script):
    async def generate(system, history, steps):
        item = script.queue.pop(0)
        return item(steps[-1][-1].result) if callable(item) else item

    return generate


# --- journey C: urgent interrupt -----------------------------------------------


async def test_urgent_symptom_stops_a_booking_and_keeps_the_journey(desk):
    d = desk
    await verified(d)
    d.llm.then(call("find_slots", department="GENERAL_MEDICINE"), propose_first)
    await d.say("I need a doctor tomorrow")
    out = await d.say("yes but mujhe chest mein pain ho raha hai")
    assert out.source == "SAFETY_RULE" and "112" in out.reply and out.tools == []
    assert await d.appointments() == [] and await d.stage() == "APPOINTMENT_ORCHESTRATION"
    # Routine work stays blocked and the model is not consulted.
    asked = len(d.llm.seen)
    assert "112" in (await d.say("okay book it anyway")).reply and len(d.llm.seen) == asked

    esc = d.s.urgent_escalation
    async with d.api.sessionmaker() as db:
        await db.execute(text("UPDATE escalations SET ack_deadline = now() - interval '1 minute' WHERE id = :e"), {"e": esc})
        await db.commit()
    assert "not responded in time" in (await d.say("hello is anyone there")).reply
    await d.api.call("POST", f"/escalations/{esc}/acknowledge", 200, staff=True)
    out = await d.say("what is happening now")
    assert "has seen your request" in out.reply and "cannot connect" in out.reply
    await d.api.call("POST", f"/escalations/{esc}/close", 200, staff=True)
    d.llm.then(Reply("How can I help?"))
    assert (await d.say("I want to book again please")).source == "AI"


async def test_model_can_raise_an_escalation_the_rules_missed(desk):
    d = desk
    d.llm.then(call("request_staff", urgency="URGENT", reason="DISTRESS"))
    out = await d.say("grandpa looks grey and is sweating a lot")
    assert out.source == "AI" and "112" in out.reply
    rows = await d.api.sql("SELECT actor FROM audit_events WHERE journey_id = :j AND event_type = 'ESCALATION_OPENED'", j=d.s.journey_id)
    assert rows == [("AI",)]
    assert "112" in (await d.say("book an appointment for tomorrow")).reply


# --- boundaries ------------------------------------------------------------------


async def test_change_of_mind_after_read_back_does_not_book(desk):
    d = desk
    await verified(d)
    d.llm.then(call("find_slots", department="GENERAL_MEDICINE"), propose_first)
    await d.say("I need a doctor")
    d.llm.then(Reply("Which day would you prefer?"))
    await d.say("yes but make it Friday")
    d.llm.then(Reply("Which day would you prefer?"))
    await d.say("yes")
    assert await d.appointments() == []


async def test_false_claims_and_advice_from_the_model_are_replaced(desk):
    d = desk
    for bad in ("Your appointment is booked!", "I have now connected you to a nurse.", "अपॉइंटमेंट बुक हो गया है।"):
        d.llm.then(Reply(bad))
        assert (await d.say("I would like some help please")).reply != bad
    d.llm.then(Reply("You can take paracetamol 500 mg."))
    assert "cannot give medical advice" in (await d.say("I would like some help please")).reply


async def test_medical_question_never_reaches_the_model(desk):
    out = await desk.say("which medicine should I take for fever")
    assert out.source == "SAFETY_RULE" and desk.llm.seen == []


async def test_invented_slot_is_rejected(desk):
    d = desk
    await verified(d)
    d.llm.then(call("propose_appointment", slot_id=999999), Reply("Let me look again. Which day?"))
    out = await d.say("book me in")
    assert out.tools[0]["status"] == "REJECTED" and d.s.pending is None


async def test_unverified_caller_gets_no_bill_or_report(desk):
    d = desk
    for tool in ("bill_status", "report_status"):
        d.llm.then(call(tool))
        assert "verify you first" in (await d.say("tell me about my account status")).reply


async def test_unknown_question_has_no_citation(desk):
    d = desk
    d.llm.then(call("search_knowledge", query="helipad"))
    out = await d.say("do you have a helipad")
    assert "will not guess" in out.reply and out.citations == []
    d.engine.knowledge.docs = [Doc("FAQ-001", "Parking", "Basement.", "1.0", 0.5)]
    d.llm.then(call("search_knowledge", query="helipad"), call("answer_unknown"))
    out = await d.say("do you have a helipad")
    assert "will not guess" in out.reply and out.citations == []


async def test_his_failure_never_claims_success_then_hands_off(desk):
    d = desk
    await verified(d)
    d.llm.then(call("find_slots", department="GENERAL_MEDICINE"), propose_first)
    await d.say("I need a doctor")
    faults.set_fault("appointments.book", "error", 2)  # first try and its one retry
    assert "do not treat it as done" in (await d.say("yes")).reply
    assert await d.appointments() == []
    faults.set_fault("doctors.availability", "error", 2)
    d.llm.then(call("find_slots", department="GENERAL_MEDICINE"))
    assert "asked the front desk" in (await d.say("please try again")).reply


async def test_one_booking_failure_is_retried_without_duplicates(desk):
    d = desk
    await verified(d)
    d.llm.then(call("find_slots", department="GENERAL_MEDICINE"), propose_first)
    await d.say("I need a doctor")
    faults.set_fault("book.mid_write", "error", 1)
    assert "is booked for" in (await d.say("yes")).reply
    assert len(await d.appointments()) == 1


async def test_llm_outage_gives_a_clear_reply_and_safety_still_works(desk):
    d = desk
    d.llm.then(LLMUnavailable("RATE_LIMITED"))
    assert "having trouble" in (await d.say("I want to see a doctor")).reply
    assert "112" in (await d.say("he is unconscious")).reply


async def test_model_never_sees_phone_or_code(desk):
    d = desk
    phone = new_phone()
    d.llm.then(Reply("Thank you. What do you need?"))
    await d.say(f"my number is {phone}")
    d.s.phone = None
    await verified(d, "0000000002")
    d.llm.then(call("identify_caller"), Reply("What do you need?"))
    await d.say("the code was 4 8 2 9 1 3")
    seen = repr([(s, h) for s, h, _ in d.llm.seen])
    for secret in (phone, "0000000002", "482913", "4 8 2 9 1 3"):
        assert secret not in seen
    assert "[PHONE]" in seen and re.search(r"\[NUMBER\]", seen)


async def test_code_spoken_aloud_is_not_used(desk):
    d = desk
    d.llm.then(call("identify_caller"))
    await d.say("my mobile is 0000000001")
    asked = len(d.llm.seen)
    assert "do not say the code" in (await d.say("it is 482913")).reply and len(d.llm.seen) == asked


async def test_events_are_published_only_after_commit(desk):
    d = desk
    q = events.subscribe()
    try:
        await verified(d)
        d.llm.then(call("find_slots", department="GENERAL_MEDICINE"), propose_first)
        await d.say("I need a doctor")
        faults.set_fault("book.mid_write", "error", 2)
        await d.say("yes")
        got = []
        while not q.empty():
            got.append(q.get_nowait())
    finally:
        events.unsubscribe(q)
    kinds = [e["event_type"] for e in got]
    assert "ACTION_PROPOSED" in kinds and "APPOINTMENT_BOOKED" not in kinds
    assert len({e["id"] for e in got}) == len(got)


async def test_call_api_needs_its_own_token(api):
    r = await api.http.post("/api/calls", json={"language": "en"})
    assert r.status_code == 201
    body = r.json()
    other = (await api.http.post("/api/calls", json={})).json()
    for headers in ({}, {"X-Call-Token": other["call_token"]}):
        assert (await api.http.get(f"/api/calls/{body['call_id']}/inbox", headers=headers)).status_code == 404
    ok = {"X-Call-Token": body["call_token"]}
    assert (await api.http.get(f"/api/calls/{body['call_id']}/inbox", headers=ok)).json() == []
    r = await api.http.post(f"/api/calls/{body['call_id']}/partial", headers=ok, json={"text": "he is unconscious"})
    assert r.json() == {"interrupt_speech": True}
    assert (await api.http.get("/api/staff/overview")).status_code == 401
    overview = (await api.http.get("/api/staff/overview", headers=api.staff)).json()
    assert body["call_id"] in [c["journey_id"] for c in overview["calls"]]


async def test_request_made_before_verification_is_not_forgotten(desk):
    d = desk
    d.llm.then(call("find_slots", department="CARDIOLOGY"), Reply("I have 10 AM. What is your mobile number?"))
    await d.say("I want a heart doctor")
    first = next(iter(d.s.offered))
    d.llm.then(call("identify_caller"))
    await d.say("my mobile is 0000000001")
    d.llm.then(call("propose_appointment", slot_id=first))
    out = await d.verify()
    assert out.reply.startswith("Thank you, you are verified. I can book") and "Shall I confirm" in out.reply
    assert f"slot_id {first}" in d.llm.seen[-1][0]  # the model still has the times it offered
    assert "is booked for" in (await d.say("yes")).reply


async def test_verification_succeeds_even_if_the_model_is_down(desk):
    d = desk
    d.llm.then(call("identify_caller"))
    await d.say("my mobile is 0000000001")
    d.llm.then(LLMUnavailable("HTTP_503"))
    assert (await d.verify()).reply == "Thank you, you are verified. What can I help you with?"


async def test_staff_feed_needs_the_token_and_sends_live_events(db_url):
    """A real server and a real WebSocket client."""
    import asyncio
    import socket

    import aiohttp
    import uvicorn

    from app.config import get_settings
    from app.main import create_app

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(create_app(db_url, sweep=False), host="127.0.0.1", port=port, log_level="error"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    try:
        async with aiohttp.ClientSession(f"http://127.0.0.1:{port}") as http:
            async with http.ws_connect("/ws/staff") as bad:
                await bad.send_str("wrong")
                await bad.receive()
                assert bad.close_code == 4401
            async with http.ws_connect("/ws/staff") as feed:
                await feed.send_str(get_settings().staff_token.get_secret_value())
                assert (await feed.receive_json(timeout=5))["event_type"] == "CONNECTED"
                async with http.post("/api/calls", json={}) as r:
                    call_id = (await r.json())["call_id"]
                got = await feed.receive_json(timeout=5)
                assert (got["event_type"], got["journey_id"]) == ("JOURNEY_STARTED", call_id)
    finally:
        server.should_exit = True
        await task


@pytest.mark.parametrize(
    "words,lang",
    [
        ("bukhar ke liye kaunsi dawai lu", "hi"), ("papa ko saans nahi aa rahi", "hi"), ("मुझे डॉक्टर चाहिए", "hi"),
        ("pehli baar aa raha hu kaunse documents lane padenge", "hi"), ("I want to see a doctor tomorrow", "en"),
        ("do I need to fast before the test", "en"),
    ],
)
def test_language_detection(words, lang):
    from app.orchestrator.engine import detect_language

    assert detect_language(words, "en") == lang


@pytest.mark.parametrize(
    "asked,made_up,tool,real",
    [
        ("okay and then", "You are at token 1 and there is no one ahead of you.", "visit_status", "."),
        ("What is my visit status now?", "You are not yet called in, please wait.", "visit_status", "."),
        ("mera token kya hai", "कृपया थोड़ा इंतजार करें।", "visit_status", "."),
        ("how much is my pending bill", "Let me see, nothing to worry about.", "bill_status", "1400 rupees due"),
        ("okay and then", "You owe 50 rupees.", "bill_status", "1400 rupees due"),
        ("is my report ready", "It should be done by now.", "report_status", "not ready yet"),
    ],
)
async def test_model_cannot_state_live_facts_from_memory(desk, asked, made_up, tool, real):
    d = desk
    await verified(d)
    d.llm.then(Reply(made_up))
    out = await d.say(asked)
    assert made_up not in out.reply and re.search(real, out.reply), out.reply
    assert out.source == "RULE" and [t["tool"] for t in out.tools] == [tool]


async def test_lookup_is_not_forced_on_other_questions(desk):
    d = desk
    await verified(d)
    d.llm.then(Reply("Which day would you like?"))
    assert (await d.say("I want to book an appointment")).reply == "Which day would you like?"


async def test_visit_status_after_a_follow_up_is_booked_mentions_both(desk):
    d = desk
    await book_as_new_patient(d)
    (appt, *_), = await d.appointments()
    for _ in range(2):
        await d.api.call("POST", f"/appointments/{appt}/advance-stage", 200, staff=True)
    slot = (await d.api.slots())[0]
    await d.api.book(d.s.journey_id, await d.api.confirmed(d.s.journey_id, slot), status=200)
    d.s.pending = None
    d.llm.then(call("visit_status"))
    reply = (await d.say("what is my visit status")).reply
    assert "last visit is complete" in reply and "next appointment is with" in reply


async def test_outage_apology_is_not_shown_to_the_model_later(desk):
    d = desk
    d.llm.then(LLMUnavailable("HTTP_503"))
    assert "trouble right now" in (await d.say("I need a bone doctor tomorrow")).reply
    d.llm.then(Reply("What time suits you?"))
    await d.say("are you there now")
    history = d.llm.seen[-1][1]
    assert ("user", "I need a bone doctor tomorrow") in history  # the request itself is kept
    assert not any("trouble right now" in words for _, words in history)
