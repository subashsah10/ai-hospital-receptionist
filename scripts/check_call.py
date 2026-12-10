r"""End-to-end voice check: real headless Chrome on /call, synthetic speech as the microphone.

Needs the whole stack running (scripts\stack.ps1). Uses Sarvam credit for speech.

    .\.venv\Scripts\python scripts\check_call.py urgent
    .\.venv\Scripts\python scripts\check_call.py new
    .\.venv\Scripts\python scripts\check_call.py returning
    .\.venv\Scripts\python scripts\check_call.py heart

The caller answers whatever the receptionist last asked, once the page shows "Listening".
In the urgent call the red flag is spoken over a reply, to test interruption.
This does not prove real microphones, room noise or accents. A person must still do that.
"""

import asyncio
import base64
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import wave
from pathlib import Path

import aiohttp

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from livekit.plugins import sarvam  # noqa: E402

from app.config import get_settings  # noqa: E402

CHROME = Path(os.environ["ProgramFiles"]) / "Google/Chrome/Application/chrome.exe"
PAGE = "http://127.0.0.1:3000/call"
PORT = 9334
DIGITS = "zero one two three four five six seven eight nine".split()
NEW_PHONE = [DIGITS[int(c)] for c in "12" + str(uuid.uuid4().int)[:8]]


def aloud(words: list[str]) -> str:
    return f"My number is {' '.join(words[:5])}, {' '.join(words[5:])}."


# What the caller says, chosen by the receptionist's latest words. First match wins.
ASKED = {
    "new": [
        (r"How can I help", "I want to see a general physician tomorrow morning."),
        (r"simulated text message", "Yes, please."),
        (r"yes or no", "Yes."),
        (r"full name", "My name is Demo Anita and I was born in nineteen ninety."),
        (r"(?:mobile|phone|contact) number|your number", aloud(NEW_PHONE)),
        (r"remaining digits", " ".join(NEW_PHONE[5:]) + "."),
        (r"simulated message is in the inbox", "How should I prepare for a fasting blood test?"),
        (r"[AP]M|time", "The first one is fine."),
    ],
    "returning": [
        (r"How can I help", "I want to move my heart doctor appointment to tomorrow morning."),
        (r"simulated text message", "No, thank you."),
        (r"yes or no", "Yes."),
        (r"verification code", "CODE"),
        (r"(?:mobile|phone|contact) number|your number", aloud(DIGITS[1:6] * 2)),
        (r"remaining digits", "one two three four five."),
        (r"will not send a message", "How do I prepare for an E C G?"),
        (r"[AP]M|time", "The first one is fine."),
        (r"", "Tomorrow morning please."),
    ],
    "heart": [
        (r"How can I help", "I have a problem | in my heart."),  # | is a pause long enough to split the sentence
        (r"dizziness or trouble breathing", "It is not serious. I just want an appointment tomorrow morning."),
        (r"verification code", "CODE"),
        (r"(?:mobile|phone|contact) number|your number", aloud(DIGITS[1:6] * 2)),
        (r"remaining digits", "one two three four five."),
        (r"", "A heart doctor, tomorrow morning please."),
    ],
    "urgent": [(r"How can I help", "I want to see a general physician tomorrow morning.")],
}
RED_FLAG = "Mujhe chest mein bahut dard ho raha hai."  # spoken over the second reply
# The receptionist must say all of these, in any order except the last, which ends the call.
EXPECT = {
    "urgent": ["112"],
    "heart": ["dizziness or trouble breathing right now", "Dr. Demo Kavita Menon"],
    "new": ["Is that correct", "May I save", "Shall I confirm", "is booked for", "8 hours before the test"],
    "returning": ["verification code", "move your appointment to", "is now with", "No fasting is needed"],
}
MAX_TURNS = 16
LAST_WORDS = "No, nothing else. Thank you, bye."  # the receptionist must then hang up by itself
PAUSE_S = 0.75

