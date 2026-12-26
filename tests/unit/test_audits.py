"""Audits (국정감사) have no agenda: which ones are read, when, and what is said about it."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from kasm.adapters.korea.client import ApiPage
from kasm.adapters.korea.fetcher import FetchedMinutes
from kasm.adapters.korea.sources import DATASET_BY_SOURCE, MeetingSource, classify_meeting
from kasm.audits import (
    audits_to_read,
    committees_of_bills,
    committees_of_subject,
    split_audit_question,
)
from kasm.core.issue_digest import build_issue_digest
from kasm.live import LiveAssemblyServices
from kasm.storage.database import Database

AUDIT = DATASET_BY_SOURCE[MeetingSource.AUDIT]
WELFARE = "보건복지위원회"
HEADER = "2025년도 국정감사\n보건복지위원회회의록\n"


def _row(number: int, day: str, committee: str = WELFARE) -> dict[str, str]:
    return {
        "CONF_ID": f"N{number}",
        "ERACO": "제22대",
        "CONF_DT": day,
        "CONF_KND": "국정감사 회의록",
        "CMIT_NM": committee,
        "DOWN_URL": f"https://record.assembly.go.kr/assembly/viewer/minutes/download/pdf.do?id={number}",
    }


@pytest.mark.parametrize(
    ("query", "rest", "years"),
    (
        ("2025년 국정감사에서 비대면진료", "비대면진료", (2025,)),
        ("국정감사에서 나온 채용절차법 논의", "채용절차법 논의", ()),
        ("2024년 국감과 2025년도 국감에서 지적된 의료 마이데이터", None, (2024, 2025)),
    ),
)
def test_audit_wording_is_a_place_to_look_and_not_a_subject(
    query: str, rest: str | None, years: tuple[int, ...]
) -> None:
    found, asked, named = split_audit_question(query)

    assert asked
    assert named == years
    if rest is not None:
        assert found == rest


@pytest.mark.parametrize(
    "query", ("채용절차법 개정 논의", "국정감사 및 조사에 관한 법률 개정안", "국감원 설치")
)
def test_a_question_about_something_else_is_left_alone(query: str) -> None:
    assert split_audit_question(query) == (query, False, ())


def test_ministry_days_of_the_newest_audit_are_read_first() -> None:
    rows = [
        *(_row(day, f"2025-10-{day}") for day in (14, 15, 17, 21, 23, 30)),
        _row(8, "2024-10-08"),
        _row(99, "2025-10-14", "국방위원회"),
    ]

    order = [row["CONF_DT"] for row in audits_to_read(rows, (WELFARE,))]

    # The closing day, then the opening days; agencies come after every ministry day.
    assert order[:3] == ["2025-10-30", "2025-10-15", "2025-10-17"]
    assert set(order) == {row["CONF_DT"] for row in rows if row["CMIT_NM"] == WELFARE}
    assert [row["CONF_DT"] for row in audits_to_read(rows, (WELFARE,), years=(2024,))] == [
        "2024-10-08"
    ]


def test_the_committee_is_found_under_its_earlier_name() -> None:
    renamed = _row(1, "2024-10-10", "환경노동위원회")

    assert audits_to_read([renamed], ("기후에너지환경노동위원회",)) == [renamed]
    assert committees_of_bills(
        [{"committee": "가"}, {"committee": "나"}, {"committee": "나"}, {"committee": None}]
    ) == ("나", "가")
    assert classify_meeting(renamed) is MeetingSource.AUDIT


class _Client:
    api_key = "fixture-key"

    def __init__(self, audits: list[dict[str, str]]) -> None:
        self.audits = audits

    def fetch_page(
        self,
        dataset: str,
        *,
        page: int = 1,
        page_size: int = 100,
        parameters: dict[str, Any] | None = None,
        refresh: bool = False,
    ) -> ApiPage:
        del refresh, parameters
        rows = tuple(self.audits) if dataset == AUDIT else ()
        return ApiPage(dataset, page, page_size, len(rows), rows, "https://fixture", dataset)


def _service(tmp_path: Any, texts: dict[str, str]) -> tuple[LiveAssemblyServices, list[str]]:
    """Serve one audit per text; return the service and the list of what it downloaded."""

    database = Database(tmp_path / "audits.sqlite3")
    database.initialize()
    rows = [_row(number, day) for number, day in enumerate(texts, start=1)]
    said = {row["DOWN_URL"]: texts[row["CONF_DT"]] for row in rows}
    downloaded: list[str] = []

    def fetch(url: str, **_options: Any) -> FetchedMinutes:
        downloaded.append(url)
        path = tmp_path / f"{len(downloaded)}.txt"
        path.write_text(said[url], encoding="utf-8")
        return SimpleNamespace(  # type: ignore[return-value]
            source_url=url,
            source_hash="a" * 64,
            retrieved_at=datetime(2026, 12, 24, tzinfo=UTC),
            text=said[url],
            pdf_path=path,
            text_path=path,
        )

    service = LiveAssemblyServices(
        database,
        client=_Client(rows),  # type: ignore[arg-type]
        fetcher=SimpleNamespace(fetch=fetch),  # type: ignore[arg-type]
        now=lambda: datetime(2026, 12, 24, tzinfo=UTC),
    )
    return service, downloaded


REMOTE = (
    HEADER + "◯김윤 위원 비대면진료는 초진 범위를 줄여야 합니다. 안전 문제가 있기 때문입니다.\n"
    "◯보건복지부장관 정은경 비대면진료는 재진 환자를 중심으로 하겠습니다. 의견을 반영하겠습니다.\n"
    "◯위원장 박주민 감사를 마치겠습니다.\n(21시02분 감사종료)\n"
)
OTHER = HEADER + "◯김윤 위원 담뱃값 인상은 필요하지 않다고 생각합니다. 서민 부담 때문입니다.\n"


def test_an_audit_question_is_answered_from_the_audits(tmp_path: Any) -> None:
    service, downloaded = _service(tmp_path, {"2025-10-14": REMOTE, "2025-10-30": OTHER})

    result = service.explore_issue(
        "2025년 국정감사에서 비대면진료", committee=WELFARE, limit=5
    )

    speakers = {speech["speaker"] for speech in result["speeches"]}
    assert {"김윤", "정은경"} <= speakers
    assert all("비대면진료" in speech["text"] for speech in result["speeches"])
    assert result["live_refresh"]["audits"]["found"] == 2
    assert result["live_refresh"]["audits"]["read"] == 2
    assert len(downloaded) == 2


@pytest.mark.parametrize(
    ("query", "committees"),
    (
        ("비대면진료 논의", (WELFARE,)),
        ("전세사기 피해자", ("국토교통위원회",)),
        ("건설현장 중대재해", ("기후에너지환경노동위원회",)),
        # Equally long words leave both.
        ("인공지능 중소기업", ("과학기술정보방송통신위원회", "산업통상자원중소벤처기업위원회")),
        ("국회 의사일정", ()),
        ("드론 규제", ()),
    ),
)
def test_the_subject_names_the_committee_that_audits_it(
    query: str, committees: tuple[str, ...]
) -> None:
    assert committees_of_subject(query) == committees


@pytest.mark.parametrize("query", ("2025년 국정감사에서 비대면진료 논의", "비대면진료 논의"))
def test_a_subject_in_no_bill_title_still_reaches_the_audits(tmp_path: Any, query: str) -> None:
    service, _downloaded = _service(tmp_path, {"2025-10-14": REMOTE})

    result = service.explore_issue(query, limit=5)

    assert {"김윤", "정은경"} <= {speech["speaker"] for speech in result["speeches"]}
    assert result["live_refresh"]["audits"]["committees"] == [WELFARE]


def test_audits_kept_from_an_earlier_question_are_not_called_unread() -> None:
    audit = {"meeting_id": "m", "title": "2025년 국정감사 보건복지위원회", "date": "2025-10-14"}
    payload = {"answer_brief": {"stages": {"audit": {"meetings": [audit]}}}, "live_refresh": {}}

    digest = build_issue_digest(payload, detail="standard", terms=("의대",))

    assert digest["checked"][0]["meetings_read"] == digest["checked"][0]["meetings_found"] == 1
    assert any("받아 둔 1건" in line for line in digest["limits"])
    assert not any("읽지 않았습니다" in line for line in digest["limits"])


def test_audits_fill_in_when_the_agenda_search_finds_almost_nothing(tmp_path: Any) -> None:
    service, _downloaded = _service(tmp_path, {"2025-10-14": REMOTE, "2025-10-30": OTHER})

    result = service.explore_issue("비대면진료 논의", committee=WELFARE, limit=5)

    assert {"김윤", "정은경"} <= {speech["speaker"] for speech in result["speeches"]}
    # An audit on something else is read, reported and not kept.
    kept = service.database.connection.execute("SELECT COUNT(*) FROM meetings").fetchone()[0]
    assert kept == 1
    assert result["live_refresh"]["audits"]["read"] == 2


def test_storing_a_meeting_does_not_slow_down_as_the_store_grows(tmp_path: Any) -> None:
    database = Database(tmp_path / "indexes.sqlite3")
    database.initialize()

    for column in ("previous_speech_id", "next_speech_id"):
        plan = database.connection.execute(
            f"EXPLAIN QUERY PLAN SELECT id FROM speeches WHERE {column} = ?", ("x",)
        ).fetchall()
        assert "USING" in str([tuple(row) for row in plan]) and "SCAN" not in str(
            [tuple(row) for row in plan]
        )


def test_search_list_and_complete_text_cover_audits_too(tmp_path: Any) -> None:
    service, _downloaded = _service(tmp_path, {"2025-10-14": REMOTE})

    listed = service.list_meetings(
        committee=WELFARE, date_from="2025-10-01", date_to="2025-10-31"
    )
    assert [(item["date"], item["meeting_type"]) for item in listed] == [("2025-10-14", "audit")]
    assert "국정감사" in listed[0]["title"]

    found = service.search("2025년 국정감사 비대면진료", committee=WELFARE, assembly_term=22)
    assert {row["speaker"] for row in found} >= {"김윤", "정은경"}

    # A later request may reach a server that has read nothing yet.
    (tmp_path / "fresh").mkdir()
    fresh, _again = _service(tmp_path / "fresh", {"2025-10-14": REMOTE})
    speech = fresh.get(str(found[0]["speech_id"]))
    assert speech is not None
    assert "비대면진료" in speech["text"]


def test_a_request_does_not_name_a_committee_by_accident() -> None:
    # "주세" would be 주류세, and it stands in every polite request.
    assert committees_of_subject("그 법안을 정리해 주세요") == ()
    assert committees_of_subject("주택임대차 보호") == ("법제사법위원회",)
