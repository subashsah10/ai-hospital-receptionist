"""Gemini behind a small interface, so tests can script the model."""

import asyncio
import json
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, Protocol

import httpx
from google import genai
from google.genai import errors, types

from app.config import get_settings

log = logging.getLogger(__name__)
TIMEOUT_S = 8.0


class LLMUnavailable(Exception):
    pass


@dataclass(frozen=True)
class Call:
    name: str
    args: dict[str, Any]


@dataclass
class Reply:
    text: str = ""
    calls: list[Call] = field(default_factory=list)
    by_backup: bool = False
    raw: Any = None  # provider content, passed back unchanged (it carries Gemini's thought signatures)


@dataclass
class ToolResult:
    call: Call
    result: dict[str, Any]


class LLM(Protocol):
    async def generate(self, system: str, history: list[tuple[str, str]], steps: list[Any]) -> Reply:
        """`steps` alternates this turn's Reply objects and their lists of ToolResult."""
        ...


class RateLimiter:
    """Sliding one-minute window, shared by every call in this process."""

    def __init__(self, per_minute: int, max_wait_s: float) -> None:
        self._limit, self._max_wait, self._sent = per_minute, max_wait_s, deque[float]()

    async def acquire(self) -> float:
        """Returns the seconds spent waiting for quota."""
        start = time.monotonic()
        deadline = start + self._max_wait
        while True:
            now = time.monotonic()
            while self._sent and now - self._sent[0] >= 60:
                self._sent.popleft()
            if len(self._sent) < self._limit:
                self._sent.append(now)
                return now - start
            wait = 60 - (now - self._sent[0])
            if now + wait > deadline:
                raise LLMUnavailable("RATE_LIMITED")
            await asyncio.sleep(wait + 0.01)


