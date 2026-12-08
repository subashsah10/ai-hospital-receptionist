from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.config import get_settings


def make_engine(url: str) -> AsyncEngine:
    s = get_settings()
    return create_async_engine(
        url,
        pool_size=10,
        pool_pre_ping=True,
        hide_parameters=True,  # keeps names and HMACs out of exception text
        connect_args={
            "timeout": 5,
            "command_timeout": 10,
            "server_settings": {"lock_timeout": str(s.db_lock_timeout_ms), "timezone": "UTC"},
        },
    )


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
