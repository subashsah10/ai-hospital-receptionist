r"""Voice worker: microphone -> Sarvam STT -> the same turn function as text -> Sarvam TTS.

    cd backend;  ..\.venv\Scripts\python -m app.voice.worker dev

One owner per job: Silero starts an interruption, Sarvam's server ends the turn.
There is no LLM here. The backend decides every word; this process only listens,
speaks, stops speaking on a red flag, and measures. Transcripts are never logged.
"""

import asyncio
import json
import logging
import time
from typing import Any

import httpx
from livekit import rtc
from livekit.agents import Agent, AgentSession, JobContext, JobProcess, StopResponse, WorkerOptions, cli
from livekit.agents.voice.agent_session import SessionConnectOptions
from livekit.plugins import sarvam, silero

from app.calls import AGENT_NAME
from app.config import get_settings
from app.orchestrator.engine import detect_language
from app.orchestrator.scripts import say
from app.safety.pii_masker import install_log_masking
from app.safety.red_flag_gate import Decision, Urgency, evaluate, join_pieces

log = logging.getLogger("receptionist.voice")
TURN_TIMEOUT_S = 40.0
FINAL_WAIT_S = 2.5  # a red flag with no final transcript is acted on after this; the backend's own limit is 4 s
POLL_S = 0.7
AUDIBLE_WAIT_S = 4.0
HEARD_AFTER_S = 1.0  # an answer must begin at least this long after our question started playing
JOIN_WAIT_S = 1.3  # after a resumed sentence ends, how long to wait for its transcript
JOIN_MAX_S = 8.0
GOODBYE_WAIT_S = 6.0  # if the caller speaks over the goodbye and then says nothing, hang up after this
PLAYOUT_TAIL_S = 0.6  # audio still on its way to the browser when the worker has finished sending it


def is_urgent(text: str) -> bool:
    r = evaluate(text)
    return r.decision is Decision.ESCALATE and r.urgency is Urgency.URGENT


def _ms(start: float | None, end: float | None) -> int | None:
    return round((end - start) * 1000) if start and end and end >= start else None


class Timing:
    """Wall-clock marks for one caller turn."""

    def __init__(self) -> None:
        self.speech_start: float | None = None
        self.first_partial: float | None = None
        self.speech_end: float | None = None
        self.final: float | None = None
        self.asked: float | None = None
        self.answered: float | None = None
        self.spoke: float | None = None
        self.audible: float | None = None  # reported by the browser
        self.spans: dict[str, int] = {}
        self.interrupted = False

    def as_body(self) -> dict[str, Any]:
        body = {
            "stt_partial_ms": _ms(self.speech_start, self.first_partial),
            "stt_final_ms": _ms(self.speech_end, self.final),
            "turn_ms": _ms(self.asked, self.answered),
            "tts_ms": _ms(self.answered, self.spoke),
            "total_ms": _ms(self.speech_end, self.audible),
            **{f"{k}_ms": self.spans.get(k) for k in ("safety", "llm", "tool")},
        }
        return {k: v for k, v in body.items() if v is not None} | {"interrupted": self.interrupted}


