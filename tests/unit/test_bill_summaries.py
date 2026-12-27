"""Finding bills by why they were filed when their titles do not name the subject."""

from __future__ import annotations

import gzip
import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from kasm.adapters.korea.bills import BILL_DATASET, BILL_STATUS_DATASET
from kasm.adapters.korea.client import ApiPage
from kasm.adapters.korea.parser import PARSER_VERSION
from kasm.adapters.korea.pipeline import distinct_minutes_rows
from kasm.adapters.korea.sources import DATASET_BY_SOURCE, MeetingSource
from kasm.adapters.korea.summaries import SUMMARY_DATASET, BillSummaries, FileSummaryShelf
from kasm.core.issue_digest import build_issue_digest
from kasm.core.models import Speech
from kasm.live import LiveAssemblyServices
from kasm.research.artifacts import BlobShelf
from kasm.research.collector import CollectionCoverage, MetadataCollection
from kasm.research.contracts import CoverageLedger, EvidenceCoverage, EvidenceType
from kasm.research.coverage_view import public_coverage
from kasm.research.engine import ResearchEngine
from kasm.research.planner import plan_research
from kasm.research.resolver import (
    SUMMARY_NOT_READ,
    SUMMARY_ON_ANOTHER_SUBJECT,
    accept_bills_by_summary,
    agenda_matcher,
    bills_to_check_by_summary,
    merged_title,
    merged_versions,
    resolve_metadata_candidates,
    selected_for_bills,
)
from kasm.research.subject import (
    bills_on_subject,
    is_agenda_of,
    keep_subject,
    purpose_of,
    subject_concepts,
)
from kasm.research.transcript_evidence import TranscriptEvidence
from kasm.storage.database import Database

AS_OF = datetime(2026, 12, 24, tzinfo=UTC)
WELFARE = "보건복지위원회"
TELEMEDICINE = (
    "제안이유 및 주요내용\n\n  현행법은 원격의료만 허용함.\n  이에 비대면진료의 대상과 방법을 "
    "정하여 비대면진료를 제도화하려는 것임(안 제34조의2)."
)
BACKGROUND = (
    "제안이유 및 주요내용\n\n  최근 비대면진료가 늘고 있음.\n  이에 의료인의 면허 신고 주기를 "
    "조정하려는 것임(안 제25조)."
)


class SummaryClient:
    """Answers the summary dataset, and the lists a question on a committee needs."""

    api_key = "fixture-key"

    def __init__(
        self,
        texts: dict[str, str],
        *,
        bills: tuple[dict[str, Any], ...] = (),
        meetings: tuple[dict[str, Any], ...] = (),
        broken: bool = False,
    ) -> None:
        self.texts = texts
        self.bills = bills
        self.meetings = meetings
        self.broken = broken
        self.statuses: tuple[dict[str, Any], ...] = ()
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def fetch_page(
        self,
        dataset: str,
        *,
        page: int = 1,
        page_size: int = 100,
        parameters: Any = None,
        refresh: bool = False,
    ) -> ApiPage:
        del refresh
        values = dict(parameters or {})
        self.calls.append((dataset, values))
        rows: list[dict[str, Any]] = []
        if dataset == SUMMARY_DATASET:
            if self.broken:
                raise RuntimeError("ERROR-337")
            number = str(values["BILL_NO"])
            rows = [{"BILL_NO": number, "SUMMARY": self.texts.get(number, "")}]
        elif dataset == BILL_DATASET:
            rows = [
                row
                for row in self.bills
                if values.get("COMMITTEE") == WELFARE
                or str(values.get("BILL_NAME") or "없음") in row["BILL_NAME"]
            ]
        elif dataset == BILL_STATUS_DATASET:
            rows = [row for row in self.statuses if row["BILL_NO"] == values.get("BILL_NO")]
        elif dataset in (
            DATASET_BY_SOURCE[MeetingSource.COMMITTEE],
            DATASET_BY_SOURCE[MeetingSource.PLENARY],
        ):
            plenary = dataset == DATASET_BY_SOURCE[MeetingSource.PLENARY]
            rows = [
                row
                for row in self.meetings
                if (row["CLASS_NAME"] == "국회본회의") is plenary
                and str(values.get("SUB_NAME", "")) in row["SUB_NAME"]
                and row["CONF_DATE"].startswith(str(values.get("CONF_DATE", "")))
            ]
        return ApiPage(dataset, page, page_size, len(rows), tuple(rows), "https://fixture", dataset)

    @property
    def read(self) -> list[str]:
        return [str(values["BILL_NO"]) for name, values in self.calls if name == SUMMARY_DATASET]


