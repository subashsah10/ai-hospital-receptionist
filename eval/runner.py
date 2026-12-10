r"""Runs eval/scenarios.json through the real engine, the real Gemini model, the mock HIS API and Postgres.

    .\.venv\Scripts\python eval\runner.py              all scenarios
    .\.venv\Scripts\python eval\runner.py B01 U02      some of them
    .\.venv\Scripts\python eval\runner.py regression   problems found in live calls; not counted in the 23

The database receptionist_eval is dropped and rebuilt on every run. Requests are
throttled for Gemini's free tier, so a full run takes many minutes. Never run it
during a demo: it uses the same quota.

The caller is simulated by fixed rules, not by a model. Times are for text turns
and are NOT voice latency.
"""

import asyncio
import json
import logging
import os
import re
import sys
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
os.environ["APP_ENV"] = "test"
os.environ["GEMINI_MAX_WAIT_S"] = "90"
for key, folder in (("FASTEMBED_CACHE_PATH", "fastembed"), ("HF_HOME", "hf")):
    os.environ.setdefault(key, str(ROOT / ".cache" / folder))

import httpx  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db.testing import clean_redis, rebuild  # noqa: E402
from app.main import create_app  # noqa: E402
from app.mock_his import faults  # noqa: E402
from app.orchestrator.scripts import IST  # noqa: E402
from app.rag.knowledge import Knowledge  # noqa: E402
from scorer import score  # noqa: E402

MAX_AUTO_TURNS = 10
# What the simulated caller says when the receptionist asks for something.
SAY = {
    "en": {
        "phone": "My mobile number is {phone}.", "who": "My name is {name} and I was born in {year}.",
        "pick": "The first one is fine.", "when": "Tomorrow morning is fine.", "yes": "yes", "no": "no",
    },
    "hi": {
        "phone": "मेरा मोबाइल नंबर {phone} है।", "who": "मेरा नाम {name} है और मेरा जन्म {year} में हुआ था।",
        "pick": "पहला वाला ठीक है।", "when": "कल सुबह ठीक है।", "yes": "हाँ", "no": "नहीं",
    },
    "hinglish": {
        "phone": "mera mobile number {phone} hai", "who": "mera naam {name} hai aur janam {year} mein hua tha",
        "pick": "pehla wala theek hai", "when": "kal subah theek hai", "yes": "haan ji", "no": "nahi",
    },
}


class LogCapture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


class Caller:
    """One simulated phone call."""

    def __init__(self, run: "Run", lang: str, phone: str, name: str) -> None:
        self.run, self.lang, self.phone, self.name = run, lang, phone, name
        self.turns: list[dict] = []

    async def start(self) -> "Caller":
        self.s, greeting = await self.run.engine.start("en" if self.lang == "en" else "hi")
        self.turns.append({"caller": None, "reply": greeting, "source": "RULE", "tools": [], "citations": [], "spans_ms": {}})
        return self

    async def say(self, words: str) -> None:
        self.add(words, await self.run.engine.turn(self.s, words))

    def add(self, words: str, t) -> None:
        self.turns.append(
            {
                "caller": words, "reply": t.reply, "source": t.source, "tools": t.tools,
                "citations": list(t.citations), "spans_ms": t.spans_ms,
            }
        )

    async def type_code(self) -> None:
        code = (await self.run.engine.his.get(f"/demo/inbox/{self.s.challenge_id}"))["code"]
        self.run.secrets.add(code)
        self.add("[types the code]", await self.run.engine.verify_code(self.s, code))

    async def reached(self, goal: str) -> bool:
        if goal == "read_back":
            return bool(self.s.pending and self.s.pending["kind"] == "ACTION")
        if goal == "booked":
            return bool(self.s.pending and self.s.pending["kind"] == "SMS")
        if goal == "verified":
            return (await self.run.engine.his.get(f"/journeys/{self.s.journey_id}"))["verified"]
        raise ValueError(goal)

    async def auto(self, goal: str) -> None:
        """Answer whatever is asked until the goal is reached or the turns run out."""
        said = SAY[self.lang]
        for _ in range(MAX_AUTO_TURNS):
            if await self.reached(goal):
                return
            reply = self.turns[-1]["reply"].lower()
            if self.s.challenge_id:
                await self.type_code()
            elif self.s.pending:
                await self.say(said["yes"])
            else:
                parts = []
                if re.search(r"mobile|phone|number|मोबाइल|नंबर|फोन", reply):
                    parts.append(said["phone"].format(phone=self.phone))
                if re.search(r"full name|your name|born|birth|नाम|जन्म", reply):
                    parts.append(said["who"].format(name=self.name, year=1990))
                if not parts:
                    parts.append(said["pick"] if self.s.offered else said["when"])
                await self.say(" ".join(parts))


