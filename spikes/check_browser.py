r"""Day 0: the mic test in real headless Chrome, with synthetic speech as the microphone.

Needs voice_echo.py and mic_server.py running. Read the results in the worker's output.

    .\.venv\Scripts\python spikes\check_browser.py

Proves Chrome -> LiveKit -> Sarvam -> Chrome and interruption timing. It does not
prove real microphones, room noise, echo or accents; a person still has to test those.
"""

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import aiohttp
from dotenv import load_dotenv
from livekit import rtc
from livekit.plugins import sarvam

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")
CHROME = Path(os.environ["ProgramFiles"]) / "Google/Chrome/Application/chrome.exe"
RATE = 48000
# (silence before the phrase in seconds, language, phrase). The later ones land during the reply.
SCRIPT = [
    (10, "en-IN", "I want to book an appointment tomorrow."),
    (5, "en-IN", "Wait, stop. Please make it Friday instead."),
    (5, "hi-IN", "Mujhe chest mein pain ho raha hai."),
]

CONNECT_WITHOUT_MIC = """(async () => {
  const p = (await navigator.permissions.query({ name: "microphone" })).state;
  const { url, token } = await (await fetch("/token")).json();
  const r = new LivekitClient.Room();
  try { await r.connect(url, token); return p + ": connected"; }
  catch (e) { return p + ": " + e.message; }
  finally { await r.disconnect(); }
})()"""


async def make_wav(path: Path) -> float:
    pcm = b""
    async with aiohttp.ClientSession() as http:
        for gap, lang, text in SCRIPT:
            pcm += b"\0" * (RATE * 2 * gap)
            print(f"speech starts {len(pcm) / RATE / 2:5.1f}s after the mic opens: {text}")
            tts = sarvam.TTS(model="bulbul:v4-flash", target_language_code=lang, http_session=http)
            resampler = None
            async with tts.synthesize(text) as stream:
                async for ev in stream:
                    resampler = resampler or rtc.AudioResampler(ev.frame.sample_rate, RATE)
                    pcm += b"".join(bytes(f.data) for f in resampler.push(ev.frame))
            pcm += b"".join(bytes(f.data) for f in resampler.flush())
            await tts.aclose()
    pcm += b"\0" * (RATE * 2 * 12)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm)
    return len(pcm) / RATE / 2


async def main() -> int:
    tmp = Path(tempfile.mkdtemp(dir=ROOT / ".cache" / "tmp"))
    wav = tmp / "mic.wav"
    seconds = await make_wav(wav)
    log = open(tmp / "chrome.log", "w+", encoding="utf-8", errors="replace")
    chrome = subprocess.Popen(
        [
            str(CHROME), "--headless=new", f"--user-data-dir={tmp / 'profile'}", "--no-first-run",
            "--use-fake-device-for-media-stream",
            f"--use-file-for-fake-audio-capture={wav}%noloop", "--autoplay-policy=no-user-gesture-required",
            "--enable-logging=stderr", "--remote-debugging-port=9333", "http://localhost:8090/",
        ],
        stdout=log, stderr=log,
    )
    page = before = ""
    try:
        async with aiohttp.ClientSession() as http:
            for _ in range(40):
                try:
                    tabs = await (await http.get("http://127.0.0.1:9333/json")).json()
                    url = next(t["webSocketDebuggerUrl"] for t in tabs if t["type"] == "page")
                    break
                except (aiohttp.ClientError, StopIteration):
                    await asyncio.sleep(0.5)
            async with http.ws_connect(url) as ws:

                async def cdp(method, **params):
                    await ws.send_json({"id": 1, "method": method, "params": params})
                    while (m := await ws.receive_json()).get("id") != 1:
                        pass
                    return m["result"]

                async def js(code):
                    r = await cdp("Runtime.evaluate", expression=code, awaitPromise=True, userGesture=True)
                    return r["result"].get("value")

                await asyncio.sleep(2)
                # A first-time visitor has not allowed the microphone yet.
                before = await js(CONNECT_WITHOUT_MIC)
                await cdp("Browser.grantPermissions", origin="http://localhost:8090", permissions=["audioCapture"])
                await js("go.click()")
                await asyncio.sleep(seconds)
                page = await js("out.textContent")
    finally:
        subprocess.run(["taskkill", "/PID", str(chrome.pid), "/T", "/F"], capture_output=True)
        log.close()
        await asyncio.sleep(1)
        shutil.rmtree(tmp, ignore_errors=True)
    print("\nConnecting before the microphone is allowed ->", before)
    print("\nPage log, microphone first:\n" + page)
    ok = "receiving agent audio" in page
    print("PASS: Chrome received the agent's audio" if ok else "FAIL: Chrome never received the agent's audio")
    return 0 if ok else 1


sys.exit(asyncio.run(main()))