def _read(summaries: BillSummaries, client: SummaryClient, *numbers: str, seconds: float = 9.0):
    return summaries.read(
        client, assembly_term=22, committee=WELFARE, bill_numbers=numbers, seconds=seconds
    )


def test_a_summary_is_requested_once(tmp_path) -> None:
    client = SummaryClient({"2200001": TELEMEDICINE, "2200002": BACKGROUND})
    shelf = FileSummaryShelf(tmp_path)

    first = _read(BillSummaries(shelf), client, "2200001")
    second = _read(BillSummaries(shelf), client, "2200002", "2200001", "2200002")

    assert first.texts == {"2200001": TELEMEDICINE}
    assert dict(second.texts) == {"2200002": BACKGROUND, "2200001": TELEMEDICINE}
    assert client.read == ["2200001", "2200002"]
    assert not second.unread
    # One file for the committee, and nothing left over from writing it.
    (stored,) = (path for path in tmp_path.rglob("*") if path.is_file())
    assert stored.name.isascii()
    assert json.loads(gzip.decompress(stored.read_bytes())) == dict(second.texts)


def test_a_bill_without_a_summary_yet_is_asked_again(tmp_path) -> None:
    client = SummaryClient({})
    summaries = BillSummaries(FileSummaryShelf(tmp_path))

    assert _read(summaries, client, "2200001").texts == {"2200001": ""}
    _read(summaries, client, "2200001")

    assert client.read == ["2200001", "2200001"]


def test_reading_stops_when_time_is_up_and_names_what_is_left() -> None:
    clock = iter(range(1000))
    summaries = BillSummaries(clock=lambda: float(next(clock)))
    numbers = [f"22{number:05d}" for number in range(40)]

    reading = _read(
        summaries, SummaryClient(dict.fromkeys(numbers, "가")), *numbers, seconds=10.0
    )

    assert 0 < len(reading.texts) < 40
    assert sorted([*reading.texts, *reading.unread]) == numbers


def test_a_refused_key_ends_the_reading_early_without_an_error() -> None:
    client = SummaryClient({}, broken=True)
    numbers = [f"22{number:05d}" for number in range(300)]

    reading = _read(BillSummaries(), client, *numbers)

    assert reading.texts == {}
    assert len(reading.unread) == 300
    assert len(client.read) < 60


class _Shelf:
    def __init__(self, content: bytes | None = None) -> None:
        self.content = content

    def load(self, name: str) -> bytes | None:
        del name
        if self.content is None:
            raise OSError("store is unavailable")
        return self.content

    def save(self, name: str, content: bytes) -> None:
        raise OSError("store is unavailable")


@pytest.mark.parametrize("content", (None, b"not a gzip file"))
def test_the_answer_does_not_depend_on_the_store(content: bytes | None) -> None:
    client = SummaryClient({"2200001": TELEMEDICINE})

    assert _read(BillSummaries(_Shelf(content)), client, "2200001").texts == {
        "2200001": TELEMEDICINE
    }


def test_the_hosted_store_is_private_and_can_be_extended() -> None:
    stored: dict[str, bytes] = {}
    options: list[dict[str, Any]] = []

    class Blob:
        def get(self, path: str) -> bytes | None:
            return stored.get(path)

        def put(self, path: str, content: bytes, **kwargs: Any) -> None:
            stored[path] = content
            options.append(kwargs)

    client = SummaryClient({"2200001": TELEMEDICINE, "2200002": BACKGROUND})
    summaries = BillSummaries(BlobShelf("kbd/bill-summaries", client=Blob()))  # type: ignore[arg-type]
    _read(summaries, client, "2200001")
    _read(summaries, client, "2200001", "2200002")

    (path,) = stored
    assert path.startswith("kbd/bill-summaries/22/")
    assert len(json.loads(gzip.decompress(stored[path]))) == 2
    assert client.read == ["2200001", "2200002"]
    assert all(item["access"] == "private" and item["allow_overwrite"] for item in options)


