r"""Drives /dashboard in headless Chrome against the running stack. Calls are made as text through the API.

    .\.venv\Scripts\python scripts\check_dashboard.py

Takes over a minute, because it waits for a real unacknowledged timeout.
"""

import asyncio
import json
import shutil
import subprocess
import sys
import tempfile
import uuid

import aiohttp

from check_call import CHROME, PORT, ROOT, Page, get_settings

BACKEND = "http://127.0.0.1:8000"
TEXT = "document.body.innerText"
results: list[bool] = []


def check(name: str, ok: bool) -> None:
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name, flush=True)


class Caller:
    def __init__(self, http: aiohttp.ClientSession) -> None:
        self.http = http

    async def start(self) -> "Caller":
        async with self.http.post(f"{BACKEND}/api/calls", json={}) as r:
            body = await r.json()
        self.id, self.headers = body["call_id"], {"X-Call-Token": body["call_token"]}
        return self

    async def req(self, method: str, path: str, **kw):
        async with self.http.request(method, f"{BACKEND}/api/calls/{self.id}{path}", headers=self.headers, **kw) as r:
            return await r.json() if r.status != 204 else None

    async def say(self, text: str) -> str:
        reply = (await self.req("POST", "/turn", json={"text": text}))["reply"]
        print(f"    {self.id[:8]} {text} -> {reply[:110]}", flush=True)
        return reply

    async def book(self, name: str) -> str:
        await self.say("I want to see an orthopaedic doctor tomorrow")
        await self.say("The first one is fine.")
        await self.say("My mobile number is 12" + str(uuid.uuid4().int)[:8])
        await self.say(f"My name is {name} and I was born in 1990")
        await self.say("yes")
        await self.say("yes")
        return await self.say("yes")


async def click(page: Page, label: str, within: str = "document") -> None:
    await page.js(f"[...{within}.querySelectorAll('button')].find(b => b.textContent.trim() === {json.dumps(label)}).click()")


def row(call: Caller) -> str:
    return f"[...document.querySelectorAll('section[aria-labelledby=esc] li')].find(x => x.textContent.includes('{call.id[:8]}'))"


async def scenario(page: Page, http: aiohttp.ClientSession) -> None:
    token = get_settings().staff_token.get_secret_value()
    await page.cdp("Page.navigate", url="http://127.0.0.1:3000/dashboard")
    await page.until("document.querySelector('input[type=password]') !== null", 10)
    await asyncio.sleep(1)

    async def log_in(value: str) -> None:
        await page.js("document.querySelector('input[type=password]').select()")
        await page.cdp("Input.insertText", text=value)
        await click(page, "Open dashboard")

    await log_in("wrong-token")
    check("a wrong token is refused", await page.until(f"{TEXT}.includes('not accepted')", 5))
    await log_in(token)
    check("the right token opens live updates", await page.until(f"{TEXT}.includes('Live updates on')", 5))

    late, quick, visit = [await Caller(http).start() for _ in range(3)]
    check("a new call appears without reloading", await page.until(f"{TEXT}.includes('{late.id[:8]}')", 3))
    await late.say("my father is unconscious")
    await quick.say("I have chest pain")
    check("both escalations appear live", await page.until(f"!!({row(late)}) && !!({row(quick)})", 3))
    check("a countdown is shown", await page.until(f"/\\d+ s to acknowledge/.test(({row(late)}).textContent)", 3))
    await click(page, "Acknowledge", f"({row(quick)})")
    check("acknowledging works", await page.until(f"({row(quick)}).textContent.includes('Acknowledged')", 3))
    check("the caller is told, without being 'connected'", "cannot connect" in str(await quick.req("GET", "/speech")))

    reply = await visit.book("Demo Zubeida")
    check("the visit call booked", "is booked for" in reply)
    await page.until(f"{TEXT}.includes('D*** Z***')", 3)
    await page.js(f"[...document.querySelectorAll('section[aria-labelledby=calls] button')].find(b => b.textContent.includes('{visit.id[:8]}')).click()")
    stage = "document.querySelector('[aria-current=step]')?.textContent"
    check("the stepper shows Confirmed", await page.until(f"{stage} === 'Confirmed'", 3))
    await visit.say("no")
    await visit.say("how do I prepare for an ECG")
    check("the cited source is shown", await page.until(f"{TEXT}.includes('PREP-ECG')", 3))
    await page.shot("dashboard.png")
    await click(page, "Simulate check-in")
    check("check-in moves the stepper", await page.until(f"{stage} === 'In hospital' && {TEXT}.includes('token')", 3))
    await click(page, "Simulate visit complete")
    check("completion moves the stepper", await page.until(f"{stage} === 'Follow-up'", 3))

    await click(page, "Fail the next attempt")
    await page.until(f"{TEXT}.includes('Fail the next attempt: done')", 3)
    down = await visit.say("find me a cardiology appointment tomorrow")
    up = await visit.say("please try again, cardiology tomorrow")
    check("the injected fault is heard, then recovery works", "do not treat it as done" in down and "Dr. Demo Kavita" in up)

    check("no patient name or phone on the page", "Zubeida" not in await page.js(TEXT))
    print("waiting for the acknowledgment timeout ...", flush=True)
    check("an ignored escalation becomes UNACKNOWLEDGED", await page.until(f"({row(late)}).textContent.includes('UNACKNOWLEDGED')", 70))
    check("that caller is told nobody answered", "112" in str(await late.req("GET", "/speech")))
    await page.js("window.scrollTo(0, 0)")
    await page.shot("dashboard_timeout.png")
    for c in (late, quick):
        await click(page, "Close", f"({row(c)})")
        await page.until(f"!({row(c)})", 3)
    check("closing clears the queue entries", not await page.js(f"!!({row(late)}) || !!({row(quick)})"))
    for c in (late, quick, visit):
        await c.req("POST", "/end")
    check("ended calls leave the list", await page.until(f"!document.querySelector('section[aria-labelledby=calls]').textContent.includes('{visit.id[:8]}')", 4))


async def main() -> int:
    tmp = tempfile.mkdtemp(dir=ROOT / ".cache" / "tmp")
    chrome = subprocess.Popen(
        [str(CHROME), "--headless=new", f"--user-data-dir={tmp}", "--no-first-run", "--window-size=1400,1000",
         f"--remote-debugging-port={PORT}", "about:blank"],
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
                await scenario(page, http)
    finally:
        subprocess.run(["taskkill", "/PID", str(chrome.pid), "/T", "/F"], capture_output=True)
        await asyncio.sleep(1)
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
