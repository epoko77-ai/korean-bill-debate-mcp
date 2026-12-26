"""Read why a bill was filed (제안이유) when its title does not say what it is about.

"의료법 일부개정법률안" names the law that is amended, not the subject. The official API
returns the reasons of one bill per request, so they are kept once read: the reasons of a
filed bill do not change, and the next question only has to read the bills filed since.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from contextvars import copy_context
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from threading import Event, Lock
from typing import Any, Final, Protocol

from kasm.core.concurrency import run_all

SUMMARY_DATASET: Final = "BPMBILLSUMMARY"
# One small request per bill, answered in a fifth of a second.
_CONCURRENCY: Final = 12
_MAX_FAILURES: Final = 5
_LAST_REQUESTS_SECONDS: Final = 2.0
_SHELF_CONCURRENCY: Final = 8
_DAILY_LIMIT: Final = "ERROR-337"


class SummaryClient(Protocol):
    """The part of the official API client that reading summaries needs."""

    def fetch_page(
        self,
        dataset: str,
        *,
        page: int = 1,
        page_size: int = 100,
        parameters: Mapping[str, str | int] | None = None,
    ) -> Any: ...


class SummaryShelf(Protocol):
    """Keeps the summaries of one committee under one name."""

    def load(self, name: str) -> bytes | None: ...

    def save(self, name: str, content: bytes) -> None: ...


class FileSummaryShelf:
    """Keep summaries in the private data directory of a local server."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def load(self, name: str) -> bytes | None:
        path = self.root / name
        return path.read_bytes() if path.exists() else None

    def save(self, name: str, content: bytes) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        unfinished = path.with_suffix(f".{time.monotonic_ns()}.tmp")
        unfinished.write_bytes(content)
        unfinished.replace(path)


@dataclass(frozen=True, slots=True)
class SummaryReading:
    """The summaries of the bills asked for, and the bills that were not read."""

    texts: Mapping[str, str]
    unread: tuple[str, ...] = ()
    # The user's key has no requests left today.
    daily_limit: bool = False


class SummaryRead:
    """A reading that goes on in the background until it is closed."""

    def __init__(
        self,
        client: SummaryClient,
        numbers: Sequence[str],
        known: Mapping[str, str],
        *,
        most: int | None,
        may_go_on: Callable[[], bool],
        keep: Callable[[Mapping[str, str]], None],
    ) -> None:
        self._client = client
        self._numbers = numbers
        self._texts = {number: known[number] for number in numbers if number in known}
        self._new: dict[str, str] = {}
        missing = [number for number in numbers if number not in known][:most]
        self._missing = iter(missing)
        self._may_go_on = may_go_on
        self._keep = keep
        self._lock = Lock()
        self._stopped = Event()
        self._failures = 0
        self._daily_limit = False
        workers = min(_CONCURRENCY, len(missing))
        self._pool = ThreadPoolExecutor(max(1, workers), thread_name_prefix="kbd-summary")
        # Each worker sees the caller's context, which carries the API key of a hosted request.
        self._workers = [
            self._pool.submit(copy_context().run, self._work) for _ in range(workers)
        ]

    def so_far(self, seconds: float | None = None) -> SummaryReading:
        """Return what has been read after at most *seconds*, or once all is read."""

        wait(self._workers, timeout=seconds)
        with self._lock:
            texts = {**self._texts, **self._new}
            return SummaryReading(
                {number: texts[number] for number in self._numbers if number in texts},
                tuple(number for number in self._numbers if number not in texts),
                self._daily_limit,
            )

    def close(self) -> SummaryReading:
        """Stop reading, keep what is new for the next question, and return all of it."""

        self._stopped.set()
        reading = self.so_far(_LAST_REQUESTS_SECONDS)
        self._pool.shutdown(wait=False, cancel_futures=True)
        with self._lock:
            new, self._new = self._new, {}
            self._texts |= new
        # A bill filed this week may not have its reasons yet, so an empty answer is not kept.
        if new := {number: text for number, text in new.items() if text}:
            self._keep(new)
        return reading

    def _work(self) -> None:
        while not self._stopped.is_set() and self._may_go_on():
            with self._lock:
                number = next(self._missing, None)
            if number is None:
                return
            try:
                page = self._client.fetch_page(
                    SUMMARY_DATASET, page=1, page_size=5, parameters={"BILL_NO": number}
                )
            except (OSError, RuntimeError, ValueError) as exc:
                self._note_failure(exc)
                continue
            text = next((str(row.get("SUMMARY") or "").strip() for row in page.rows), "")
            with self._lock:
                self._new[number] = text

    def _note_failure(self, exc: Exception) -> None:
        with self._lock:
            self._failures += 1
            self._daily_limit = self._daily_limit or _DAILY_LIMIT in str(exc)
            if self._daily_limit or self._failures >= _MAX_FAILURES:
                self._stopped.set()


