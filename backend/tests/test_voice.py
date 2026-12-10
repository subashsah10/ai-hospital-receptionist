"""The worker's own logic, with a fake session and backend. Real audio is checked in scripts/check_call.py."""

import asyncio
import json

import httpx
import pytest

from app.voice import worker
from app.voice.worker import Call


class Handle:
    def __init__(self, interrupted=False):
        self.interrupted = interrupted

    async def wait_for_playout(self):
        pass


class Session:
    user_state = "listening"

    def __init__(self):
        self.log, self.tts, self.interrupted = [], self, False

    def update_options(self, target_language_code):
        self.log.append(("voice", target_language_code))

    def say(self, text):
        self.log.append(("say", text))
        return Handle(self.interrupted)

    def interrupt(self, force=False):
        self.log.append(("interrupt", force))

    @property
    def said(self):
        return [t for k, t in self.log if k == "say"]


@pytest.fixture
async def rig(monkeypatch):
    for name in ("FINAL_WAIT_S", "JOIN_WAIT_S", "GOODBYE_WAIT_S", "PLAYOUT_TAIL_S"):
        monkeypatch.setattr(worker, name, 0.05)
    sent = []

    class Rig:
        down = end = False

    def answer(request):
        path = request.url.path.rsplit("/", 1)[-1]
        sent.append((path, json.loads(request.content) if request.content else None))
        if rig.down:
            raise httpx.ConnectError("down")
        return httpx.Response(200, json={"reply": "Okay.", "language": "en", "spans_ms": {"llm": 5}, "end_call": rig.end})

    rig = Rig()
    rig.sent, rig.session = sent, Session()
    rig.events = []

    async def notify(message):
        rig.events.append(message["type"])

    async def hang_up():
        rig.events.append("hang up")

    http = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://b/api/calls/x")
    rig.call = Call(rig.session, http, notify, hang_up)
    rig.turns = lambda: [b for p, b in sent if p == "turn"]
    yield rig
    await rig.call.close()


async def settle(seconds=0.02):
    await asyncio.sleep(seconds)


async def test_red_flag_in_a_partial_stops_speech_at_once_and_holds_once(rig):
    rig.call.heard("mujhe chest", False)
    assert rig.session.log == []
    rig.call.heard("mujhe chest mein pain", False)
    assert rig.session.log == [("interrupt", True)]  # before any network call
    rig.call.heard("mujhe chest mein pain ho raha", False)
    await settle()
    assert [p for p, _ in rig.sent] == ["partial"]


async def test_red_flag_without_a_final_is_still_answered(rig):
    rig.call.heard("I have chest pain", False)
    await settle(0.15)
    assert [t["text"] for t in rig.turns()] == ["I have chest pain"] and rig.session.said == ["Okay."]


async def test_final_cancels_the_fallback_so_there_is_one_turn(rig):
    rig.call.heard("I have chest pain", False)
    rig.call.heard("I have chest pain now", True)
    await rig.call.turn("I have chest pain now")
    await settle(0.15)
    assert [p for p, _ in rig.sent].count("turn") == 1


async def test_backend_down_still_gives_emergency_guidance(rig):
    rig.down = True
    await rig.call.turn("mere papa behosh ho gaye hain")
    assert "112" in rig.session.said[0] and ("voice", "hi-IN") in rig.session.log
    await rig.call.turn("I want to book an appointment")
    assert "do not treat it as done" in rig.session.said[1]


async def test_timing_counts_only_real_browser_audio(rig):
    c = rig.call
    c.speech_started(100.0)
    c.timing.first_partial, c.timing.speech_end, c.timing.final = 100.3, 102.0, 102.2
    t = c.timing
    t.asked, t.answered = 102.2, 102.5
    c.awaiting_audio = t
    c.agent_spoke(102.9)
    assert "total_ms" not in t.as_body()
    c.browser_heard(102.4)  # older than the reply, so it belongs to earlier speech
    assert t.audible is None
    c.browser_heard(103.0)
    assert t.as_body() == {
        "stt_partial_ms": 300, "stt_final_ms": 200, "turn_ms": 300, "tts_ms": 400, "total_ms": 1000, "interrupted": False
    }


# --- pauses and unheard replies -------------------------------------------------------


async def test_sentence_split_by_a_pause_is_sent_as_one_turn(rig):
    rig.session.user_state = "speaking"  # already talking again when the first piece is transcribed
    await rig.call.submit("I have a problem", 100.0)
    assert rig.turns() == []
    rig.session.user_state = "listening"
    await rig.call.submit("in my heart", 103.0)
    await settle(0.15)
    assert [t["text"] for t in rig.turns()] == ["I have a problem in my heart"]


async def test_noise_after_a_sentence_does_not_lose_it(rig):
    rig.session.user_state = "speaking"
    await rig.call.submit("book a doctor", 100.0)
    await settle(0.1)
    rig.session.user_state = "listening"
    await settle(0.2)
    assert [t["text"] for t in rig.turns()] == ["book a doctor"]


async def test_red_flag_is_never_held_back_to_join_pieces(rig):
    rig.session.user_state = "speaking"
    await rig.call.submit("I have chest pain", 100.0)
    assert [t["text"] for t in rig.turns()] == ["I have chest pain"]


async def test_words_begun_before_the_reply_played_are_marked(rig):
    c = rig.call
    await c.submit("my chest feels odd", 100.0)
    await c.submit("since yesterday", 101.0)  # our question has not started playing
    c.agent_spoke(110.0)
    await c.submit("yes", 110.4)  # it has, but too little of it was heard
    c.agent_spoke(120.0)
    await c.submit("no", 122.0)
    assert [t["heard_reply"] for t in rig.turns()] == [True, False, False, True]


# --- ending the call --------------------------------------------------------------------


async def test_call_ends_after_the_goodbye_is_played(rig):
    rig.end = True
    await rig.call.submit("bye", 100.0)
    assert "ended" not in rig.events
    await settle(0.2)
    assert rig.events == ["ended", "hang up"] and [p for p, _ in rig.sent].count("end") == 1
    await rig.call.close()
    assert [p for p, _ in rig.sent].count("end") == 1  # told once


async def test_speaking_over_the_goodbye_keeps_the_call(rig):
    rig.end = rig.session.interrupted = True
    await rig.call.submit("bye", 100.0)
    rig.end = rig.session.interrupted = False
    await rig.call.submit("wait, one more thing", 101.0)
    await settle(0.25)
    assert "hang up" not in rig.events


async def test_noise_over_the_goodbye_still_ends_the_call(rig):
    rig.end = rig.session.interrupted = True
    await rig.call.submit("bye", 100.0)
    await settle(0.25)
    assert "hang up" in rig.events