class Call:
    """One caller. Talks to the backend and to the LiveKit session."""

    def __init__(self, session: Any, http: httpx.AsyncClient, notify: Any = None, hang_up: Any = None) -> None:
        self.session, self.http, self.notify, self.hang_up = session, http, notify, hang_up
        self.parts: list[str] = []  # pieces of one sentence, split by the caller's pauses
        self.parts_began: float | None = None
        self.joining: asyncio.Task[None] | None = None
        self.reply_began: float | None = None  # when our latest reply started playing; None until it does
        self.replied = False
        self.turns = 0
        self.ended = False
        self.language = "en"
        self.timing = Timing()
        self.previous_start: float | None = None
        self.awaiting_audio: Timing | None = None
        self.red_flag: asyncio.Task[None] | None = None
        self.flagged = False
        self.lock = asyncio.Lock()
        self.tasks: set[asyncio.Task[Any]] = set()

    def spawn(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    # --- listening -------------------------------------------------------------

    def resumed(self) -> bool:
        """True if the caller has started the next piece before the transcript of the last one was ready."""
        return self.session.user_state == "speaking" and self.timing.speech_end is None

    def speech_started(self, at: float) -> None:
        self.previous_start = self.timing.speech_start
        self.timing = Timing()
        self.timing.speech_start = at

    def speech_ended(self, at: float) -> None:
        self.timing.speech_end = at

    def heard(self, text: str, final: bool) -> None:
        """Every transcript chunk. The rules run here, before anything else sees the words."""
        if not text.strip():
            return
        now = time.time()
        if final:
            self.timing.final = now
        elif self.timing.first_partial is None:
            self.timing.first_partial = now
        if is_urgent(text):
            self.session.interrupt(force=True)
            if not self.flagged:
                self.flagged = True
                log.warning("red flag in a %s transcript; speech stopped", "final" if final else "partial")
                self.spawn(self._hold(text))
        if final:
            self._cancel_red_flag_timer()
        elif self.flagged:
            # Keep the newest wording, in case the final never comes.
            self._cancel_red_flag_timer()
            self.red_flag = self.spawn(self._no_final(text))

    def _cancel_red_flag_timer(self) -> None:
        if self.red_flag:
            self.red_flag.cancel()
            self.red_flag = None

    async def _hold(self, text: str) -> None:
        try:
            await self.http.post("/partial", json={"text": text[:2000]}, timeout=5)
        except httpx.HTTPError:
            log.error("could not place a safety hold")

    async def _no_final(self, text: str) -> None:
        await asyncio.sleep(FINAL_WAIT_S)
        self.red_flag = None
        log.warning("no final transcript after a red flag; acting on the partial")
        self.spawn(self.turn(text, self.timing.speech_start))

    # --- answering ---------------------------------------------------------------

    async def submit(self, text: str, began: float | None) -> None:
        """A finished piece of speech. If the caller is already talking again, join the pieces first."""
        self.parts.append(text)
        self.parts_began = self.parts_began or began
        if self.joining:
            self.joining.cancel()
            self.joining = None
        if self.session.user_state == "speaking" and not is_urgent(join_pieces(*self.parts)):
            self.joining = self.spawn(self._join_later())
        else:
            await self._flush()

    async def _join_later(self) -> None:
        """The next piece normally arrives through submit(). This covers a cough or noise that has no words."""
        limit = time.monotonic() + JOIN_MAX_S
        while self.session.user_state == "speaking" and time.monotonic() < limit:
            await asyncio.sleep(0.05)
        await asyncio.sleep(JOIN_WAIT_S)
        self.joining = None
        self.spawn(self._flush())  # in its own task, so a later piece cannot cancel a turn in progress

    async def _flush(self) -> None:
        text, began = join_pieces(*self.parts), self.parts_began
        self.parts, self.parts_began = [], None
        if text:
            await self.turn(text, began)

    def heard_reply(self, began: float | None) -> bool:
        """False if these words began before our last reply could be heard, so they cannot answer it."""
        if not self.replied or began is None:
            return True
        return self.reply_began is not None and began >= self.reply_began + HEARD_AFTER_S

    async def turn(self, text: str, began: float | None = None) -> None:
        async with self.lock:
            timing = self.timing
            self.flagged = False
            self.turns += 1
            timing.asked = time.time()
            end = False
            body = {"text": text[:2000], "heard_reply": self.heard_reply(began)}
            try:
                r = await self.http.post("/turn", json=body, timeout=TURN_TIMEOUT_S)
                r.raise_for_status()
                body = r.json()
                reply, self.language = body["reply"], body["language"]
                timing.spans, end = body["spans_ms"], body.get("end_call", False)
            except (httpx.HTTPError, ValueError, KeyError) as e:
                log.error("the backend did not answer: %s", type(e).__name__)
                self.language = detect_language(text, self.language)
                reply = say("urgent_unsent" if is_urgent(text) else "his_down", self.language)
            timing.answered = time.time()
            self.speak(reply, self.language, timing, end)

    def speak(self, text: str, language: str, timing: Timing | None = None, end: bool = False) -> None:
        self.session.tts.update_options(target_language_code="hi-IN" if language == "hi" else "en-IN")
        self.awaiting_audio = timing
        self.reply_began, self.replied = None, True
        handle = self.session.say(text)
        self.spawn(self._after(handle, timing))
        if end:
            self.spawn(self._end_after(handle, self.turns))

    async def _end_after(self, handle: Any, turn: int) -> None:
        """Hang up once the goodbye has been played. If the caller speaks over it, listen first."""
        await handle.wait_for_playout()
        if handle.interrupted:
            await asyncio.sleep(GOODBYE_WAIT_S)
            while self.session.user_state == "speaking" or self.parts or self.lock.locked():
                await asyncio.sleep(0.2)
            if self.turns != turn:
                return  # they said something, and that turn decided what happens
        else:
            await asyncio.sleep(PLAYOUT_TAIL_S)
        await self.finish()

    async def finish(self) -> None:
        if self.ended:
            return
        self.ended = True
        log.info("the caller is done; ending the call")
        if self.notify:
            await self.notify({"type": "ended"})
        await self._post_end()
        if self.hang_up:
            await self.hang_up()

    async def _post_end(self) -> None:
        try:
            await self.http.post("/end", timeout=5)
        except httpx.HTTPError:
            log.warning("could not tell the backend that the call ended")

    async def _after(self, handle: Any, timing: Timing | None) -> None:
        await handle.wait_for_playout()
        if handle.interrupted and self.notify:
            await self.notify({"type": "interrupted"})
        if not timing:
            return
        timing.interrupted = handle.interrupted
        if timing.audible is None:
            await asyncio.sleep(0 if handle.interrupted else 0.5)
        try:
            token = get_settings().service_token.get_secret_value()
            await self.http.post("/timing", json=timing.as_body(), headers={"X-Service-Token": token}, timeout=5)
        except httpx.HTTPError:
            log.warning("could not store a timing")

    def agent_spoke(self, at: float) -> None:
        if self.reply_began is None:
            self.reply_began = at
        if self.awaiting_audio and self.awaiting_audio.spoke is None:
            self.awaiting_audio.spoke = at

    def browser_heard(self, at: float) -> None:
        """The browser's clock. Comparable only because the browser runs on this PC."""
        t = self.awaiting_audio
        if t and t.audible is None and t.answered and t.answered <= at <= t.answered + AUDIBLE_WAIT_S + 10:
            t.audible = at

    async def poll(self) -> None:
        """Greeting, replies to a typed code, and news from staff."""
        while not self.ended:
            try:
                if self.session.user_state != "speaking" and not self.lock.locked() and not self.parts:
                    r = await self.http.get("/speech", timeout=5)
                    if r.status_code == 404:
                        return  # the call has ended
                    r.raise_for_status()
                    for item in r.json():
                        self.language = item["language"]
                        self.speak(item["text"], item["language"])
            except (httpx.HTTPError, ValueError):
                log.warning("could not ask the backend for news")
            await asyncio.sleep(POLL_S)

    async def missed(self) -> None:
        """The STT connection dropped. LiveKit reopens it; the words in progress are lost."""
        if self.timing.speech_start and not self.timing.final and not self.flagged:
            self.speak(say("missed", self.language), self.language)

    async def close(self) -> None:
        for t in list(self.tasks):
            t.cancel()
        if not self.ended:
            self.ended = True
            await self._post_end()
        await self.http.aclose()


class Receptionist(Agent):
    def __init__(self, call: Call) -> None:
        super().__init__(instructions="The backend writes every reply.")
        self.call = call

    async def on_user_turn_completed(self, turn_ctx: Any, new_message: Any) -> None:
        if text := (new_message.text_content or "").strip():
            await self.call.submit(text, self.call.timing.speech_start if not self.call.resumed() else self.call.previous_start)
        raise StopResponse()


def prewarm(proc: JobProcess) -> None:
    proc.userdata["vad"] = silero.VAD.load()


async def entrypoint(ctx: JobContext) -> None:
    install_log_masking()
    cfg = get_settings()
    job = json.loads(ctx.job.metadata)
    key = cfg.sarvam_api_key.get_secret_value()
    session = AgentSession(
        stt=sarvam.STTRealtime(
            language="auto", mode="codemix", api_key=key, stream_type=cfg.sarvam_stt_stream,
            vad_min_silence_ms=cfg.sarvam_stt_silence_ms,
            **({"base_url": cfg.sarvam_stt_url} if cfg.sarvam_stt_url else {}),
        ),
        tts=sarvam.TTS(
            model=cfg.sarvam_tts_model, speaker=cfg.sarvam_tts_speaker, target_language_code="en-IN", api_key=key
        ),
        vad=ctx.proc.userdata["vad"],
        turn_handling={
            "turn_detection": "stt",
            "endpointing": {"min_delay": 0.0},
            "interruption": {"mode": "vad", "min_duration": 0.3},
            "preemptive_generation": {"enabled": False},  # nothing may run before the safety gate
        },
        conn_options=SessionConnectOptions(max_unrecoverable_errors=20),  # keep reopening a dropped STT connection
    )

    async def notify(message: dict[str, Any]) -> None:
        try:
            await ctx.room.local_participant.publish_data(json.dumps(message), topic="call")
        except Exception as e:  # the screen indicator is optional
            log.warning("could not notify the browser: %s", type(e).__name__)

    http = httpx.AsyncClient(
        base_url=f"{cfg.backend_url}/api/calls/{job['call_id']}", headers={"X-Call-Token": job["call_token"]}
    )

    async def hang_up() -> None:
        await asyncio.sleep(0.5)  # let the "ended" message reach the browser first
        await ctx.delete_room()
        ctx.shutdown("caller finished")

    call = Call(session, http, notify, hang_up)

    @session.on("user_input_transcribed")
    def _(ev: Any) -> None:
        call.heard(ev.transcript, ev.is_final)

    @session.on("user_state_changed")
    def _(ev: Any) -> None:
        at = ev.speech_timestamp or ev.created_at
        if ev.new_state == "speaking":
            call.speech_started(at)
        elif ev.old_state == "speaking":
            call.speech_ended(at)

    @session.on("agent_state_changed")
    def _(ev: Any) -> None:
        if ev.new_state == "speaking":
            call.agent_spoke(ev.created_at)

    @session.on("error")
    def _(ev: Any) -> None:
        kind = getattr(ev.error, "type", "error")
        log.error("%s: %s", kind, type(getattr(ev.error, "error", ev.error)).__name__)
        if kind == "stt_error":
            call.spawn(call.missed())
        if kind == "tts_error" and not ev.error.recoverable:
            call.spawn(notify({"type": "no_voice"}))  # the caller cannot hear us, so the screen must say so

    @ctx.room.on("data_received")
    def _(packet: rtc.DataPacket) -> None:
        if packet.topic == "call":
            try:
                message = json.loads(packet.data)
                if message.get("type") == "audible":
                    call.browser_heard(float(message["at"]) / 1000)
            except (ValueError, KeyError, TypeError, AttributeError):
                pass

    ctx.add_shutdown_callback(call.close)
    await ctx.connect()
    await session.start(agent=Receptionist(call), room=ctx.room)
    call.spawn(call.poll())


if __name__ == "__main__":
    s = get_settings()
    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint, prewarm_fnc=prewarm, agent_name=AGENT_NAME, ws_url=s.livekit_url,
            api_key=s.livekit_api_key, api_secret=s.livekit_api_secret.get_secret_value(),
        )
    )