class BillSummaries:
    """Read the summaries of many bills, asking the official API only for new ones."""

    def __init__(
        self, shelf: SummaryShelf | None = None, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._shelf = shelf
        self._clock = clock

    def begin(
        self,
        client: SummaryClient,
        *,
        assembly_term: int,
        committee: str,
        bill_numbers: Iterable[str],
        seconds: float,
        most: int | None = None,
    ) -> SummaryRead:
        """Start reading *bill_numbers*, the first ones first, for at most *seconds*.

        At most *most* summaries are requested; those that were kept do not count.
        """

        name = _shelf_name(assembly_term, committee)
        stop_at = self._clock() + seconds
        return SummaryRead(
            client,
            tuple(dict.fromkeys(bill_numbers)),
            self._load(name),
            most=most,
            may_go_on=lambda: self._clock() < stop_at,
            keep=partial(self._save, name),
        )

    def read(
        self,
        client: SummaryClient,
        *,
        assembly_term: int,
        committee: str,
        bill_numbers: Iterable[str],
        seconds: float,
    ) -> SummaryReading:
        """Return the summaries of *bill_numbers* that can be read within *seconds*."""

        reading = self.begin(
            client,
            assembly_term=assembly_term,
            committee=committee,
            bill_numbers=bill_numbers,
            seconds=seconds,
        )
        try:
            reading.so_far()
        finally:
            result = reading.close()
        return result

    def kept(self, assembly_term: int, committees: Sequence[str]) -> dict[str, dict[str, str]]:
        """Return the summaries that earlier questions have read, by committee."""

        names = [_shelf_name(assembly_term, committee) for committee in committees]
        found = run_all([partial(self._load, name) for name in names], limit=_SHELF_CONCURRENCY)
        return {name: texts for name, texts in zip(committees, found, strict=True) if texts}

    def _load(self, name: str) -> dict[str, str]:
        if self._shelf is None:
            return {}
        try:
            content = self._shelf.load(name)
            kept = json.loads(gzip.decompress(content)) if content else {}
        except Exception:  # The store is only a shortcut; the official API has the same texts.
            return {}
        return {str(number): str(text) for number, text in kept.items()}

    def _save(self, name: str, new: Mapping[str, str]) -> None:
        if self._shelf is None:
            return
        # Another question may have added to it in the meantime.
        kept = {**self._load(name), **new}
        content = json.dumps(kept, ensure_ascii=False, sort_keys=True).encode()
        try:
            self._shelf.save(name, gzip.compress(content, mtime=0))
        except Exception:  # As above: the answer does not depend on it.
            return


def _shelf_name(assembly_term: int, committee: str) -> str:
    # Committee names are Korean and object names should not be.
    return f"{assembly_term}/{hashlib.sha256(committee.encode()).hexdigest()[:16]}.json.gz"


__all__ = [
    "SUMMARY_DATASET",
    "BillSummaries",
    "FileSummaryShelf",
    "SummaryRead",
    "SummaryReading",
    "SummaryShelf",
]