def test_a_mention_in_the_background_is_not_the_subject() -> None:
    summaries = {"2200001": TELEMEDICINE, "2200002": BACKGROUND, "2200003": "", "2200004": "가"}

    assert bills_on_subject(summaries, "비대면진료 법안 전건") == {"2200001": 2}
    assert bills_on_subject(summaries, "원자력 법안 전건") == {}
    assert bills_on_subject(summaries, "법안 정리해줘") == {}


def test_the_leading_word_is_enough_when_hardly_any_bill_has_both() -> None:
    one = {"2200001": "이에 키오스크 설치 기준을 정하려는 것임."}
    both = {
        f"220001{number}": "이에 키오스크의 접근성을 높이려는 것임." for number in range(3)
    }

    assert bills_on_subject(one, "키오스크 접근성 법안") == {"2200001": 1}
    assert bills_on_subject({**one, "2200010": both["2200010"]}, "키오스크 접근성 법안") == {
        "2200010": 1,
        "2200001": 1,
    }
    assert bills_on_subject({**one, **both}, "키오스크 접근성 법안") == dict.fromkeys(both, 1)


def test_the_bills_on_synthetic_nicotine_are_the_bills_on_electronic_cigarettes() -> None:
    texts = {
        "2200001": "담배의 정의에 합성니코틴을 포함하여 규제하려는 것임.",
        "2200002": "담배소매인의 지정 기준을 정비하려는 것임.",
    }

    assert bills_on_subject(texts, "전자담배 규제 법안") == {"2200001": 1}


@pytest.mark.parametrize(
    ("summary", "purpose"),
    (
        (
            TELEMEDICINE,
            "비대면진료의 대상과 방법을 정하여 비대면진료를 제도화하려는 것임(안 제34조의2).",
        ),
        # "이에 맞추어" is not where the purpose begins.
        (
            "제안이유\n  현행 기준이 낮음. 따라서 비대면진료 기준도 이에 맞추어 조정하려는 것임.",
            "비대면진료 기준도 이에 맞추어 조정하려는 것임.",
        ),
        # Without such a sentence, the first one on the subject.
        (
            "제안이유\n  외국인환자가 늘고 있음. 한편 비대면 진료를 허용할 필요가 있음. 또한 기타.",
            "한편 비대면 진료를 허용할 필요가 있음",
        ),
        ("제안이유 및 주요내용\n 다른 이야기임.", "다른 이야기임."),
    ),
)
def test_the_purpose_is_the_sentence_that_says_what_the_bill_does(
    summary: str, purpose: str
) -> None:
    assert purpose_of(summary, "비대면진료 법안").rstrip(".") == purpose.rstrip(".")
    assert len(purpose_of(summary, "비대면진료 법안", limit=10)) <= 10


def _bill(number: str, name: str = "의료법 일부개정법률안", **fields: Any) -> dict[str, Any]:
    return {
        "BILL_ID": f"PRC_{number}",
        "BILL_NO": number,
        "BILL_NAME": name,
        "AGE": "22",
        "COMMITTEE": WELFARE,
        "PROPOSE_DT": "2025-03-21",
        **fields,
    }


MERGED = {"PROC_RESULT": "대안반영폐기", "CMT_PROC_DT": "2025-11-20", "PROC_DT": "2025-12-02"}


def _meeting(number: int, day: str, *agenda: str) -> dict[str, Any]:
    return {
        "CONFER_NUM": f"{number:06d}",
        "TITLE": "제22대 제429회 제2차 보건복지위원회 법안심사제1소위원회",
        "CLASS_NAME": "상임위원회",
        "DAE_NUM": "22",
        "COMM_NAME": f"{WELFARE} 법안심사제1소위원회",
        "CONF_DATE": day,
        "PDF_LINK_URL": f"https://record.assembly.go.kr/pdf.do?id={number}",
        "SUB_NAME": agenda[0],
        "agenda_text": "\n".join(agenda),
    }


def _collection(
    bills: list[dict[str, Any]], meetings: list[dict[str, Any]] | None = None
) -> MetadataCollection:
    return MetadataCollection(
        tuple(bills), tuple(meetings or ()), (), CollectionCoverage(*[0] * 12)
    )


def test_a_merged_version_is_recognised_by_its_title() -> None:
    assert (
        merged_title("56. 의료법 일부개정법률안(대안)(보건복지위원장 제출)(의안번호 2214616)")
        == "의료법 일부개정법률안"
    )
    assert merged_title("1. 의료법 일부개정법률안(김윤 의원 대표발의)(의안번호 2212915)") == ""


