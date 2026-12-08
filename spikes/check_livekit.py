r"""Day 0: does audio pass through the local LiveKit server from the Windows host? No API keys needed.

    .\.venv\Scripts\python spikes\check_livekit.py
"""

import asyncio
import math
import os
import struct
import sys
import uuid
from pathlib import Path

from dotenv import load_dotenv
from livekit import api, rtc

load_dotenv(Path(__file__).resolve().parents[1] / ".env")
RATE = 48000


def token(room: str, who: str) -> str:
    return (
        api.AccessToken(os.environ["LIVEKIT_API_KEY"], os.environ["LIVEKIT_API_SECRET"])
        .with_identity(who).with_grants(api.VideoGrants(room_join=True, room=room)).to_jwt()
    )


async def main() -> int:
    name, url = f"check-{uuid.uuid4().hex[:8]}", os.environ["LIVEKIT_URL"]
    speaker, listener = rtc.Room(), rtc.Room()
    heard: asyncio.Future[int] = asyncio.get_running_loop().create_future()
    tasks = []

    @listener.on("track_subscribed")
    def _(track, *_args):
        async def read():
            async for ev in rtc.AudioStream(track, sample_rate=RATE, num_channels=1):
                peak = max(abs(s) for s in ev.frame.data)
                if peak > 3000 and not heard.done():
                    heard.set_result(peak)

        tasks.append(asyncio.create_task(read()))

    await listener.connect(url, token(name, "listener"))
    await speaker.connect(url, token(name, "speaker"))
    source = rtc.AudioSource(RATE, 1)
    await speaker.local_participant.publish_track(rtc.LocalAudioTrack.create_audio_track("tone", source))

    async def tone():
        n = 0
        while True:
            pcm = struct.pack("<480h", *(int(12000 * math.sin(2 * math.pi * 440 * (n + i) / RATE)) for i in range(480)))
            n += 480
            await source.capture_frame(rtc.AudioFrame(pcm, RATE, 1, 480))

    tasks.append(asyncio.create_task(tone()))
    try:
        print(f"PASS: tone received through {url}, peak {await asyncio.wait_for(heard, 15)}")
        return 0
    except TimeoutError:
        print("FAIL: connected, but no audio arrived within 15 s")
        return 1
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await speaker.disconnect()
        await listener.disconnect()


sys.exit(asyncio.run(main()))
