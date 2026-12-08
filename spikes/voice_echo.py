r"""Day 0: browser mic -> Sarvam STT -> fixed reply -> Sarvam TTS -> browser, with barge-in. No LLM.

Terminal 1:  .\.venv\Scripts\python spikes\voice_echo.py dev
Terminal 2:  .\.venv\Scripts\python spikes\mic_server.py     then open http://localhost:8090

One owner per job: Silero starts an interruption, Sarvam's server VAD ends the turn.
Transcripts are printed for this test only. Say nothing personal.
"""

import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT / "backend"))

from livekit.agents import Agent, AgentSession, JobContext, StopResponse, WorkerOptions, cli  # noqa: E402
from livekit.plugins import sarvam, silero  # noqa: E402

from app.safety.red_flag_gate import Decision, evaluate  # noqa: E402


class Echo(Agent):
    def __init__(self) -> None:
        super().__init__(instructions="echo")
        self.turns = 0

    async def on_user_turn_completed(self, turn_ctx, new_message) -> None:
        self.turns += 1
        heard = new_message.text_content or ""
        print(f"[turn {self.turns}] {heard}", flush=True)
        self.session.say(
            f"You said: {heard}. Now I will keep talking for a while, so that you can interrupt me. "
            "The hospital reception is open every day, and you can stop me at any moment by speaking."
        )
        raise StopResponse()


async def entrypoint(ctx: JobContext) -> None:
    await ctx.connect()
    session = AgentSession(
        stt=sarvam.STTRealtime(language="auto", mode="codemix"),
        tts=sarvam.TTS(model=os.getenv("SARVAM_TTS_MODEL", "bulbul:v3"), target_language_code="en-IN"),
        vad=silero.VAD.load(),
        turn_handling={
            "turn_detection": "stt",
            "endpointing": {"min_delay": 0.0},
            "interruption": {"mode": "vad", "min_duration": 0.3},
            "preemptive_generation": {"enabled": False},  # nothing may run before the safety gate
        },
    )
    t0 = time.perf_counter()

    def log(msg: str) -> None:
        print(f"{time.perf_counter() - t0:7.2f}s {msg}", flush=True)

    @session.on("user_input_transcribed")
    def _(ev):
        log(f"{'FINAL  ' if ev.is_final else 'partial'} {ev.transcript}")
        if evaluate(ev.transcript).decision is Decision.ESCALATE:
            log("RED FLAG: stopping speech")
            session.interrupt()

    @session.on("user_state_changed")
    def _(ev):
        log(f"user {ev.old_state} -> {ev.new_state}")

    @session.on("agent_state_changed")
    def _(ev):
        log(f"agent {ev.old_state} -> {ev.new_state}")

    @session.on("error")
    def _(ev):
        log(f"ERROR {type(ev.error).__name__}")

    await session.start(agent=Echo(), room=ctx.room)
    session.say("Hello. This is a browser voice test. Please say something.")


if __name__ == "__main__":
    cli.run_app(WorkerOptions(entrypoint_fnc=entrypoint))
