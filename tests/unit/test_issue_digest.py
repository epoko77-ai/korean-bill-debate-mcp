"""The default answer is short enough to read, honest about its scope, and can be opened up."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from kasm.adapters.korea.client import ApiPage
from kasm.adapters.korea.fetcher import FetchedMinutes
from kasm.adapters.korea.sources import DATASET_BY_SOURCE, MeetingSource
from kasm.core.issue_digest import passage
from kasm.live import LiveAssemblyServices
from kasm.mcp.server import _INSTRUCTIONS
from kasm.mcp.tools import KasmTools, ServiceContext
from kasm.storage.database import Database

COMMITTEE = DATASET_BY_SOURCE[MeetingSource.COMMITTEE]
SUBCOMMITTEE = DATASET_BY_SOURCE[MeetingSource.SUBCOMMITTEE]
LABOR = "기후에너지환경노동위원회"
STAGES = {"subcommittee": "소위", "committee": "위원회", "plenary": "본회의"}


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False))


class CrowdedCatalog:
    """Sixteen long remarks at each of the three stages: the largest answer there is."""

    def explore_issue(self, query: str, **options: Any) -> dict[str, Any]:
        del query, options
        speeches = [
            {
                "speech_id": f"kna:22:{kind}:2026-03-0{day}:n05400{day}:speech-{number:04d}",
                "meeting_id": f"kna:22:{kind}:2026-03-0{day}:n05400{day}",
                "meeting": f"제22대 제433회 제{day}차 {title} (2026년 03월 0{day}일)",
                "meeting_type": kind,
                "date": f"2026-03-0{day}",
                "sequence": number,
                "speaker": f"발언자{number % 7}",
                "speaker_role": "위원",
                "matched_terms": ["플랫폼", "노동"],
                "text": f"{number}번 발언입니다. "
                + "플랫폼 노동 보호가 필요하다는 의견에 동의하지만 부담도 우려됩니다. " * 60,
                "citation": {"official_url": f"https://record.assembly.go.kr/{day}.pdf"},
            }
            for day, (kind, title) in enumerate(STAGES.items(), start=1)
            for number in range(16)
        ]
        return {"bills": [], "speeches": speeches, "discussion_threads": []}


def _crowded(detail: str) -> dict[str, Any]:
    catalog = CrowdedCatalog()
    services = ServiceContext(search=catalog, repository=catalog, catalog=catalog)  # type: ignore[arg-type]
    return KasmTools(services).explore_issue("플랫폼 노동", detail=detail)  # type: ignore[arg-type]


def test_the_default_answer_stays_readable_however_much_was_found() -> None:
    standard, full = _crowded("standard"), _crowded("full")

    assert _size(standard) < 12_000 < _size(full) < 40_000
    shown = [remark for meeting in standard["discussions"] for remark in meeting["remarks"]]
    assert len(shown) == 12
    assert {meeting["stage"] for meeting in standard["discussions"]} == {
        "소위원회",
        "상임위원회",
        "본회의",
    }
    assert all(meeting["url"].startswith("https://") for meeting in standard["discussions"])
    # What was left out is counted, listed and can be opened.
    assert standard["more"]["remarks_not_shown"] == 48 - 12
    assert all(item["speech_id"] for item in standard["more"]["remarks"])
    assert 'detail="full"' in standard["more"]["how"]
    assert sum(len(meeting["remarks"]) for meeting in full["discussions"]) == 48


def test_the_audit_record_is_still_available() -> None:
    audit = _crowded("audit")

    assert audit["answer_brief"]["evidence_ledger"]["totals"]["discovered_count"] == 48


def test_the_instructions_no_longer_demand_long_answers() -> None:
    assert len(_INSTRUCTIONS) < 1_000
    for demand in ("두 문장 이상", "하나도 버리지", "미완성", "체크리스트"):
        assert demand not in _INSTRUCTIONS


def test_a_passage_comes_from_the_part_on_the_subject() -> None:
    report = (
        "화장품법 개정안은 안전성 평가를 강화합니다. " * 12
        + "약사법 개정안은 의약품 도매상 허가에서\n\n20 제429회-보건복지소위제2차(2025년11월18일)\n"
        "비대면진료 중개업자를 제외합니다. " + "바이오의약품 법안은 산업을 지원합니다. " * 12
    )

    said = passage(report, ["약사법", "의약품", "도매상", "중개업자"], 200)

    assert "약사법 개정안은 의약품 도매상 허가에서\n비대면진료 중개업자를 제외합니다." in said
    assert "제429회" not in said
    assert said.startswith("… ") and said.endswith(" …")
    assert len(said) <= 200


def test_a_sentence_longer_than_the_passage_is_cut_around_the_subject() -> None:
    sentence = "가나다라 " * 80 + "채용절차 공정화가 필요하다는 점과 " + "마바사아 " * 80

    said = passage(sentence, ["채용절차"], 160)

    assert "채용절차 공정화가" in said
    assert len(said) <= 160


def _row(number: int, day: str, title: str, committee: str = LABOR) -> dict[str, Any]:
    return {
        "DAE_NUM": "22",
        "CONF_ID": f"n{number:06d}",
        "CONF_DATE": day,
        "COMM_NAME": committee,
        "TITLE": f"{committee} {number}차",
        "SUB_NAME": title,
        "PDF_LINK_URL": f"https://record.assembly.go.kr/minutes.pdf?id={number}",
    }


def _listed_sitting(number: int, committee: str) -> dict[str, Any]:
    return {
        "ERACO": "제22대",
        "CONF_ID": f"s{number:06d}",
        "CONF_DT": "2026-12-03",
        "CMIT_NM": committee,
        "SB_CMIT_NM": "법안심사소위원회",
        "DOWN_URL": f"https://record.assembly.go.kr/minutes.pdf?id={number}",
    }


class OfficialClient:
    api_key = "fixture-key"

    def __init__(self, rows: dict[str, list[dict[str, Any]]]) -> None:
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
        asked = parameters or {}
        rows = tuple(
            row
            for row in self.rows.get(dataset, [])
            if str(asked.get("SUB_NAME") or "") in str(row.get("SUB_NAME") or "")
            and str(asked.get("CONF_DATE") or "") in str(row.get("CONF_DATE") or "")
            and str(asked.get("COMM_NAME") or "") in str(row.get("COMM_NAME") or "")
        )
        return ApiPage(dataset, page, page_size, len(rows), rows, "https://fixture", dataset)


class Minutes:
    def __init__(self, path: Path, texts: dict[int, str]) -> None:
        self.path, self.texts = path, texts
        self.read: list[int] = []

    def fetch(self, source_url: str, *, refresh: bool = False) -> FetchedMinutes:
        del refresh
        number = int(source_url.rpartition("=")[2])
        self.read.append(number)
        return FetchedMinutes(
            source_url, f"hash-{number}", self.path, self.path, self.texts[number]
        )


AGENDA = "채용절차의 공정화에 관한 법률 일부개정법률안(의안번호 2220838)"
OFF_TOPIC = "◯위원 김주영  산업재해 예방 예산의 개정 내역을 질의합니다."
ON_TOPIC = "◯위원 김주영  채용절차 공정화를 위해 채용광고의 거짓 정보를 막아야 합니다."


def _service(tmp_path: Path, name: str, texts: dict[int, str], minutes: int) -> Any:
    database = Database(tmp_path / f"{name}.sqlite3")
    database.initialize()
    return LiveAssemblyServices(
        database,
        client=OfficialClient(  # type: ignore[arg-type]
            {
                COMMITTEE: [
                    _row(number, f"2026-12-{20 - number:02d}", AGENDA)
                    for number in texts
                    if number < 50
                ],
                SUBCOMMITTEE: [
                    _listed_sitting(51, "농림축산식품해양수산위원회"),
                    _listed_sitting(52, LABOR),
                ],
            }
        ),
        fetcher=Minutes(tmp_path, {51: OFF_TOPIC, 52: OFF_TOPIC, **texts}),  # type: ignore[arg-type]
        max_minutes_per_request=minutes,
        now=lambda: datetime(2026, 12, 24, tzinfo=UTC),
    )


def _ask(service: Any, **options: Any) -> dict[str, Any]:
    services = ServiceContext(search=service, repository=service, catalog=service)
    return KasmTools(services).explore_issue("채용절차 개정 논의", limit=5, **options)


def test_sittings_of_unrelated_committees_are_not_unread_evidence(tmp_path: Path) -> None:
    service = _service(tmp_path, "unrelated", {1: OFF_TOPIC}, minutes=5)

    answer = _ask(service)

    assert sorted(service.pipeline.fetcher.read) == [1, 52]
    assert "unread_meetings" not in answer["more"]
    assert "읽은 회의록 2건에 이 주제를 다룬 발언이 없습니다." in answer["limits"]
    assert "discussions" not in answer


def test_reading_goes_on_until_a_meeting_speaks_on_the_subject(tmp_path: Path) -> None:
    texts = {1: OFF_TOPIC, 2: OFF_TOPIC, 3: ON_TOPIC, 4: ON_TOPIC}
    service = _service(tmp_path, "further", texts, minutes=1)

    answer = _ask(service)

    assert service.pipeline.fetcher.read == [1, 2, 3]
    assert [meeting["date"] for meeting in answer["discussions"]] == ["2026-12-17"]
    refresh = service.last_refresh
    assert (refresh["minutes_ingested"], refresh["next_minutes_offset"]) == (3, 3)
    assert answer["more"]["next_minutes_offset"] == 3


def test_reading_on_has_a_limit(tmp_path: Path) -> None:
    service = _service(tmp_path, "limit", dict.fromkeys(range(1, 9), OFF_TOPIC), minutes=2)

    answer = _ask(service)

    assert len(service.pipeline.fetcher.read) == 8
    assert answer["more"]["unread_meetings"] == 1


@pytest.mark.parametrize("asked", ["환경노동위원회", LABOR])
def test_a_renamed_committee_is_searched_under_both_names(tmp_path: Path, asked: str) -> None:
    # The committee was renamed during the term; its earlier minutes keep the old name.
    service = _service(tmp_path, "renamed", {1: ON_TOPIC, 2: ON_TOPIC}, minutes=5)
    service.client.rows[COMMITTEE] = [
        _row(1, "2026-12-19", AGENDA),
        _row(2, "2026-12-18", AGENDA, "환경노동위원회"),
        _row(3, "2026-12-17", AGENDA, "법제사법위원회"),
    ]
    services = ServiceContext(search=service, repository=service, catalog=service)

    answer = KasmTools(services).explore_issue(f"{asked} 채용절차 개정 논의", limit=5)

    assert {1, 2} <= set(service.pipeline.fetcher.read)
    assert 3 not in service.pipeline.fetcher.read
    assert [meeting["date"] for meeting in answer["discussions"]] == ["2026-12-18", "2026-12-19"]


def test_a_shared_word_is_not_omitted_evidence(tmp_path: Path) -> None:
    # The remark says "개정" but nothing about hiring.
    audit = _ask(_service(tmp_path, "shared", {1: OFF_TOPIC}, minutes=5), detail="audit")

    assert audit["scope_inventory"]["speech_candidates"]["total"] == 0
    assert audit["answer_brief"]["evidence_ledger"]["totals"]["omitted_count"] == 0


@pytest.mark.parametrize("number", (3, 52))
def test_a_remark_opens_on_a_server_that_has_not_read_its_minutes(
    tmp_path: Path, number: int
) -> None:
    texts = {3: ON_TOPIC, 52: ON_TOPIC}
    first = _ask(_service(tmp_path, f"first-{number}", texts, minutes=5))
    speech_id = next(
        remark["speech_id"]
        for meeting in first["discussions"]
        for remark in meeting["remarks"]
        if f"{number:06d}:" in remark["speech_id"]
    )

    other = _service(tmp_path, f"other-{number}", texts, minutes=5)

    assert "채용광고" in other.get(speech_id)["text"]
    assert other.pipeline.fetcher.read == [number]
    fresh = _service(tmp_path, f"context-{number}", texts, minutes=5)
    assert len(fresh.context(speech_id)["speeches"]) == 1
    assert other.get("kna:22:committee:2026-12-17:n999999:speech-0001") is None
    assert other.get("not-an-id") is None


def test_a_subject_on_no_agenda_does_not_start_a_long_read(tmp_path: Path) -> None:
    service = _service(tmp_path, "absent", dict.fromkeys(range(1, 9), OFF_TOPIC), minutes=2)
    services = ServiceContext(search=service, repository=service, catalog=service)

    answer = KasmTools(services).explore_issue("신탁사기 방지 논의", limit=5)

    assert len(service.pipeline.fetcher.read) == 2
    assert any("다른 표현으로" in limit for limit in answer["limits"])
    assert "안건명에 주제어가 있는 회의가 없어 최근 회의 일부만 읽었습니다." in answer["limits"]
