"""Independent work runs side by side, and the answer does not depend on who finishes first."""

from __future__ import annotations

import sqlite3
import time
from contextvars import ContextVar
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from threading import Barrier, Lock
from typing import Any

import pytest

from kasm.adapters.korea.client import ApiPage
from kasm.adapters.korea.fetcher import FetchedMinutes
from kasm.adapters.korea.ingestion import OpenAssemblyIngestor
from kasm.adapters.korea.parser import parse_transcript
from kasm.adapters.korea.sources import DATASET_BY_SOURCE, MeetingSource
from kasm.core.concurrency import run_all, started
from kasm.core.files import write_atomically
from kasm.live import LiveAssemblyServices
from kasm.storage.database import Database

COMMITTEE = DATASET_BY_SOURCE[MeetingSource.COMMITTEE]
CLOSING = """◯위원장 김정호  이상으로 오늘 회의를 마치겠습니다.
산회를 선포합니다.
                                        (10시54분 산  회)
"""
APPENDIX = """
【전자투표 찬반 의원 성명】
◯   채용절차의 공정화에 관한 법률 일부개정법률안
◯출석 위원(23인)
 곽상언  김기현
◯정부 측 및 기타 참석자
 차관  권창준
【보고사항】
◯의안 회부  채용절차의 공정화에 관한 법률 일부개정법률안(의안번호 2220838)
"""


def test_results_keep_their_order_and_the_callers_context() -> None:
    api_key: ContextVar[str | None] = ContextVar("key", default=None)
    api_key.set("caller")
    together = Barrier(3, timeout=5)

    def call(number: int) -> tuple[int, str | None]:
        together.wait()  # Fails unless all three calls are running at once.
        time.sleep(0.02 * (3 - number))
        return number, api_key.get()

    assert run_all([partial(call, number) for number in range(3)]) == [
        (0, "caller"),
        (1, "caller"),
        (2, "caller"),
    ]


def test_the_first_failure_in_order_is_raised() -> None:
    def fail(message: str, delay: float) -> None:
        time.sleep(delay)
        raise RuntimeError(message)

    with pytest.raises(RuntimeError, match="first"):
        run_all([partial(fail, "first", 0.05), partial(fail, "second", 0.0)])


def test_no_more_calls_run_at_once_than_allowed() -> None:
    lock, running, most = Lock(), 0, 0

    def call() -> None:
        nonlocal running, most
        with lock:
            running += 1
            most = max(most, running)
        time.sleep(0.01)
        with lock:
            running -= 1

    with started([call] * 9, limit=3) as futures:
        for future in futures:
            future.result()
    assert most <= 3


def test_an_interrupted_write_keeps_the_previous_file(tmp_path: Path) -> None:
    target = tmp_path / "minutes.pdf"
    write_atomically(target, b"complete")

    with pytest.raises(TypeError):
        write_atomically(target, "not bytes")  # type: ignore[arg-type]

    assert target.read_bytes() == b"complete"
    assert [path.name for path in tmp_path.iterdir()] == ["minutes.pdf"]


def _row(number: int, day: str = "2026-09-01") -> dict[str, Any]:
    return {
        "CONFER_NUM": str(number),
        "CONF_ID": str(number),
        "TITLE": f"제439회 제{number}차 기후에너지환경노동위원회",
        "CLASS_NAME": "상임위원회",
        "DAE_NUM": "22",
        "COMM_NAME": "기후에너지환경노동위원회",
        "CONF_DATE": day,
        "SUB_NAME": f"{number}. 채용절차의 공정화에 관한 법률 일부개정법률안",
        "PDF_LINK_URL": f"https://record.assembly.go.kr/minutes.pdf?id={number}",
    }


def test_minutes_are_stored_in_one_transaction(tmp_path: Path) -> None:
    database = Database(tmp_path / "commits.sqlite3")
    database.initialize()
    statements: list[str] = []
    database.connection.set_trace_callback(statements.append)
    turns = "\n".join(
        f"◯위원 김주영  채용 {number}번 질의입니다.\n◯차관 권창준  답변드리겠습니다."
        for number in range(30)
    )

    OpenAssemblyIngestor(database).ingest(_row(1), turns)

    assert database.connection.execute("SELECT count(*) FROM speeches").fetchone()[0] == 60
    assert statements.count("COMMIT") == 1


