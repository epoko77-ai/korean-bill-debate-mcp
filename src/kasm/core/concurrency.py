"""Run independent requests to the official sources side by side."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import copy_context
from typing import TypeVar

T = TypeVar("T")

# Enough to stop requests from queueing behind each other, few enough to stay polite.
SOURCE_CONCURRENCY = 4


@contextmanager
def started(
    calls: Sequence[Callable[[], T]], *, limit: int = SOURCE_CONCURRENCY
) -> Iterator[list[Future[T]]]:
    """Start calls together and hand back their futures in the given order.

    Each call sees the caller's context, which carries the API key of a hosted request.
    Calls that have not begun when the block ends are dropped; running ones are awaited.
    """

    workers = max(1, min(limit, len(calls)))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="kbd-source") as pool:
        futures = [pool.submit(copy_context().run, call) for call in calls]
        try:
            yield futures
        finally:
            for future in futures:
                future.cancel()


def run_all(calls: Sequence[Callable[[], T]], *, limit: int = SOURCE_CONCURRENCY) -> list[T]:
    """Return every result in the given order, or raise the first failure in that order."""

    if len(calls) < 2:
        return [call() for call in calls]
    with started(calls, limit=limit) as futures:
        return [future.result() for future in futures]