@pytest.mark.parametrize("put_together", (False, True))
def test_the_merged_version_is_found_in_the_plenary_that_passed_it(put_together: bool) -> None:
    bills = [_bill("2209209", **MERGED), _bill("2209941", **MERGED), _bill("2222686")]
    meeting = _meeting(1, "2025-12-02", "56. 의료법 일부개정법률안(대안)(의안번호 2214616)")
    del meeting["agenda_text"]
    # Putting the rows of one meeting together sets the bill number before each item.
    (row,) = distinct_minutes_rows((meeting,)) if put_together else (meeting,)

    assert agenda_matcher(bills)(row)
    assert merged_versions(bills, [row]) == {"2214616": ("2209209", "2209941")}
    assert merged_versions(bills, [{**row, "CONF_DATE": "2025-12-09"}]) == {}


def test_a_meeting_is_found_through_the_bill_on_its_agenda() -> None:
    on_agenda = agenda_matcher([_bill("2209209", **MERGED), _bill("2222686")])

    def found(day: str, agenda: str) -> tuple[str, ...]:
        return on_agenda(_meeting(1, day, "1. 간호법안(의안번호 2200009)", agenda))

    assert found("2025-08-19", "39. 의료법 일부개정법률안(의안번호 2209209)") == ("2209209",)
    assert found("2025-08-19", "39. 의료법 일부개정법률안(의안번호 2200010)") == ()
    # The committee's own version carries the bill to the plenary, and only until then.
    assert found("2025-12-02", "56. 의료법 일부개정법률안(대안)(의안번호 2214616)")
    assert found("2025-12-02", "56. 약사법 일부개정법률안(대안)(의안번호 2214617)") == ()
    assert found("2026-04-23", "56. 의료법 일부개정법률안(대안)(의안번호 2219999)") == ()


def test_only_untitled_bills_of_the_committee_in_charge_need_their_summary() -> None:
    bills = [
        _bill("2200001"),
        _bill("2200002", "약사법 일부개정법률안"),
        _bill("2200003", COMMITTEE="국방위원회"),
    ]

    def to_check(query: str) -> dict[str, tuple[str, ...]]:
        resolution = resolve_metadata_candidates(
            plan_research(query, as_of=AS_OF), _collection(bills)
        )
        return bills_to_check_by_summary(resolution, query)

    assert to_check("비대면진료 관련 법안 전건") == {WELFARE: ("2200002", "2200001")}
    # The title of a statute is the answer itself.
    assert to_check("채용절차의 공정화에 관한 법률 관련 법안 전건") == {}


def test_bills_found_by_summary_bring_their_meetings() -> None:
    query = "비대면진료 관련 법안과 논의 전건"
    meetings = [
        _meeting(1, "2025-08-19", "39. 의료법 일부개정법률안(의안번호 2200001)"),
        _meeting(2, "2025-08-20", "39. 의료법 일부개정법률안(의안번호 2200002)"),
    ]
    resolution = resolve_metadata_candidates(
        plan_research(query, as_of=AS_OF),
        _collection([_bill("2200001"), _bill("2200002"), _bill("2200003")], meetings),
    )
    assert not resolution.bills.accepted and not resolution.meetings.accepted

    recalled = accept_bills_by_summary(
        resolution, {"2200001": 2}, read={"2200001", "2200002"}, unread={"2200003"}
    )

    (bill,) = recalled.bills.accepted
    (meeting,) = recalled.meetings.accepted
    assert bill.match_reasons == ("summary_mentions:2",)
    assert meeting.candidate["PDF_LINK_URL"].endswith("id=1")
    assert selected_for_bills(meeting)
    reasons = {
        str(item.candidate["BILL_NO"]): item.rejection_reasons for item in recalled.bills.decisions
    }
    assert reasons["2200001"] == ()
    assert SUMMARY_ON_ANOTHER_SUBJECT in reasons["2200002"]
    assert SUMMARY_NOT_READ in reasons["2200003"]
    assert recalled.titles_by_bill_number() == {"2200001": "의료법 일부개정법률안"}