# Replaces the microphone with a stream the test can play speech into at any moment.
FAKE_MIC = """
(() => {
  const ctx = new AudioContext({ sampleRate: 48000 });
  const out = ctx.createMediaStreamDestination();
  const hum = ctx.createConstantSource(); hum.offset.value = 0; hum.connect(out); hum.start();
  navigator.mediaDevices.getUserMedia = async () => { await ctx.resume(); return out.stream; };
  window.__speak = async (b64) => {
    const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
    const src = ctx.createBufferSource();
    src.buffer = await ctx.decodeAudioData(bytes.buffer);
    src.connect(out); src.start();
    return new Promise(r => src.onended = () => r(src.buffer.duration));
  };
})()
"""
STATUS = "(document.querySelector('[role=status]')?.textContent ?? '')"
CAPTIONS = "[...document.querySelectorAll('[aria-label=Captions] p')].map(p => p.textContent).join('\\n')"


async def speech(http: aiohttp.ClientSession, lang: str, text: str) -> str:
    tts = sarvam.TTS(
        model="bulbul:v4-flash", speaker="shubh_enhi_companion", target_language_code=lang, http_session=http,
        api_key=get_settings().sarvam_api_key.get_secret_value(),
    )
    pcm, rate = b"", 0
    async with tts.synthesize(text) as stream:
        async for ev in stream:
            pcm, rate = pcm + bytes(ev.frame.data), ev.frame.sample_rate
    await tts.aclose()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return base64.b64encode(buf.getvalue()).decode()


