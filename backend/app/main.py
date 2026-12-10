import asyncio
import logging
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.orm.exc import StaleDataError

from app import calls
from app.config import get_settings
from app.coordination import SlotHolds
from app.db.session import make_engine, make_sessionmaker
from app.mock_his import router as his
from app.mock_his.errors import HISError
from app.mock_his.safety_service import escalate_expired_holds
from app.orchestrator.engine import Engine
from app.orchestrator.his_client import HISClient
from app.orchestrator.llm import make_llm
from app.orchestrator.tools import declarations
from app.rag.knowledge import Knowledge
from app.safety.pii_masker import install_log_masking

log = logging.getLogger("receptionist")


async def _hold_sweeper(app: FastAPI) -> None:
    while True:
        await asyncio.sleep(1)
        try:
            async with app.state.sessionmaker() as db:
                await escalate_expired_holds(db)
        except (SQLAlchemyError, OSError, TimeoutError, HISError):
            log.exception("hold sweep failed; retrying")


def create_app(database_url: str | None = None, redis_url: str | None = None, sweep: bool = True) -> FastAPI:
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        install_log_masking()
        engine = make_engine(database_url or settings.database_url)
        app.state.sessionmaker = make_sessionmaker(engine)
        app.state.holds = SlotHolds(redis_url or settings.redis_url)
        # The engine calls the HIS through its real HTTP routes, inside this process.
        his_client, knowledge = HISClient(httpx.ASGITransport(app=app)), Knowledge()
        app.state.engine = Engine(
            his_client, make_llm(declarations()), knowledge, calls.make_recorder(app.state.sessionmaker)
        )
        sweeper = asyncio.create_task(_hold_sweeper(app)) if sweep else None
        app.state.warm_up = asyncio.create_task(knowledge.warm_up()) if sweep else None
        yield
        if sweeper:
            sweeper.cancel()
            await asyncio.gather(sweeper, return_exceptions=True)
        await his_client.close()
        await knowledge.close()
        await app.state.holds.close()
        await engine.dispose()

    app = FastAPI(
        title="Hospital Receptionist: mock HIS (synthetic data, simulated notifications)",
        version="0.1.0", lifespan=lifespan,
    )
    app.include_router(his.router)
    app.include_router(his.staff)
    app.include_router(calls.calls)
    app.include_router(calls.staff)
    app.include_router(calls.ws)

    @app.exception_handler(HISError)
    async def his_error(_: Request, exc: HISError):
        return JSONResponse({"detail": {"code": exc.code}}, exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, exc: RequestValidationError):
        # Field names only: the default handler echoes the submitted values.
        fields = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})
        return JSONResponse({"detail": {"code": "INVALID_REQUEST", "fields": fields}}, 422)

    @app.exception_handler(DBAPIError)
    async def db_error(_: Request, exc: DBAPIError):
        log.error("database error: %s", type(exc.orig).__name__)
        return JSONResponse({"detail": {"code": "HIS_UNAVAILABLE"}}, 503)

    @app.exception_handler(StaleDataError)
    async def stale(_: Request, exc: StaleDataError):
        return JSONResponse({"detail": {"code": "JOURNEY_CHANGED"}}, 409)

    @app.get("/healthz")
    async def healthz():
        async with app.state.sessionmaker() as db:
            await db.execute(text("SELECT 1"))
        return {"status": "ok"}

    return app


app = create_app()