def test_exhaustive_research_reads_the_summaries_with_the_key_of_the_user() -> None:
    query = "비대면진료 관련 법안 전건 빠짐없이"
    plan = plan_research(query, as_of=AS_OF)
    resolution = resolve_metadata_candidates(plan, _collection([_bill("2200001")]))
    client = SummaryClient({"2200001": TELEMEDICINE})
    keys: list[str] = []
    engine = SimpleNamespace(
        bill_summaries=BillSummaries(),
        credentials=SimpleNamespace(
            reveal=lambda *_args, **_kwargs: SimpleNamespace(assembly_api_key="user-key")
        ),
        page_client_factory=lambda key: keys.append(key) or client,
    )
    gateway = SimpleNamespace(
        research_plan=plan, job=SimpleNamespace(id="research_1", query_fingerprint="f")
    )

    recalled = ResearchEngine._recall_from_summaries(
        engine,  # type: ignore[arg-type]
        gateway,  # type: ignore[arg-type]
        resolution,
        "capability",
    )

    assert [item.candidate["BILL_NO"] for item in recalled.bills.accepted] == ["2200001"]
    assert keys == ["user-key"]
    without_key = ResearchEngine._recall_from_summaries(
        engine,  # type: ignore[arg-type]
        gateway,  # type: ignore[arg-type]
        resolution,
        None,
    )
    assert without_key is resolution


def test_the_result_says_which_summaries_were_read() -> None:
    def levels(*reasons: str) -> dict[str, Any]:
        ledger = CoverageLedger(
            (EvidenceType.BILLS,),
            (EvidenceCoverage(EvidenceType.BILLS, None, 10, 5, gap_reasons=reasons),),
        )
        return public_coverage(ledger.to_dict())["levels"]

    found = levels(
        "bill_full_text_candidate_universe_not_scanned:20219",
        "bill_summary_on_another_subject:2000",
        "bill_summary_not_read:5",
    )

    assert found["bill_summaries"]["read_on_another_subject"] == 2000
    assert found["bill_summaries"]["not_read"] == 5
    assert not found["bill_summaries"]["complete"]
    assert found["documents_with_other_titles"]["not_opened"]["bills"] == 22219
    assert "bill_summaries" not in levels("bill_full_text_candidate_universe_not_scanned:9")


def test_an_agenda_item_belongs_to_the_bills_or_may_belong() -> None:
    bills = {"2209209": "의료법 일부개정법률안"}

    assert is_agenda_of("39. 의료법 일부개정법률안(의안번호 2209209)", bills) is True
    assert is_agenda_of("13. 의료법 일부개정법률안(대안)", bills) is True
    assert is_agenda_of("의사일정 제27항~제33항 의료법 일부개정법률안 7건", bills) is None
    assert is_agenda_of("40. 의료법 일부개정법률안(의안번호 2200010)", bills) is False
    assert is_agenda_of("31. 모자보건법 일부개정법률안 2건", bills) is False


def test_only_the_deliberation_of_the_bills_is_kept() -> None:
    joint = "의사일정 제27항~제33항 의료법 일부개정법률안 7건"
    agendas = [*["1. 간호법안"] * 2, *[joint] * 3, *["2. 모자보건법안"] * 2]
    texts = ["가", "나", "비대면진료 법안입니다.", "수용합니다.", "의견 없습니다.", "다", "라"]
    turns = tuple(
        Speech(
            id=f"m:speech-{number:04d}",
            meeting_id="m",
            sequence=number,
            speaker_id=None,
            speaker_name="김윤",
            speaker_role="위원",
            organization=None,
            text=text,
            agenda=agenda,
            previous_speech_id=None,
            next_speech_id=None,
            source_locator=f"p.{number}:0-10",
            source_hash="a" * 64,
            parser_version=PARSER_VERSION,
        )
        for number, (agenda, text) in enumerate(zip(agendas, texts, strict=True), start=1)
    )
    sitting = TranscriptEvidence("m", "https://record", "a" * 64, turns, (), (), 7, 70, 70)
    concepts = subject_concepts("비대면진료")

    def kept(bills: dict[str, str]) -> list[int]:
        return [turn.sequence for turn in keep_subject(sitting, concepts, bills).speeches]

    assert kept({"2209209": "의료법 일부개정법률안"}) == [2, 3, 4, 5]
    assert kept({}) == [2, 3, 4]
    silent = replace(sitting, speeches=tuple(replace(turn, text="다른 말") for turn in turns))
    assert keep_subject(silent, concepts, {"2209209": "의료법 일부개정법률안"}).speeches == ()


