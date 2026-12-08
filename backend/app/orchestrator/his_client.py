"""HTTP client for the mock HIS: bounded timeout and at most one retry, only when a repeat is safe."""

import uuid
from typing import Any

import httpx

from app.config import get_settings

TIMEOUT_S = 3.0


class HISFailure(Exception):
    """Timeout, network error or 5xx, after any retry. The outcome of a write is not known to be a success."""


class HISRefused(Exception):
    """A deliberate 4xx with a stable code, such as SLOT_UNAVAILABLE."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class HISClient:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, base_url: str = "http://his") -> None:
        self._http = httpx.AsyncClient(
            transport=transport, base_url=f"{base_url}/api/his/v1", timeout=TIMEOUT_S,
            headers={"X-Service-Token": get_settings().service_token.get_secret_value()},
        )

    async def _send(self, method: str, path: str, retry: bool, **kw: Any) -> Any:
        import asyncio

        for attempt in range(2 if retry else 1):
            try:
                # wait_for also bounds in-process transports, which ignore httpx timeouts.
                r = await asyncio.wait_for(self._http.request(method, path, **kw), TIMEOUT_S)
            except (TimeoutError, httpx.HTTPError):
                continue
            if r.status_code < 400:
                return r.json() if r.content else None
            if r.status_code < 500:
                raise HISRefused(r.json()["detail"]["code"])
        raise HISFailure(path.split("/")[1])

    async def get(self, path: str, **params: Any) -> Any:
        return await self._send("GET", path, True, params={k: v for k, v in params.items() if v is not None})

    async def post(self, path: str, **body: Any) -> Any:
        return await self._send("POST", path, False, json=body)

    async def commit(self, method: str, path: str, **body: Any) -> Any:
        """A write with an idempotency key, so one retry cannot duplicate it."""
        return await self._send(method, path, True, json=body, headers={"Idempotency-Key": uuid.uuid4().hex})

    async def close(self) -> None:
        await self._http.aclose()