class Gemini:
    def __init__(self, tools: list[dict[str, Any]]) -> None:
        s = get_settings()
        self._model = s.gemini_model
        self._tools = [
            types.Tool(
                function_declarations=[
                    types.FunctionDeclaration(
                        name=t["name"], description=t["description"], parameters_json_schema=t["parameters"]
                    )
                    for t in tools
                ]
            )
        ]
        self._limiters = {
            m: RateLimiter(s.gemini_rpm, s.gemini_max_wait_s) for m in (s.gemini_model, s.gemini_backup_model) if m
        }
        self.requests = self.backups = 0
        self.throttled_s = 0.0  # wait for our own rate limit in the latest request

    @cached_property
    def _client(self) -> genai.Client:
        return genai.Client(
            api_key=get_settings().gemini_api_key.get_secret_value(),
            http_options=types.HttpOptions(
                timeout=int(TIMEOUT_S * 1000) + 2000, retry_options=types.HttpRetryOptions(attempts=1)
            ),
        )

    async def generate(self, system: str, history: list[tuple[str, str]], steps: list[Any]) -> Reply:
        contents: list[types.Content] = [
            types.Content(role="user" if role == "user" else "model", parts=[types.Part(text=text)])
            for role, text in history
        ]
        for step in steps:
            if isinstance(step, Reply):
                contents.append(step.raw)
            else:
                parts = [types.Part.from_function_response(name=r.call.name, response=r.result) for r in step]
                contents.append(types.Content(role="user", parts=parts))
        config = types.GenerateContentConfig(
            system_instruction=system,
            tools=self._tools,
            temperature=0.2,
            max_output_tokens=400,
            thinking_config=types.ThinkingConfig(thinking_level="MINIMAL"),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        return await self._first_answer(contents, config)

    async def _first_answer(self, contents: list[types.Content], config: types.GenerateContentConfig) -> Reply:
        """Ask the main model; if it is slow or fails, ask the backup too and take the first success."""
        s = get_settings()
        tasks = [asyncio.create_task(self._ask(self._model, contents, config))]
        try:
            done, _ = await asyncio.wait(tasks, timeout=s.gemini_backup_after_s if s.gemini_backup_model else None)
            if done and tasks[0].exception() is None:
                return tasks[0].result()
            if s.gemini_backup_model:
                self.backups += 1
                tasks.append(asyncio.create_task(self._ask(s.gemini_backup_model, contents, config)))
            error: BaseException | None = None
            for finished in asyncio.as_completed(tasks):
                try:
                    return await finished
                except LLMUnavailable as e:
                    error = e
            raise error or LLMUnavailable("NO_ANSWER")
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _ask(self, model: str, contents: list[types.Content], config: types.GenerateContentConfig) -> Reply:
        waited = await self._limiters[model].acquire()
        if model == self._model:
            self.throttled_s = waited
        self.requests += 1
        try:
            r = await asyncio.wait_for(
                self._client.aio.models.generate_content(model=model, contents=contents, config=config), TIMEOUT_S
            )
        except errors.APIError as e:
            log.warning("%s error %s", model, e.code)
            raise LLMUnavailable(f"HTTP_{e.code}") from None
        except Exception as e:  # network errors and timeouts; the message may hold caller words
            log.warning("%s failed: %s", model, type(e).__name__)
            raise LLMUnavailable(type(e).__name__) from None
        if not r.candidates or not r.candidates[0].content:
            raise LLMUnavailable("EMPTY")
        content = r.candidates[0].content
        parts = content.parts or []
        return Reply(
            text="".join(p.text for p in parts if p.text and not p.thought).strip(),
            calls=[Call(p.function_call.name, dict(p.function_call.args or {})) for p in parts if p.function_call],
            raw=content,
        )


class Sarvam:
    """Sarvam's chat model, through its OpenAI-style API."""

    def __init__(self, tools: list[dict[str, Any]]) -> None:
        s = get_settings()
        self._model = s.sarvam_llm_model
        self._tools = [{"type": "function", "function": t} for t in tools]
        self._limiter = RateLimiter(s.sarvam_llm_rpm, s.gemini_max_wait_s)
        self.requests = self.backups = 0
        self.throttled_s = 0.0  # wait for our own rate limit in the latest request

    @cached_property
    def _http(self) -> httpx.AsyncClient:
        key = get_settings().sarvam_api_key.get_secret_value()
        return httpx.AsyncClient(
            base_url="https://api.sarvam.ai/v2", headers={"Authorization": f"Bearer {key}"}, timeout=TIMEOUT_S
        )

    async def generate(self, system: str, history: list[tuple[str, str]], steps: list[Any]) -> Reply:
        first = next((i for i, (role, _) in enumerate(history) if role == "user"), 0)  # the greeting is not needed
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}]
        messages += [{"role": "user" if r == "user" else "assistant", "content": t} for r, t in history[first:]]
        ids: list[str] = []
        for step in steps:
            if isinstance(step, Reply):
                messages.append(step.raw)
                ids = [c["id"] for c in step.raw["tool_calls"]]
            else:
                messages += [
                    {"role": "tool", "tool_call_id": i, "content": json.dumps(r.result, ensure_ascii=False)}
                    for i, r in zip(ids, step, strict=True)
                ]
        self.throttled_s = await self._limiter.acquire()
        self.requests += 1
        try:
            r = await self._http.post(
                "/chat/completions",
                json={
                    "model": self._model, "messages": messages, "tools": self._tools, "temperature": 0.2,
                    "max_tokens": 400, "reasoning_effort": None,
                },
            )
            if r.status_code != 200:
                log.warning("%s error %s", self._model, r.status_code)
                raise LLMUnavailable(f"HTTP_{r.status_code}")
            m = r.json()["choices"][0]["message"]
            raw_calls = m.get("tool_calls") or []
            calls = [Call(c["function"]["name"], json.loads(c["function"]["arguments"] or "{}")) for c in raw_calls]
        except LLMUnavailable:
            raise
        except Exception as e:  # network errors and malformed output; the message may hold caller words
            log.warning("%s failed: %s", self._model, type(e).__name__)
            raise LLMUnavailable(type(e).__name__) from None
        raw = {"role": "assistant", "content": m.get("content") or "", "tool_calls": raw_calls}
        return Reply(text=(m.get("content") or "").strip(), calls=calls, raw=raw)


class WithBackup:
    """Uses the backup provider for a whole turn when the main one fails at its start."""

    def __init__(self, main: LLM, backup: LLM) -> None:
        self.main, self.backup, self.backups = main, backup, 0

    @property
    def requests(self) -> int:
        return self.main.requests + self.backup.requests

    @property
    def throttled_s(self) -> float:
        return self.main.throttled_s

    async def generate(self, system: str, history: list[tuple[str, str]], steps: list[Any]) -> Reply:
        if steps:
            # Tool results must go back to the provider that asked for them.
            return await (self.backup if steps[0].by_backup else self.main).generate(system, history, steps)
        try:
            return await self.main.generate(system, history, steps)
        except LLMUnavailable:
            self.backups += 1
            reply = await self.backup.generate(system, history, steps)
            reply.by_backup = True
            return reply


def make_llm(tools: list[dict[str, Any]]) -> LLM:
    s = get_settings()
    if s.llm_provider == "gemini":
        return Gemini(tools)
    main = Sarvam(tools)
    return WithBackup(main, Gemini(tools)) if s.gemini_api_key.get_secret_value() else main
