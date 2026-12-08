"""Backup model behaviour, without any network."""

import asyncio
import time

import pytest

from app.orchestrator.llm import Gemini, LLMUnavailable, RateLimiter, Reply, WithBackup


def model(monkeypatch, main, backup):
    g = Gemini([])
    g.cancelled = []

    async def ask(name, contents, config):
        delay, result = main if name == g._model else backup
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            g.cancelled.append(name)
            raise
        if isinstance(result, Exception):
            raise result
        return Reply(result)

    monkeypatch.setattr(g, "_ask", ask)
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "gemini_backup_after_s", 0.05)
    return g


async def test_fast_main_model_needs_no_backup(monkeypatch):
    g = model(monkeypatch, (0, "main"), (0, "backup"))
    assert (await g.generate("", [], [])).text == "main" and g.backups == 0


async def test_slow_main_model_is_overtaken_and_cancelled(monkeypatch):
    g = model(monkeypatch, (5, "main"), (0.01, "backup"))
    t = time.monotonic()
    assert (await g.generate("", [], [])).text == "backup" and time.monotonic() - t < 1
    assert g.cancelled == [g._model]


async def test_failing_backup_does_not_spoil_a_slow_main_answer(monkeypatch):
    g = model(monkeypatch, (0.2, "main"), (0, LLMUnavailable("HTTP_503")))
    assert (await g.generate("", [], [])).text == "main"


async def test_main_error_uses_backup_and_two_errors_are_reported(monkeypatch):
    assert (await model(monkeypatch, (0, LLMUnavailable("x")), (0, "backup")).generate("", [], [])).text == "backup"
    with pytest.raises(LLMUnavailable):
        await model(monkeypatch, (0, LLMUnavailable("x")), (0, LLMUnavailable("y"))).generate("", [], [])


async def test_rate_limiter_refuses_instead_of_making_a_caller_wait():
    limiter = RateLimiter(2, 0.1)
    await limiter.acquire()
    await limiter.acquire()
    with pytest.raises(LLMUnavailable, match="RATE_LIMITED"):
        await limiter.acquire()


async def test_backup_provider_takes_the_whole_turn():
    class Fake:
        requests, throttled_s = 0, 0.0

        def __init__(self, name, fail=False):
            self.name, self.fail = name, fail

        async def generate(self, system, history, steps):
            if self.fail and not steps:
                raise LLMUnavailable("HTTP_429")
            return Reply(self.name)

    both = WithBackup(Fake("main", fail=True), Fake("backup"))
    first = await both.generate("", [], [])
    assert first.text == "backup" and both.backups == 1
    assert (await both.generate("", [], [first, []])).text == "backup"
    ok = WithBackup(Fake("main"), Fake("backup"))
    first = await ok.generate("", [], [])
    assert first.text == "main" and (await ok.generate("", [], [first, []])).text == "main" and ok.backups == 0
