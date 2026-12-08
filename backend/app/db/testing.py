"""Drops and rebuilds a throwaway database for tests and evals. Never the demo database."""

import asyncio

import asyncpg
import redis
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url

from app.config import ROOT, get_settings
from app.db.seed import seed
from app.db.session import make_engine, make_sessionmaker


def clean_redis(number: int) -> str:
    """Empty a Redis database kept for tests (15) or evals (14), and return its URL.

    Rebuilt databases reuse slot ids, so holds left by one run would hide slots in the next,
    or in the demo if they shared a Redis database.
    """
    if number not in (14, 15):
        raise RuntimeError("refusing to clear a Redis database not kept for tests")
    url = f"{get_settings().redis_url.rsplit('/', 1)[0]}/{number}"
    with redis.Redis.from_url(url) as r:
        r.flushdb()
    return url


def rebuild(url: str, days: int = 10) -> None:
    """Call from a thread or outside an event loop; Alembic starts its own."""
    u = make_url(url)
    if not u.database.endswith(("_test", "_eval")):
        raise RuntimeError("refusing to drop a database not named *_test or *_eval")

    async def recreate() -> None:
        conn = await asyncpg.connect(
            host=u.host, port=u.port, user=u.username, password=u.password, database="postgres"
        )
        await conn.execute(f'DROP DATABASE IF EXISTS "{u.database}" WITH (FORCE)')
        await conn.execute(f'CREATE DATABASE "{u.database}"')
        await conn.close()

    async def fill() -> None:
        engine = make_engine(url)
        async with make_sessionmaker(engine)() as db:
            await seed(db, days=days)
        await engine.dispose()

    asyncio.run(recreate())
    cfg = Config(str(ROOT / "backend" / "alembic.ini"))
    cfg.attributes["url"] = url
    command.upgrade(cfg, "head")
    asyncio.run(fill())