def test_a_failure_leaves_no_partly_stored_meeting(tmp_path: Path) -> None:
    database = Database(tmp_path / "rollback.sqlite3")
    database.initialize()
    ingestor = OpenAssemblyIngestor(database)
    ingestor.ingest(_row(1), "◯위원 김주영  처음 저장한 발언입니다.")

    def fail(_relation: object) -> None:
        raise sqlite3.OperationalError("disk is full")

    ingestor.relations.save = fail  # type: ignore[method-assign]
    with pytest.raises(sqlite3.OperationalError):
        ingestor.ingest(_row(1), "◯위원 김주영  질의입니다?\n◯차관 권창준  답변입니다.")

    rows = database.connection.execute("SELECT text FROM speeches").fetchall()
    assert [row["text"] for row in rows] == ["처음 저장한 발언입니다."]
    # The connection commits normally again after the failure.
    OpenAssemblyIngestor(database).ingest(_row(2), "◯위원 김주영  다음 회의입니다.")
    assert not database.connection.in_transaction


def test_the_printed_appendix_is_not_part_of_the_last_remark() -> None:
    speeches = parse_transcript(CLOSING + APPENDIX).speeches

    assert [speech.speaker_name for speech in speeches] == ["김정호"]
    assert speeches[0].text.splitlines()[1:] == ["산회를 선포합니다.", "(10시54분 산 회)"]


def test_the_attendance_list_ends_minutes_without_a_closing_note() -> None:
    source = "◯위원장 김정호  회의를 마치겠습니다.\n\n◯출석 의원(288인)\n 강경숙  강준현\n"

    (speech,) = parse_transcript(source).speeches

    assert speech.text == "회의를 마치겠습니다."


def test_a_remark_about_attendance_stays_in_the_debate() -> None:
    source = "◯위원 김주영  ◯출석 위원이 적습니다.\n(10시54분 산회)라고 적힌 기록입니다.\n"

    (speech,) = parse_transcript(source).speeches

    assert "적습니다" in speech.text and "기록입니다" in speech.text


class AgendaClient:
    api_key = "fixture-key"

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def fetch_page(
        self,
        dataset: str,
        *,
        page: int = 1,
        page_size: int = 100,
        parameters: dict[str, Any] | None = None,
        refresh: bool = False,
    ) -> ApiPage:
        del refresh
        wanted = str((parameters or {}).get("SUB_NAME") or "")
        rows = [row for row in self.rows if dataset == COMMITTEE and wanted in row["SUB_NAME"]]
        return ApiPage(dataset, page, page_size, len(rows), tuple(rows), "https://fixture", dataset)


class SlowFirstFetcher:
    """Needs two downloads at once; the one that was asked for first finishes last."""

    def __init__(self, path: Path, *, broken: str = "") -> None:
        self.path, self.broken = path, broken
        self.together = Barrier(2, timeout=5)
        self.finished: list[str] = []

    def fetch(self, source_url: str, *, refresh: bool = False) -> FetchedMinutes:
        del refresh
        first = self.together.wait() == 0
        number = source_url.rpartition("=")[2]
        time.sleep(0.05 if first else 0.0)
        self.finished.append(number)
        if number == self.broken:
            raise RuntimeError("official minutes request failed")
        text = f"◯위원 김주영  채용절차 {number}번 회의의 질의입니다."
        return FetchedMinutes(source_url, f"hash-{number}", self.path, self.path, text)


def _read_two_minutes(tmp_path: Path, *, broken: str = "") -> LiveAssemblyServices:
    database = Database(tmp_path / f"parallel{broken}.sqlite3")
    database.initialize()
    service = LiveAssemblyServices(
        database,
        client=AgendaClient([_row(1, "2026-12-01"), _row(2, "2026-12-02")]),  # type: ignore[arg-type]
        fetcher=SlowFirstFetcher(tmp_path, broken=broken),  # type: ignore[arg-type]
        max_minutes_per_request=2,
        now=lambda: datetime(2026, 12, 24, tzinfo=UTC),
    )
    service._refresh_meetings(
        query="채용절차", committee=None, months=["2026-12"], ingest_minutes=True
    )
    return service


def test_minutes_are_downloaded_together_and_stored_in_ranked_order(tmp_path: Path) -> None:
    service = _read_two_minutes(tmp_path)

    refresh = service.last_refresh
    assert (refresh["minutes_ingested"], refresh["bounded_core_attempted"]) == (2, 2)
    assert set(refresh["elapsed_seconds"]) == {"meeting_search", "minutes"}
    stored = service.database.connection.execute(
        "SELECT source_hash FROM speeches ORDER BY rowid"
    ).fetchall()
    ranked = [url.rpartition("=")[2] for url in refresh["bounded_core_official_urls"]]
    assert [row["source_hash"] for row in stored] == [f"hash-{number}" for number in ranked]


def test_one_failed_download_does_not_stop_the_other(tmp_path: Path) -> None:
    refresh = _read_two_minutes(tmp_path, broken="2").last_refresh

    assert (refresh["minutes_ingested"], refresh["minutes_failures"]) == (1, 1)
    assert refresh["failed_official_urls"] == ["https://record.assembly.go.kr/minutes.pdf?id=2"]