class Page:
    def __init__(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        self.ws, self.n = ws, 0

    async def cdp(self, method: str, **params):
        self.n += 1
        await self.ws.send_json({"id": self.n, "method": method, "params": params})
        while (m := await self.ws.receive_json()).get("id") != self.n:
            pass
        if "error" in m:
            raise RuntimeError(m["error"]["message"])
        return m["result"]

    async def js(self, code: str):
        r = await self.cdp("Runtime.evaluate", expression=code, awaitPromise=True, userGesture=True, returnByValue=True)
        if "exceptionDetails" in r:
            raise RuntimeError(r["exceptionDetails"]["exception"].get("description", "")[:300])
        return r["result"].get("value")

    async def until(self, code: str, seconds: float, steady: float = 0.0) -> bool:
        """True once the expression has held for `steady` seconds."""
        end, since = time.monotonic() + seconds, None
        while time.monotonic() < end:
            if await self.js(code):
                since = since or time.monotonic()
                if time.monotonic() - since >= steady:
                    return True
            else:
                since = None
            await asyncio.sleep(0.1)
        return False

    async def shot(self, name: str) -> None:
        out = ROOT / ".cache" / "shots"
        out.mkdir(exist_ok=True)
        (out / name).write_bytes(base64.b64decode((await self.cdp("Page.captureScreenshot"))["data"]))


async def heard(page: Page) -> list[str]:
    """The receptionist's captions so far."""
    return [x for x in (await page.js(CAPTIONS)).split("\n") if x.startswith("Receptionist")]


async def run(name: str) -> int:
    tmp = Path(tempfile.mkdtemp(dir=ROOT / ".cache" / "tmp"))
    chrome = subprocess.Popen(
        [
            str(CHROME), "--headless=new", f"--user-data-dir={tmp}", "--no-first-run", "--window-size=1200,900",
            "--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
            "--autoplay-policy=no-user-gesture-required", f"--remote-debugging-port={PORT}", "about:blank",
        ],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        async with aiohttp.ClientSession() as http:
            url = None
            for _ in range(40):
                try:
                    tabs = await (await http.get(f"http://127.0.0.1:{PORT}/json")).json()
                    url = next(t["webSocketDebuggerUrl"] for t in tabs if t["type"] == "page")
                    break
                except (aiohttp.ClientError, StopIteration):
                    await asyncio.sleep(0.5)
            async with http.ws_connect(url, max_msg_size=0) as ws:
                page = Page(ws)
                await page.cdp("Page.enable")
                await page.cdp("Browser.grantPermissions", origin="http://127.0.0.1:3000", permissions=["audioCapture"])
                # A real (fake-device) microphone is opened first: Chrome needs that to show its network address.
                await page.cdp("Page.addScriptToEvaluateOnNewDocument", source=(
                    "window.__real = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);" + FAKE_MIC))
                await page.cdp("Page.navigate", url=PAGE)
                await page.until("document.readyState === 'complete'", 10)
                await asyncio.sleep(1)
                await page.js("window.__real({audio: true}).then(() => 1)")
                await page.js("[...document.querySelectorAll('button')].find(b => b.textContent === 'Start call').click()")
                if not await page.until(f"{STATUS}.includes('speaking')", 25):
                    print("FAIL: no greeting.", await page.js("document.querySelector('[role=alert]')?.textContent"))
                    return 1
                print("greeting started")
                words = None
                for turn in range(MAX_TURNS):
                    await page.until(f"{STATUS} === 'Listening'", 45, steady=0.7)
                    last = (await heard(page))[-1]
                    if EXPECT[name][-1] in last:
                        break
                    if "Could you say it again" not in last:  # otherwise repeat the same words
                        words = next((w for pattern, w in ASKED[name] if re.search(pattern, last)), None)
                    if words is None:
                        print("the caller does not know what to say to:", last)
                        break
                    if words == "CODE":
                        assert await page.until("document.querySelector('dialog[open]') !== null", 15), "no code box"
                        await page.shot(f"{name}_code.png")
                        body = await page.js("document.querySelector('aside').textContent")
                        code = re.search(r"demo code is (\d{6})", body)[1]
                        await page.js("document.querySelector('dialog input').focus()")
                        await page.cdp("Input.insertText", text=code)
                        await page.js("document.querySelector('dialog form').requestSubmit()")
                        print("caller types the code")
                    else:
                        print("caller:", words)
                        *early, rest = words.split(" | ")
                        clip = await speech(http, "en-IN", rest)
                        for part in early:
                            await page.js(f"window.__speak('{await speech(http, 'en-IN', part)}')")
                            await asyncio.sleep(PAUSE_S)
                        if turn == 1 and (cut := os.environ.get("CUT_STT_URL")):
                            await page.js(f"void window.__speak('{clip}')")
                            await asyncio.sleep(0.9)
                            async with http.get(cut) as r:
                                print("   speech connections cut mid-sentence:", await r.text())
                        else:
                            await page.js(f"window.__speak('{clip}')")
                    if not await page.until(f"{STATUS}.includes('speaking')", 15):
                        print("   no spoken reply within 15 s")
                    if name == "urgent":
                        clip = await speech(http, "hi-IN", RED_FLAG)
                        print("caller, interrupting:", RED_FLAG)
                        await page.js(f"window.__speak('{clip}')")
                        await page.until(f"{STATUS}.includes('speaking')", 15)
                        break
                await page.until(f"{STATUS} === 'Listening'", 45, steady=1)
                await page.shot(f"{name}.png")
                captions = await page.js(CAPTIONS)
                alert = await page.js("document.querySelector('[role=alert]')?.textContent ?? 'none'")
                print(f"\nCaptions on the page:\n{captions}\n\nAlert on the page: {alert}")
                said = " ".join(await heard(page))
                missing = [w for w in EXPECT[name] if w not in said]
                if name == "urgent" and "call 112" not in alert:
                    missing.append("the emergency alert on the page")
                if name == "urgent":
                    # The receptionist must not hang up on an emergency, so the caller does.
                    await page.js(f"window.__speak('{await speech(http, 'en-IN', LAST_WORDS)}')")
                    if await page.until(f"{STATUS} === 'Call ended'", 12):
                        missing.append("staying on the line during an emergency")
                    else:
                        await page.js("[...document.querySelectorAll('button')].find(b => b.textContent === 'End call').click()")
                else:
                    print("caller:", LAST_WORDS)
                    await page.js(f"window.__speak('{await speech(http, 'en-IN', LAST_WORDS)}')")
                    if not await page.until(f"{STATUS} === 'Call ended'", 25):
                        missing.append("hanging up after the goodbye")
                    elif "Goodbye." not in (await heard(page))[-1]:
                        missing.append("the whole goodbye")
                    await page.shot(f"{name}_ended.png")
                    print("status:", await page.js(STATUS), "| last words:", (await heard(page))[-1])
                await asyncio.sleep(1.5)
        print(f"\nFAIL {name}, missing: {missing}" if missing else f"\nPASS {name}")
        return 1 if missing else 0
    finally:
        subprocess.run(["taskkill", "/PID", str(chrome.pid), "/T", "/F"], capture_output=True)
        await asyncio.sleep(1)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(asyncio.run(run(sys.argv[1] if len(sys.argv) > 1 else "urgent")))
