r"""Day 0: Sarvam TTS, then realtime STT on that audio. Do partials arrive before the final?

    .\.venv\Scripts\python spikes\check_sarvam.py

Audio is synthetic speech played in real time, so this proves access, events and
rough timing. It does not prove accuracy on real voices or microphones.
"""

import asyncio
import os
import sys
import time
from pathlib import Path

import aiohttp
from dotenv import load_dotenv
from livekit import rtc
from livekit.agents import stt
from livekit.plugins import sarvam

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from app.safety.red_flag_gate import Decision, evaluate  # noqa: E402

load_dotenv(ROOT / ".env")
if not os.getenv("SARVAM_API_KEY"):
    sys.exit("BLOCKED: SARVAM_API_KEY is empty in .env")

PHRASES = {
    "English": ("en-IN", "I want to book an appointment tomorrow, but I am having chest pain right now."),
    "Hindi": ("hi-IN", "मुझे कल का अपॉइंटमेंट चाहिए, लेकिन मेरे सीने में दर्द हो रहा है।"),
    "Hinglish": ("hi-IN", "Mujhe kal ka appointment chahiye, lekin mujhe chest mein pain ho raha hai."),
}
STT_CONFIGS = [("auto", "transcribe"), ("auto", "codemix"), ("hi-IN", "codemix")]


async def speak(http, model, lang, text):
    tts = sarvam.TTS(model=model, target_language_code=lang, http_session=http)
    start, first, frames = time.perf_counter(), None, []
    async with tts.synthesize(text) as stream:
        async for ev in stream:
            first = first or (time.perf_counter() - start) * 1000
            frames.append(ev.frame)
    await tts.aclose()
    return first, frames


async def listen(http, lang, mode, frames):
    engine = sarvam.STTRealtime(language=lang, mode=mode, http_session=http)
    resampler = rtc.AudioResampler(frames[0].sample_rate, 16000)
    pcm = b"".join(bytes(f.data) for src in frames for f in resampler.push(src))
    pcm += b"".join(bytes(f.data) for f in resampler.flush()) + b"\0" * 32000 * 2  # 2 s of silence
    step = 640  # 20 ms
    partials, finals, flagged_at = [], [], None
    t0 = time.perf_counter()

    async with engine.stream() as stream:

        async def push():
            for n, i in enumerate(range(0, len(pcm) - step, step)):
                stream.push_frame(rtc.AudioFrame(pcm[i : i + step], 16000, 1, step // 2))
                await asyncio.sleep(max(0, t0 + (n + 1) * 0.02 - time.perf_counter()))
            stream.end_input()

        pusher = asyncio.create_task(push())
        try:
            async with asyncio.timeout(len(pcm) / 32000 + 15):
                async for ev in stream:
                    if ev.type not in (stt.SpeechEventType.INTERIM_TRANSCRIPT, stt.SpeechEventType.FINAL_TRANSCRIPT):
                        continue
                    at, said = time.perf_counter() - t0, ev.alternatives[0]
                    if flagged_at is None and evaluate(said.text).decision is Decision.ESCALATE:
                        flagged_at = at
                    (finals if ev.type is stt.SpeechEventType.FINAL_TRANSCRIPT else partials).append((at, said))
        except TimeoutError:
            print("    timed out waiting for the stream to end")
        finally:
            pusher.cancel()
            await asyncio.gather(pusher, return_exceptions=True)
    return partials, finals, flagged_at


async def main() -> int:
    failed = False
    async with aiohttp.ClientSession() as http:
        audio = {}
        print("TTS: time to first audio")
        for model in ("bulbul:v3", "bulbul:v4-flash"):
            for label, (lang, text) in PHRASES.items():
                try:
                    first, frames = await speak(http, model, lang, text)
                    assert frames, "no audio returned"
                    audio.setdefault(label, frames)
                    print(f"  PASS {model:16} {label:8} {first:5.0f} ms")
                except Exception as e:
                    failed = True
                    print(f"  FAIL {model:16} {label:8} {type(e).__name__}: {e}")
        print("\nSTTRealtime (saaras:v3-realtime)")
        for label, frames in audio.items():
            for lang, mode in STT_CONFIGS:
                try:
                    partials, finals, flagged = await listen(http, lang, mode, frames)
                except Exception as e:
                    failed = True
                    print(f"  FAIL {label:8} {lang}/{mode}: {type(e).__name__}: {e}")
                    continue
                ok = bool(partials and finals and partials[0][0] < finals[0][0])
                failed |= not ok
                gate = f"red flag seen at {flagged:.2f}s" if flagged else "RED FLAG MISSED"
                print(f"  {'PASS' if ok else 'FAIL'} {label:8} {lang}/{mode}: {len(partials)} partials, {len(finals)} finals, {gate}")
                for at, said in finals:
                    print(f"       final {at:.2f}s [{said.language}] {said.text}")
    return int(failed)


sys.exit(asyncio.run(main()))
