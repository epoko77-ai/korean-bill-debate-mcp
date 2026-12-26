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
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from threading import Event
from typing import Any, Final, Protocol

from kasm.core.concurrency import run_all

SUMMARY_DATASET: Final = "BPMBILLSUMMARY"
# One small request per bill, answered in a fifth of a second.
_CONCURRENCY: Final = 12
_MAX_FAILURES: Final = 5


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
    """The summaries of the bills asked for, and the bills that could not be read in time."""

    texts: Mapping[str, str]
    unread: tuple[str, ...] = ()


class BillSummaries:
    """Read the summaries of many bills, asking the official API only for new ones."""

    def __init__(
        self, shelf: SummaryShelf | None = None, *, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self._shelf = shelf
        self._clock = clock

    def read(
        self,
        client: SummaryClient,
        *,
        assembly_term: int,
        committee: str,
        bill_numbers: Iterable[str],
        seconds: float,
    ) -> SummaryReading:
        """Return the summaries of *bill_numbers*, the first ones first if time runs out."""

        numbers = tuple(dict.fromkeys(bill_numbers))
        name = _shelf_name(assembly_term, committee)
        known = self._load(name)
        missing = [number for number in numbers if number not in known]
        fetched = self._fetch(client, missing, stop_at=self._clock() + seconds)
        # A bill filed this week may not have its reasons yet, so an empty answer is not kept.
        if new := {number: text for number, text in fetched.items() if text}:
            self._save(name, new)
        texts = {**known, **fetched}
        return SummaryReading(
            {number: texts[number] for number in numbers if number in texts},
            tuple(number for number in numbers if number not in texts),
        )

    def _fetch(
        self, client: SummaryClient, numbers: list[str], *, stop_at: float
    ) -> dict[str, str]:
        failures: list[str] = []
        refused = Event()

        def fetch(number: str) -> str | None:
            if refused.is_set() or self._clock() >= stop_at:
                return None
            try:
                page = client.fetch_page(
                    SUMMARY_DATASET, page=1, page_size=5, parameters={"BILL_NO": number}
                )
            except (OSError, RuntimeError, ValueError):
                # The day's request limit answers every further call the same way.
                failures.append(number)
                if len(failures) >= _MAX_FAILURES:
                    refused.set()
                return None
            return next((str(row.get("SUMMARY") or "").strip() for row in page.rows), "")

        texts = run_all([partial(fetch, number) for number in numbers], limit=_CONCURRENCY)
        return {
            number: text for number, text in zip(numbers, texts, strict=True) if text is not None
        }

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
    "SummaryReading",
    "SummaryShelf",
]
