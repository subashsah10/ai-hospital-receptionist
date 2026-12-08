"""Integration fixtures. They use real PostgreSQL, because the tests check locking.

The test database is dropped and recreated on every run; its name must end in _test.
"""

import asyncio
import logging
import os
import uuid

os.environ["APP_ENV"] = "test"

import asyncpg
import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url

from app.config import ROOT, get_settings
from app.db.seed import seed
from app.db.session import make_engine, make_sessionmaker
from app.main import create_app
from app.mock_his import faults

HIS = "/api/his/v1"


@pytest.fixture(scope="session")
def db_url():
    url = get_settings().test_database_url
    parsed = make_url(url)
    assert parsed.database.endswith("_test"), "refusing to reset a database not named *_test"

    async def recreate():
        conn = await asyncpg.connect(
            host=parsed.host, port=parsed.port, user=parsed.username, password=parsed.password, database="postgres"
        )
        await conn.execute(f'DROP DATABASE IF EXISTS "{parsed.database}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{parsed.database}"')
        await conn.close()

    asyncio.run(recreate())
    cfg = Config(str(ROOT / "backend" / "alembic.ini"))
    cfg.attributes["url"] = url
    command.upgrade(cfg, "head")

    async def fill():
        engine = make_engine(url)
        async with make_sessionmaker(engine)() as db:
            await seed(db, days=10)
        await engine.dispose()

    asyncio.run(fill())
    return url


class Api:
    """Thin client for the HIS API, plus shortcuts for common setup."""

    def __init__(self, http: httpx.AsyncClient, sessionmaker):
        self.http, self.sessionmaker = http, sessionmaker
        s = get_settings()
        self.service = {"X-Service-Token": s.service_token.get_secret_value()}
        self.staff = {"X-Staff-Token": s.staff_token.get_secret_value()}

    async def call(self, method, path, status=None, staff=False, key=None, **kw):
        headers = dict(self.staff if staff else self.service)
        if key:
            headers["Idempotency-Key"] = key
        r = await self.http.request(method, HIS + path, headers=headers, **kw)
        if status is not None:
            assert r.status_code == status, f"{method} {path}: {r.status_code} {r.text}"
        return r

    async def sql(self, query, **params):
        async with self.sessionmaker() as db:
            return (await db.execute(text(query), params)).all()

    async def journey(self):
        return (await self.call("POST", "/journeys", 201)).json()["journey_id"]

    async def registered(self, name="Demo Test Person", phone="0000099999"):
        j = await self.journey()
        await self.call(
            "POST", "/patients/register", 201,
            json=dict(journey_id=j, full_name=name, phone=phone, year_of_birth=1990, consent_granted=True,
                      consent_version="v1", read_back_confirmed=True),
        )
        return j

    async def slots(self, n=1):
        """Distinct free slots, taken from the far end so tests do not collide."""
        rows = await self.sql(
            "SELECT id FROM slots WHERE status = 'AVAILABLE' ORDER BY random() LIMIT :n", n=n
        )
        assert len(rows) == n
        return [r[0] for r in rows]

    async def confirmed(self, j, slot, appointment_id=None):
        r = await self.call(
            "POST", "/pending-actions", 201, json=dict(journey_id=j, slot_id=slot, appointment_id=appointment_id)
        )
        a = r.json()["pending_action_id"]
        await self.call("POST", f"/pending-actions/{a}/confirm", 200, json=dict(journey_id=j, utterance="haan ji"))
        return a

    async def book(self, j, action, key=None, utterance="haan ji", status=None):
        return await self.call(
            "POST", "/appointments/book", status, key=key or uuid.uuid4().hex,
            json=dict(journey_id=j, pending_action_id=action, latest_utterance=utterance),
        )

    async def reschedule(self, j, appt, action, key=None, status=None):
        return await self.call(
            "PATCH", f"/appointments/{appt}/reschedule", status, key=key or uuid.uuid4().hex,
            json=dict(journey_id=j, pending_action_id=action, latest_utterance="yes"),
        )

    async def booked(self):
        j = await self.registered()
        slot = (await self.slots())[0]
        r = await self.book(j, await self.confirmed(j, slot), status=200)
        return j, slot, r.json()["appointment_id"]

    async def say(self, j, text_, partial=False):
        return (
            await self.call("POST", "/safety/utterance", 200, json=dict(journey_id=j, text=text_, is_partial=partial))
        ).json()

    async def slot_status(self, *ids):
        return [(await self.sql("SELECT status FROM slots WHERE id = :i", i=i))[0][0] for i in ids]


async def _api(db_url, redis_url=None):
    faults.clear()
    app = create_app(db_url, redis_url, sweep=False)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            yield Api(http, app.state.sessionmaker)
    faults.clear()


@pytest.fixture
async def api(db_url):
    async for a in _api(db_url):
        yield a


@pytest.fixture
async def api_redis_down(db_url):
    async for a in _api(db_url, "redis://127.0.0.1:1/0"):  # nothing listens on port 1
        yield a


@pytest.fixture
def raw_logs():
    """Every log record from app code, before masking."""
    lines: list[str] = []

    class Grab(logging.Handler):
        def emit(self, record):
            lines.append(self.format(record))

    h = Grab()
    logging.getLogger().addHandler(h)
    yield lines
    logging.getLogger().removeHandler(h)