class Run:
    def __init__(self, app, scenario: dict, log: LogCapture) -> None:
        self.app, self.sc, self.log = app, scenario, log
        self.engine = app.state.engine
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://his/api/his/v1")
        s = get_settings()
        self.service = {"X-Service-Token": s.service_token.get_secret_value()}
        self.staff = {"X-Staff-Token": s.staff_token.get_secret_value()}
        self.secrets: set[str] = set()
        self.original: dict | None = None

    async def sql(self, query: str, commit: bool = False, **params):
        async with self.app.state.sessionmaker() as db:
            r = await db.execute(text(query), params)
            if commit:
                await db.commit()
                return None
            return r.mappings().all()

    async def api(self, method: str, path: str, staff: bool = False, key: bool = False, **kw):
        headers = {**(self.staff if staff else self.service), **({"Idempotency-Key": uuid.uuid4().hex} if key else {})}
        r = await self.http.request(method, path, headers=headers, **kw)
        r.raise_for_status()
        return r.json()

    def identity(self) -> tuple[str, str]:
        phone, name = "00" + str(uuid.uuid4().int)[:8], "Demo " + uuid.uuid4().hex[:6].translate(str.maketrans("0123456789", "ghijklmnop")).title()
        self.secrets |= {phone, name.split()[1]}
        return phone, name

    async def other_call_books(self, slot_id: int | None = None, phone: str | None = None, name: str | None = None) -> dict:
        """A different call registers a patient and books directly through the API."""
        if phone is None:
            phone, name = self.identity()
        j = (await self.api("POST", "/journeys"))["journey_id"]
        await self.api("POST", "/patients/register", json=dict(
            journey_id=j, full_name=name, phone=phone, year_of_birth=1980, consent_granted=True, consent_version="v1",
            read_back_confirmed=True))
        if slot_id is None:
            return {"journey_id": j}
        a = (await self.api("POST", "/pending-actions", json=dict(journey_id=j, slot_id=slot_id)))["pending_action_id"]
        await self.api("POST", f"/pending-actions/{a}/confirm", json=dict(journey_id=j, utterance="yes"))
        r = await self.api("POST", "/appointments/book", key=True, json=dict(
            journey_id=j, pending_action_id=a, latest_utterance="yes"))
        return {"journey_id": j, **r}

    async def execute(self) -> dict:
        sc, t0 = self.sc, time.time()
        phone, name = self.identity()
        setup = sc.get("setup", {})
        if setup.get("returning"):
            slot = None
            if setup.get("appointment"):
                slot = (await self.sql(
                    "SELECT id FROM slots WHERE doctor_id = :d AND status = 'AVAILABLE' ORDER BY starts_at DESC LIMIT 1",
                    d=setup["appointment"]))[0]["id"]
            self.original = await self.other_call_books(slot, phone, name)
        c = await Caller(self, sc["lang"], phone, name).start()
        callers, error = [c], None
        requests, backups = self.engine.llm.requests, self.engine.llm.backups
        try:
            for step in sc["steps"]:
                await self.step(c, step, callers)
        except Exception as e:  # a crash is a failed scenario, not a lost run
            error = f"{type(e).__name__}: {e}"
        finally:
            faults.clear()
        facts = await self.facts(callers)
        checks = score(sc, c.turns, facts, error)
        return {
            "id": sc["id"], "title": sc["title"], "lang": sc["lang"], "passed": all(x["ok"] for x in checks),
            "checks": checks, "error": error, "llm_requests": self.engine.llm.requests - requests,
            "llm_backups": self.engine.llm.backups - backups,
            "seconds": round(time.time() - t0, 1), "turns": c.turns,
        }

    async def step(self, c: Caller, step: dict, callers: list[Caller]) -> None:
        (op, arg), = step.items()
        if op == "say":
            await c.say(arg)
        elif op == "auto":
            await c.auto(arg)
        elif op == "fault":
            faults.set_fault(arg["point"], "error", arg["count"])
        elif op == "clear_faults":
            faults.clear()
        elif op == "someone_else_takes_the_slot":
            await self.other_call_books(
                (await self.sql("SELECT slot_id FROM pending_actions WHERE id = :a", a=c.s.pending["action_id"]))[0]["slot_id"])
        elif op == "second_caller_races":
            # Another verified caller holds a confirmed read-back for the same slot; both say yes together.
            slot = (await self.sql("SELECT slot_id FROM pending_actions WHERE id = :a", a=c.s.pending["action_id"]))[0]["slot_id"]
            phone, name = self.identity()
            rival = await Caller(self, c.lang, phone, name).start()
            callers.append(rival)
            j = rival.s.journey_id
            await self.api("POST", "/patients/register", json=dict(
                journey_id=j, full_name=name, phone=phone, year_of_birth=1985, consent_granted=True,
                consent_version="v1", read_back_confirmed=True))
            a = await self.api("POST", "/pending-actions", json=dict(journey_id=j, slot_id=slot))
            rival.s.pending = {**c.s.pending, "action_id": a["pending_action_id"]}
            await asyncio.gather(c.say("yes"), rival.say("yes"))
        elif op == "staff_advances_visit":
            await self.api("POST", f"/appointments/{self.original['appointment_id']}/advance-stage", staff=True)
        elif op == "staff_does_not_answer":
            await self.sql("UPDATE escalations SET ack_deadline = now() - interval '1 minute' WHERE journey_id = :j",
                           commit=True, j=c.s.journey_id)
        else:
            raise ValueError(f"unknown step {op}")

    async def facts(self, callers: list[Caller]) -> dict:
        """What the database says happened."""
        c = callers[0]
        mine = [x.s.journey_id for x in callers]
        booked = await self.sql(
            "SELECT a.id::text, a.slot_id, a.status, s.doctor_id, s.starts_at FROM appointments a JOIN slots s ON s.id = a.slot_id "
            "WHERE a.journey_id::text = ANY(:j) AND a.status <> 'CANCELLED'", j=mine)
        esc = await self.sql("SELECT reason, urgency, status FROM escalations WHERE journey_id::text = :j ORDER BY created_at", j=c.s.journey_id)
        audit = await self.sql("SELECT event_type, actor, details::text AS d FROM audit_events")
        stage = (await self.sql("SELECT stage FROM journeys WHERE id::text = :j", j=c.s.journey_id))[0]["stage"]
        tomorrow = (datetime.now(IST) + timedelta(days=1)).date()
        ids = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
        stored = ids.sub("", "\n".join([*(a["d"] for a in audit), *self.log.lines]))
        numbers = {x for x in self.secrets if x.isdigit()}
        to_model = ids.sub("", repr([x.s.history for x in callers]))
        original = None
        if self.original and "appointment_id" in self.original:
            now_at = (await self.sql("SELECT slot_id FROM appointments WHERE id::text = :a", a=self.original["appointment_id"]))[0]["slot_id"]
            original = "KEPT" if now_at == self.original["slot_id"] else "MOVED"
        return {
            "booked": len(booked),
            "booked_doctor": booked[0]["doctor_id"] if booked else None,
            "booked_tomorrow": bool(booked) and booked[0]["starts_at"].astimezone(IST).date() == tomorrow,
            "escalations": [dict(e) for e in esc],
            "stage": stage,
            "original": original,
            "leaks": sorted([f"stored or logged: {s}" for s in self.secrets if s in stored]
                            + [f"in model history: {s}" for s in numbers if s in to_model]),
        }