def _service(tmp_path, client: SummaryClient) -> LiveAssemblyServices:
    database = Database(tmp_path / "summaries.sqlite3")
    database.initialize()

    class NoMinutes:
        def fetch(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("minutes are outside this test")

    return LiveAssemblyServices(
        database,
        client=client,  # type: ignore[arg-type]
        fetcher=NoMinutes(),  # type: ignore[arg-type]
        bill_summaries=BillSummaries(FileSummaryShelf(tmp_path / "summaries")),
        now=lambda: AS_OF,
    )


def _committee_client(**options: Any) -> SummaryClient:
    return SummaryClient(
        {"2200001": TELEMEDICINE, "2200002": BACKGROUND, "2200003": BACKGROUND},
        bills=(_bill("2200003"), _bill("2200002"), _bill("2200001", **MERGED)),
        meetings=(
            _meeting(1, "2025-08-19", "39. 의료법 일부개정법률안(의안번호 2200001)"),
            _meeting(2, "2025-08-20", "39. 의료법 일부개정법률안(의안번호 2200002)"),
        ),
        **options,
    )


def test_a_question_finds_bills_whose_title_does_not_name_the_subject(tmp_path) -> None:
    client = _committee_client()
    service = _service(tmp_path, client)

    result = service.explore_issue("비대면진료 법안 논의 정리해줘", limit=5)
    digest = build_issue_digest(result, detail="standard", terms=("비대면진료",))

    (bill,) = digest["bills"]
    assert bill["bill_no"] == "2200001"
    assert bill["purpose"].startswith("비대면진료의 대상과 방법을")
    # Bills the committee has decided on are read first.
    assert client.read[0] == "2200001"
    assert result["live_refresh"]["bill_summaries"] == {
        "committees": [WELFARE],
        "considered": 3,
        "unread": 0,
        "titled": 0,
        "found": ["2200001"],
        "daily_limit": False,
    }
    assert any("3건의 제안이유를 모두 읽고 1건" in limit for limit in digest["limits"])
    assert service.last_refresh["temporal_scope"]["mode"] == "agenda_of_bills_by_summary"

    before = len(client.read)
    service.explore_issue("비대면진료 법안 논의 정리해줘", limit=5)
    assert len(client.read) == before


@pytest.mark.parametrize(
    "query",
    ("의료법 개정 논의", "2200002번 의안 논의", "2025년 국정감사에서 비대면진료 논의"),
)
def test_other_questions_do_not_read_summaries(tmp_path, query: str) -> None:
    client = _committee_client()

    _service(tmp_path, client).explore_issue(query, limit=5)

    assert client.read == []


def test_a_subject_without_a_known_committee_asks_for_one(tmp_path) -> None:
    client = _committee_client()
    service = _service(tmp_path, client)

    unknown = service.explore_issue("키오스크 접근성 법안 논의", limit=5)
    limits = build_issue_digest(unknown, detail="standard", terms=("키오스크",))["limits"]
    assert client.read == []
    assert any("제목에 주제어가 없는 법안은 찾지 못했습니다" in limit for limit in limits)

    service.explore_issue("키오스크 접근성 법안 논의", limit=5, committee=WELFARE)
    assert len(client.read) == 3


def test_the_committee_in_charge_is_read_first_when_nothing_matches(tmp_path) -> None:
    client = _committee_client()
    client.texts = {}
    service = _service(tmp_path, client)

    def searched() -> set[str]:
        sources = {
            DATASET_BY_SOURCE[MeetingSource.COMMITTEE]: "모든 위원회",
            DATASET_BY_SOURCE[MeetingSource.PLENARY]: "본회의",
        }
        names = {
            str(values.get("COMM_NAME", sources[name]))
            for name, values in client.calls
            if name in sources and "SUB_NAME" not in values
        }
        client.calls.clear()
        return names

    service.explore_issue("비대면진료 법안 논의 정리해줘", limit=5)
    assert searched() == {WELFARE}

    # A window that was asked for must be covered in full.
    service.explore_issue(
        "비대면진료 법안 논의 정리해줘", limit=5, date_from="2025-08-01", date_to="2025-08-31"
    )
    assert searched() == {"모든 위원회", "본회의"}


def test_a_question_is_answered_when_the_summaries_are_refused(tmp_path) -> None:
    result = _service(tmp_path, _committee_client(broken=True)).explore_issue(
        "비대면진료 법안 논의 정리해줘", limit=5
    )
    digest = build_issue_digest(result, detail="standard", terms=("비대면진료",))

    assert not digest.get("bills")
    # The number of requests a key may make in a day is up; trying again now would not help.
    assert any("제안이유 3건은 읽지 못했습니다. 내일" in limit for limit in digest["limits"])


def test_a_reading_goes_on_until_it_is_closed_and_keeps_what_it_read(tmp_path) -> None:
    numbers = [f"22{number:05d}" for number in range(30)]
    client = SummaryClient(dict.fromkeys(numbers, "가"))
    summaries = BillSummaries(FileSummaryShelf(tmp_path))

    def begin(**options: Any) -> Any:
        return summaries.begin(
            client,
            assembly_term=22,
            committee=WELFARE,
            bill_numbers=numbers,
            seconds=9.0,
            **options,
        )

    # Each question asks for a limited number on the key of its user.
    first = begin(most=10)
    assert len(first.so_far().texts) == 10
    assert len(first.close().unread) == 20
    assert len(client.read) == 10

    # What the earlier question read is there at once and is not counted again.
    second = begin(most=15)
    assert len(second.so_far(0.0).texts) >= 10
    second.so_far()
    assert len(second.close().texts) == 25
    assert len(set(client.read)) == len(client.read) == 25


def test_a_few_titled_bills_do_not_end_the_search(tmp_path) -> None:
    client = _committee_client()
    client.bills = (*client.bills, _bill("2200009", "비대면진료 지원에 관한 법률안"))
    client.texts["2200009"] = TELEMEDICINE
    service = _service(tmp_path, client)

    result = service.explore_issue("비대면진료 법안 논의 정리해줘", limit=5)
    digest = build_issue_digest(result, detail="standard", terms=("비대면진료",))

    # The bill that says so in its title comes first.
    assert [bill["bill_no"] for bill in digest["bills"]] == ["2200009", "2200001"]
    assert any("1건뿐이라" in limit and "1건을 더 찾" in limit for limit in digest["limits"])


def test_kept_summaries_show_which_committee_is_in_charge(tmp_path) -> None:
    client = _committee_client()
    client.texts["2200001"] = TELEMEDICINE.replace("비대면진료", "무지개다리")
    service = _service(tmp_path, client)
    question = "무지개다리 법안 논의 정리해줘"

    def committees() -> list[str]:
        result = service.explore_issue(question, limit=5)
        return result["live_refresh"]["bill_summaries"]["committees"]

    assert committees() == []
    service.explore_issue(question, limit=5, committee=WELFARE)
    asked = len(client.read)

    assert committees() == [WELFARE]
    assert len(client.read) == asked


def test_the_answer_says_what_became_of_the_merged_bill(tmp_path) -> None:
    client = _committee_client()
    plenary = {
        **_meeting(3, "2025-12-02", "56. 의료법 일부개정법률안(대안)(의안번호 2214616)"),
        "TITLE": "제22대 제429회 제14차 국회본회의",
        "CLASS_NAME": "국회본회의",
        "COMM_NAME": "",
    }
    del plenary["agenda_text"]
    client.meetings = (*client.meetings, plenary)
    client.statuses = (
        {
            "BILL_NO": "2214616",
            "BILL_NM": "의료법 일부개정법률안(대안)(보건복지위원장)",
            "COMMITTEE_NM": WELFARE,
            "PROC_RESULT_CD": "원안가결",
            "YES_TCNT": 226,
            "NO_TCNT": 4,
            "BLANK_TCNT": None,
            "COMMITTEE_PROC_DT": "2025-11-20",
            "RGS_PROC_DT": "2025-12-02",
            "ANNOUNCE_DT": None,
        },
    )

    result = _service(tmp_path, client).explore_issue("비대면진료 법안 논의 정리해줘", limit=5)
    digest = build_issue_digest(result, detail="standard", terms=("비대면진료",))

    assert digest["decisions"] == [
        {
            "date": "2025-11-20",
            "bill_no": "2214616",
            "event": "보건복지위원회 의결: 의료법 일부개정법률안(대안) "
            "(합쳐진 법안 중 2200001 확인)",
        },
        {
            "date": "2025-12-02",
            "bill_no": "2214616",
            "event": "본회의 원안가결: 의료법 일부개정법률안(대안) (찬성 226, 반대 4)",
        },
    ]
