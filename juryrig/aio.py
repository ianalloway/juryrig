"""Async judges: audit a judge written with `async def`.

Production judge code is often async — it already uses an async HTTP
client, and its calls are I/O-bound waits on a remote model. juryrig's
audits are synchronous. Rather than keep a second, async copy of every
audit in step with the first, this module adapts the judge instead:

    from juryrig import audit_suite
    from juryrig.aio import from_async

    with from_async(MyAsyncJudge(), concurrency=16) as judge:
        report = audit_suite(judge, cases, rubric, max_workers=16)

`from_async()` runs the judge's coroutines on a private event loop in a
background thread. Each audit worker submits a call to that loop and waits
for it, so with `max_workers=16` sixteen requests are in flight on a single
loop: the concurrency an async client exists for, behind the same audits,
thresholds and report as every other judge. `concurrency` caps in-flight
calls separately, so a rate-limited API can be protected however many
workers the audit uses.

From inside async code, use `run_in_thread()` so the audit does not block
your event loop:

    report = await run_in_thread(audit_suite, judge, cases, rubric)

Two things to know:

- The judge runs on *this module's* loop, not yours. An async client bound
  to your loop when it was created (some are) will fail when awaited here.
  Create clients lazily inside the judge's first call, or per loop.
- As everywhere in juryrig, the adapter only has `compare()` when the
  judge has `acompare()`: `audit_suite()` decides whether to run the
  position audit by looking for `compare()`.
"""
from __future__ import annotations

import asyncio
import threading
from typing import Any, Awaitable, Callable, Protocol, TypeVar, runtime_checkable

from .judge import Judgment, Verdict

_T = TypeVar("_T")


@runtime_checkable
class AsyncJudge(Protocol):
    """Anything that can score a response against a rubric, asynchronously."""

    name: str

    async def ajudge(self, *, prompt: str, response: str, rubric: str) -> Judgment:
        ...


@runtime_checkable
class AsyncPairwiseJudge(Protocol):
    """Anything that can pick a winner between two responses, asynchronously."""

    name: str

    async def acompare(self, *, prompt: str, a: str, b: str, rubric: str) -> Verdict:
        ...


class _LoopThread:
    """A private event loop running forever in a daemon thread."""

    def __init__(self, concurrency: int) -> None:
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run, name="juryrig-aio", daemon=True
        )
        self._ready = threading.Event()
        self._thread.start()
        self._ready.wait()
        # Created on the loop it guards: a Semaphore made on one loop and
        # awaited on another fails on older Pythons.
        self.semaphore = self.call(lambda: self._make_semaphore(concurrency))

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self.loop.call_soon(self._ready.set)
        self.loop.run_forever()

    @staticmethod
    async def _make_semaphore(concurrency: int) -> asyncio.Semaphore:
        return asyncio.Semaphore(concurrency)

    def call(self, make: Callable[[], Awaitable[_T]]) -> _T:
        """Run the coroutine `make()` builds on the loop and wait for it.

        Takes a factory rather than a coroutine so the thread check happens
        before anything is built: a coroutine created and then abandoned by
        the error below would leak a "never awaited" warning.
        """
        if threading.current_thread() is self._thread:
            # Waiting on our own loop from inside it can never finish.
            raise RuntimeError(
                "an async judge adapted by from_async() was called from its "
                "own event loop; await the async judge directly instead."
            )
        return asyncio.run_coroutine_threadsafe(make(), self.loop).result()

    def close(self) -> None:
        if self.loop.is_closed():
            return
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join()
        self.loop.close()


class AsyncJudgeAdapter:
    """A synchronous `Judge` in front of an `AsyncJudge`.

    Thread-safe: any number of audit workers may call it at once, and each
    call becomes one coroutine on the shared loop.
    """

    def __init__(self, judge: AsyncJudge, *, concurrency: int = 8) -> None:
        if concurrency < 1:
            raise ValueError("concurrency must be at least 1.")
        self._judge = judge
        self.concurrency = concurrency
        self.name = getattr(judge, "name", judge.__class__.__name__)
        self._loop = _LoopThread(concurrency)

    @property
    def inner(self) -> AsyncJudge:
        return self._judge

    async def _bounded(self, coroutine: Awaitable[_T]) -> _T:
        async with self._loop.semaphore:
            return await coroutine

    def judge(self, *, prompt: str, response: str, rubric: str) -> Judgment:
        return self._loop.call(
            lambda: self._bounded(
                self._judge.ajudge(prompt=prompt, response=response, rubric=rubric)
            )
        )

    def close(self) -> None:
        """Stop the background loop. Safe to call more than once."""
        self._loop.close()

    def __enter__(self) -> "AsyncJudgeAdapter":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class AsyncPairwiseJudgeAdapter(AsyncJudgeAdapter):
    """An adapter that also offers `compare()`, for judges with `acompare()`."""

    def compare(self, *, prompt: str, a: str, b: str, rubric: str) -> Verdict:
        return self._loop.call(
            lambda: self._bounded(
                self._judge.acompare(  # type: ignore[attr-defined]
                    prompt=prompt, a=a, b=b, rubric=rubric
                )
            )
        )


class _TokenForwarding:
    """Forward `token_usage()` so `metered()` can count an async judge's tokens."""

    def token_usage(self):  # type: ignore[no-untyped-def]
        return self._judge.token_usage()  # type: ignore[attr-defined]


def from_async(judge: AsyncJudge, *, concurrency: int = 8) -> AsyncJudgeAdapter:
    """Adapt an async judge so every juryrig audit can run against it.

    The adapter grows `compare()` only when the judge has `acompare()`, and
    `token_usage()` only when the judge has it, so wrapping never makes a
    judge look more capable than it is — `audit_suite()` and `metered()`
    both decide what to measure by what the judge offers.

    Close the adapter when done (or use it as a context manager) to stop
    its background thread.
    """
    if not isinstance(judge, AsyncJudge):
        raise TypeError(
            f"{type(judge).__name__} has no `async def ajudge(...)`; "
            "from_async() adapts async judges only."
        )
    base: type[AsyncJudgeAdapter] = (
        AsyncPairwiseJudgeAdapter
        if isinstance(judge, AsyncPairwiseJudge)
        else AsyncJudgeAdapter
    )
    if callable(getattr(judge, "token_usage", None)):
        base = type(f"Token{base.__name__}", (_TokenForwarding, base), {})
    return base(judge, concurrency=concurrency)


async def run_in_thread(fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
    """Run a blocking juryrig call from async code without stalling the loop.

    `audit_suite()` and friends block while they wait on the judge. Called
    directly inside a coroutine they would freeze every other task on your
    loop for the length of the audit; this runs them on a worker thread.
    """
    return await asyncio.to_thread(fn, *args, **kwargs)