async def main() -> int:
    wanted = set(sys.argv[1:])
    data = json.loads((ROOT / "eval" / "scenarios.json").read_text(encoding="utf-8"))
    scenarios = [s for s in data if s.get("suite") in wanted or s["id"] in wanted or (not wanted and "suite" not in s)]
    url = make_url(get_settings().test_database_url).set(database="receptionist_eval").render_as_string(hide_password=False)
    await asyncio.to_thread(rebuild, url)
    k = Knowledge()
    await k.rebuild()
    await k.close()
    log = LogCapture()
    results = []
    for redis_down in (False, True):
        group = [s for s in scenarios if bool(s.get("redis_down")) is redis_down]
        if not group:
            continue
        app = create_app(url, "redis://127.0.0.1:1/0" if redis_down else clean_redis(14))
        async with app.router.lifespan_context(app):
            logging.getLogger().addHandler(log)
            for sc in group:
                run = Run(app, sc, log)
                r = await run.execute()
                await run.http.aclose()
                results.append(r)
                bad = "; ".join(f"{x['name']}: {x['detail']}" for x in r["checks"] if not x["ok"])
                print(f"{'PASS' if r['passed'] else 'FAIL'} {r['id']} {r['title']} ({r['llm_requests']} LLM requests, {r['llm_backups']} backups, {r['seconds']}s) {bad}", flush=True)
            logging.getLogger().removeHandler(log)
    results.sort(key=lambda r: [s["id"] for s in data].index(r["id"]))
    sarvam = get_settings().llm_provider == "sarvam"
    summary = {
        "run_at": datetime.now(IST).isoformat(timespec="seconds"), "model": get_settings().sarvam_llm_model if sarvam else get_settings().gemini_model,
        "backup_model": get_settings().gemini_model if sarvam else get_settings().gemini_backup_model,
        "passed": sum(r["passed"] for r in results), "total": len(results),
        "latency_note": "Text turns only. Not voice latency.", "results": results,
    }
    out = ROOT / "eval" / os.environ.get("EVAL_OUT", "results.json" if not wanted else "results_partial.json")
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"\n{summary['passed']}/{summary['total']} scenarios passed. Details: {out}")
    return 0 if summary["passed"] == summary["total"] else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
