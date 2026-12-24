"""Regression cover for topic words, exact bill numbers and agenda-title retrieval."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from kasm.adapters.korea.bills import BILL_DATASET, ingest_bill_rows
from kasm.adapters.korea.client import ApiPage
from kasm.adapters.korea.sources import DATASET_BY_SOURCE, MeetingSource
from kasm.app import LocalServices, _subject_terms, infer_issue_committee
from kasm.core.answer_brief import build_answer_brief
from kasm.core.models import Bill
from kasm.live import (
    LiveAssemblyServices,
    _agenda_focus,
    _agenda_terms,
    _bill_queries,
    _research_pagination,
    _unmatched_subject_terms,
)
from kasm.research.proposers import ProposerQueryScope, extract_proposer_query_scope
from kasm.search.lexical import fts_match_expression
from kasm.storage.database import Database
from kasm.storage.repositories import BillRepository

COMMITTEE = DATASET_BY_SOURCE[MeetingSource.COMMITTEE]
PLENARY = DATASET_BY_SOURCE[MeetingSource.PLENARY]


@pytest.mark.parametrize(
    "query",
    (
        "2026년에 발의된 인공지능 관련 중요 법안",
        "최근 발의된 전세사기 법안",
        "올해 대표발의된 법안",
        "이번에 발의된 법안",
        "지금까지 발의된 법안",
        "국회에서 발의된 법안",
        "조례안을 발의한 경우",
        "주민 발의 제도",
        "누가 발의했어?",
        "더불어민주당 의원이 발의한 법안",
        "국민의힘 의원이 대표발의한 법안",
        "초선 의원이 발의한 법안",
        "민주당 소속 의원이 발의한 법안",
    ),
)
def test_words_before_a_proposal_verb_are_not_taken_for_a_member(query: str) -> None:
    assert extract_proposer_query_scope(query) == ProposerQueryScope()


@pytest.mark.parametrize("name", ("김윤", "박정", "최민희", "이정민", "한가을"))
def test_member_names_still_filter_without_the_member_title(name: str) -> None:
    assert extract_proposer_query_scope(f"{name}이 발의한 법안").proposer_names == (name,)
    assert extract_proposer_query_scope(f"{name} 의원이 발의한 법안").proposer_names == (name,)


def test_question_and_procedure_words_are_not_searched_as_bill_titles() -> None:
    assert _bill_queries("2219564번 의안의 최신 처리상태와 회의록 찾아줘") == [
        "2219564번 의안의 최신 처리상태와 회의록 찾아줘"
    ]
    assert _bill_queries(
        "플랫폼 노동 규제 법안이 어디까지 왔고 쟁점은 무엇이야?"
    ) == ["플랫폼 노동", "플랫폼 종사자", "플랫폼", "노동"]
    assert _bill_queries("드론·배송 법안") == ["드론", "배송"]
    assert _bill_queries("전세사기 피해자와 전문가 의견")[-3:] == ["피해자", "전문가", "전문"]
    assert _bill_queries("정리해고 요건을 정리해줘") == ["정리해고", "요건"]


def test_agenda_terms_prefer_bill_numbers_and_drop_contained_phrases() -> None:
    assert _agenda_terms("2219564번 의안의 회의록") == ["2219564"]
    assert _agenda_terms("2026년 발의된 인공지능 관련 법안") == ["인공지능", "AI"]


def test_speech_search_uses_the_subject_and_not_the_request_wording() -> None:
    assert _subject_terms("2026년에 발의된 인공지능 관련 중요 법안 5개 정도 요약해줘", []) == [
        "인공지능"
    ]
    bill = {"bill_no": "2219564", "name": "형사소송법 일부개정법률안"}
    assert _subject_terms("2219564번 의안의 회의록", [bill]) == ["형사소송법", "2219564"]


def test_deliberating_meetings_outrank_long_agendas_that_only_list_the_topic() -> None:
    listed = {"COMM_NAME": "법제사법위원회", "agenda_text": "136. 인공지능 활용 촉진법"}
    debated = {
        "COMM_NAME": "산업통상자원중소벤처기업위원회 산업통상자원소위원회",
        "agenda_text": "23. 인공지능 촉진법\n24. 인공지능 진흥법\n25. 무관한 법",
    }
    hearing = {"COMM_NAME": "국방위원회", "agenda_text": "3. 국방인공지능법안에 대한 공청회"}

    ranked = [_agenda_focus(row, ["인공지능"]) for row in (listed, hearing, debated)]

    assert ranked == sorted(ranked)
    assert len(set(ranked)) == 3


def _bill(bill_no: str, name: str) -> dict[str, str]:
    return {
        "BILL_ID": f"PRC_{bill_no}",
        "BILL_NO": bill_no,
        "BILL_NAME": name,
        "AGE": "22",
        "PROPOSE_DT": "2026-06-26",
        "COMMITTEE": "법제사법위원회",
    }


def test_bill_number_inside_a_sentence_reaches_the_selected_bills(tmp_path) -> None:
    database = Database(tmp_path / "exact.sqlite3")
    database.initialize()
    ingest_bill_rows(
        database,
        [_bill("2219564", "형사소송법 일부개정법률안"), _bill("2215635", "의안 처리상태 공개법안")],
        source_hash="fixture",
    )

    result = LocalServices(database).explore_issue(
        "2219564번 의안의 최신 처리상태와 회의록 찾아줘", 5
    )

    assert [bill["bill_no"] for bill in result["bills"]] == ["2219564"]


@pytest.mark.parametrize("name", ("교육위원회", "환경노동위원회", "기후에너지환경노동위원회"))
def test_a_committee_written_by_name_is_recognised(name: str) -> None:
    assert infer_issue_committee(f"{name} 고교학점제 논의") == name


def test_committee_names_scope_the_search_without_becoming_its_subject() -> None:
    query = "교육위원회 고교학점제 문제에 대한 국회 논의"
    assert _subject_terms(query, []) == ["고교학점제"]
    assert _agenda_terms(query) == ["고교학점제"]


def test_a_subject_word_without_evidence_is_disclosed() -> None:
    query = "의대 정원 증원에 대한 정부 답변"
    garden = {"bills": [{"name": "수목원·정원의 조성 및 진흥에 관한 법률"}], "speeches": []}
    covered = {"bills": [], "speeches": [{"text": "의대 정원을 논의하겠습니다."}]}

    assert _unmatched_subject_terms(query, garden) == ["의대"]
    assert _unmatched_subject_terms(query, covered) == []

    refresh = {"unmatched_subject_terms": ["의대"]}
    brief = build_answer_brief({"query": query, "live_refresh": refresh})
    disclosed = [gap for gap in brief["gaps"] if gap["kind"] == "subject_term_unmatched"]
    assert disclosed[0]["terms"] == ["의대"]


def test_a_policy_action_never_replaces_the_subject(tmp_path) -> None:
    database = Database(tmp_path / "action.sqlite3")
    database.initialize()
    taxes = [_bill(f"22100{n:02d}", "상속세 및 증여세법 일부개정법률안") for n in range(12)]
    ingest_bill_rows(
        database,
        [*taxes, _bill("2230009", "지방행정체제 개편 특별법안")],
        source_hash="fixture",
    )

    result = LocalServices(database).explore_issue("최근 발의된 상속세 개편 법안", 13)

    assert _bill_queries("최근 발의된 상속세 개편 법안") == ["상속세"]
    assert {bill["name"] for bill in result["bills"]} == {"상속세 및 증여세법 일부개정법률안"}
    assert _subject_terms("고교학점제 문제에 대한 국회 논의", []) == ["고교학점제"]


def test_a_rare_topic_word_outranks_two_common_words(tmp_path) -> None:
    database = Database(tmp_path / "rank.sqlite3")
    database.initialize()
    common = [_bill(f"22100{n:02d}", f"산업{n} 규제 특례법안") for n in range(20)]
    firms = [_bill(f"22200{n:02d}", f"중소{n} 기업 육성법안") for n in range(20)]
    ingest_bill_rows(
        database,
        [
            *common,
            *firms,
            _bill("2230001", "의약품 기업 규제 지원법안"),
            _bill("2230002", "드론 규제 법안"),
        ],
        source_hash="fixture",
    )

    result = LocalServices(database).explore_issue("드론 규제가 기업에 미치는 쟁점", 2)

    assert [bill["bill_no"] for bill in result["bills"]] == ["2230002", "2230001"]


@pytest.mark.parametrize("title", ("전세사기피해자 지원 특별법안", "대규모전세사기 방지법안"))
def test_compound_bill_titles_are_found_by_their_topic_word(tmp_path, title: str) -> None:
    database = Database(tmp_path / "compound.sqlite3")
    database.initialize()
    ingest_bill_rows(database, [_bill("2230003", title)], source_hash="fixture")

    found = LocalServices(database).search_bills("전세사기 법안", assembly_term=22)

    assert [bill["bill_no"] for bill in found] == ["2230003"]


def test_search_expression_matches_korean_words_with_endings() -> None:
    assert fts_match_expression(["노동", "AI", "법"]) == '"노동"* OR "AI" OR "법"'


def test_minutes_agenda_never_overwrites_official_bill_metadata(tmp_path) -> None:
    database = Database(tmp_path / "bootstrap.sqlite3")
    database.initialize()
    ingest_bill_rows(database, [_bill("2219564", "형사소송법 일부개정법률안")], source_hash="api")
    sparse = Bill(
        id="kna:bill:2219564",
        bill_no="2219564",
        name="형사소송법",
        assembly_term=22,
        proposer=None,
        committee=None,
        proposed_at=None,
        process_result=None,
        processed_at=None,
        official_url="https://record.assembly.go.kr/assembly/viewer/minutes/download/pdf.do?id=1",
        source_hash="pdf",
        retrieved_at=datetime(2026, 12, 24, tzinfo=UTC),
    )

    BillRepository(database).save_if_absent(sparse)

    stored = LocalServices(database).get_bill_status("2219564")
    assert stored is not None
    assert stored["name"] == "형사소송법 일부개정법률안"
    assert stored["proposed_at"] == "2026-06-26"


class TopicClient:
    api_key = "fixture-key"

    def __init__(self, *, bills: dict[str, int], agenda: dict[str, list[dict[str, Any]]]) -> None:
        self.bills = bills
        self.agenda = agenda
        self.calls: list[tuple[str, dict[str, Any], int]] = []

    def fetch_page(
        self,
        dataset: str,
        *,
        page: int = 1,
        page_size: int = 100,
        parameters: dict[str, str | int] | None = None,
        refresh: bool = False,
    ) -> ApiPage:
        del refresh
        values = dict(parameters or {})
        self.calls.append((dataset, values, page_size))
        rows: list[dict[str, Any]] = []
        total = 0
        if dataset == BILL_DATASET:
            term = str(values["BILL_NAME"])
            total = self.bills.get(term, 0)
            start = 2200000 + 1000 * list(self.bills).index(term) if total else 0
            rows = [_bill(str(start + n), f"{term} 법안 {n}") for n in range(min(total, page_size))]
        elif dataset in {COMMITTEE, PLENARY}:
            term = str(values.get("SUB_NAME", "*"))
            rows = self.agenda.get(term, []) if dataset == COMMITTEE else []
            total = len(rows)
        return ApiPage(dataset, page, page_size, total, tuple(rows), "https://fixture", dataset)


def _service(tmp_path, client: TopicClient) -> LiveAssemblyServices:
    database = Database(tmp_path / "topic.sqlite3")
    database.initialize()

    class CountingFetcher:
        def fetch(self, *_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("minutes are outside this test")

    return LiveAssemblyServices(
        database,
        client=client,  # type: ignore[arg-type]
        fetcher=CountingFetcher(),  # type: ignore[arg-type]
        now=lambda: datetime(2026, 12, 24, tzinfo=UTC),
    )


def _bill_names(client: TopicClient) -> list[str]:
    return [str(call[1]["BILL_NAME"]) for call in client.calls if call[0] == BILL_DATASET]


def test_broad_literal_is_paged_only_when_no_narrower_term_found_bills(tmp_path) -> None:
    client = TopicClient(bills={"드론": 3, "산업": 900}, agenda={})
    service = _service(tmp_path, client)

    rows = service._refresh_bills(query="드론 산업", assembly_term=22, include_documents=False)

    assert len(rows) == 103
    assert _bill_names(client) == ["드론", "산업"]
    assert service._broad_bill_terms == ["산업"]
    assert _agenda_terms("드론 산업", service._broad_bill_terms) == ["드론"]

    only_broad = TopicClient(bills={"산업": 900}, agenda={})
    recovered = _service(tmp_path, only_broad)._refresh_bills(
        query="산업", assembly_term=22, include_documents=False
    )
    assert len(recovered) == 900
    assert _agenda_terms("산업", []) == ["산업"]


def _meeting(conf_id: str, title: str, day: str) -> dict[str, str]:
    return {
        "CONFER_NUM": conf_id,
        "CONF_ID": conf_id,
        "TITLE": "제430회 과학기술정보방송통신위원회",
        "CLASS_NAME": "상임위원회",
        "DAE_NUM": "22",
        "COMM_NAME": "과학기술정보방송통신위원회",
        "CONF_DATE": day,
        "SUB_NAME": title,
        "PDF_LINK_URL": (
            f"https://record.assembly.go.kr/assembly/viewer/minutes/download/pdf.do?id={conf_id}"
        ),
    }


def _refresh(service: LiveAssemblyServices, query: str) -> dict[str, Any]:
    service._refresh_meetings(
        query=query,
        committee=None,
        months=[f"2026-{month:02d}" for month in range(1, 13)],
        assembly_term=22,
        ingest_minutes=True,
        temporal_scope={"mode": "explicit", "explicit": True},
    )
    return service.last_refresh


def test_agenda_title_search_replaces_the_full_year_scan(tmp_path) -> None:
    client = TopicClient(
        bills={},
        agenda={
            "인공지능": [_meeting("1", "1. 인공지능 산업 법안", "2026-11-02")],
            "*": [_meeting("9", "1. 무관한 안건", "2026-12-01")],
        },
    )
    refresh = _refresh(_service(tmp_path, client), "2026년 발의된 인공지능 관련 법안")

    scans = [call for call in client.calls if call[0] in {COMMITTEE, PLENARY}]
    assert all("SUB_NAME" in call[1] for call in scans)
    assert refresh["meeting_candidates"] == 1
    assert refresh["temporal_scope"]["candidate_basis"] == "agenda_title_topic"


def test_agenda_title_selection_never_claims_a_complete_scope(tmp_path) -> None:
    client = TopicClient(
        bills={}, agenda={"인공지능": [_meeting("1", "1. 인공지능 산업 법안", "2026-11-02")]}
    )
    refresh = _refresh(_service(tmp_path, client), "2026년 발의된 인공지능 관련 법안")
    refresh = {**refresh, "minutes_failures": 0, "has_more": False}

    pagination = _research_pagination(refresh)

    assert pagination["window_complete"] is True
    assert pagination["overall_complete"] is False
    assert pagination["candidate_inventory_complete"] is False
    assert pagination["completion_scope"] == "agenda_title_matches"


def test_full_scan_remains_the_fallback_without_a_matching_agenda(tmp_path) -> None:
    client = TopicClient(
        bills={}, agenda={"*": [_meeting("9", "1. 현안보고", "2026-12-01")]}
    )
    refresh = _refresh(_service(tmp_path, client), "딥페이크 관련 논의")

    assert refresh["meeting_candidates"] == 1
    assert "candidate_basis" not in refresh["temporal_scope"]
