import asyncio

from alembic import context

from app.config import get_settings
from app.db.models import Base
from app.db.session import make_engine


def run(connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


async def main() -> None:
    # Tests pass their own URL with: -x url=...  or config.attributes["url"]
    url = context.config.attributes.get("url") or context.get_x_argument(as_dictionary=True).get("url")
    engine = make_engine(url or get_settings().database_url)
    async with engine.connect() as conn:
        await conn.run_sync(run)
    await engine.dispose()


asyncio.run(main())
