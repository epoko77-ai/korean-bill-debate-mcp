from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

import kasm.research.resolver as resolver_module
from kasm.research.collector import CollectionCoverage, MetadataCollection
from kasm.research.planner import plan_research
from kasm.research.resolver import (
    ExactBillNotFoundError,
    resolve_metadata_candidates,
)

AS_OF = datetime(2026, 7, 13, 12, tzinfo=UTC)


def collection(
    *,
    bills: list[dict[str, Any]] | None = None,
    meetings: list[dict[str, Any]] | None = None,
) -> MetadataCollection:
    bill_rows = bills or []
    meeting_rows = meetings or []
    coverage = CollectionCoverage(
        partitions_expected=0,
        partitions_complete=0,
        source_rows_expected=len(bill_rows) + len(meeting_rows),
        source_rows_fetched=len(bill_rows) + len(meeting_rows),
        bill_source_rows=len(bill_rows),
        bill_unique_records=len(bill_rows),
        bill_duplicate_rows=0,
        bill_rejected_rows=0,
        meeting_source_rows=len(meeting_rows),
        meeting_unique_pdfs=len(meeting_rows),
        meeting_rows_merged=0,
        meeting_rejected_rows=0,
    )
    return MetadataCollection(
        bills=tuple(bill_rows),
        meetings=tuple(meeting_rows),
        partitions=(),
        coverage=coverage,
    )


def test_explicit_missing_bill_number_fails_closed_before_substitution() -> None:
    plan = plan_research("2219564번 의안 원문과 회의록", as_of=AS_OF)
    metadata = collection(
        bills=[
            {
                "BILL_NO": "2219565",
                "BILL_NAME": "형사소송법 일부개정법률안",
            }
        ]
    )

    with pytest.raises(ExactBillNotFoundError) as raised:
        resolve_metadata_candidates(plan, metadata)

    assert raised.value.missing_bill_numbers == ("2219564",)
    assert "2219564" in str(raised.value)


def test_exact_identifier_meeting_expansion_rejects_same_title_wrong_bill() -> None:
    plan = plan_research("2219564번 의안 원문과 회의록", as_of=AS_OF)
    metadata = collection(
        bills=[
            {
                "BILL_NO": "2219564",
                "BILL_NAME": "형사소송법 일부개정법률안",
            }
        ],
        meetings=[
            {
                "PDF_LINK_URL": "https://record.assembly.go.kr/exact.pdf",
                "agenda_items": [
                    {
                        "bill_no": "2219564",
                        "title": "형사소송법 일부개정법률안",
                    }
                ],
                "agenda_text": "2219564 형사소송법 일부개정법률안",
            },
            {
                "PDF_LINK_URL": "https://record.assembly.go.kr/wrong.pdf",
                "agenda_items": [
                    {
                        "bill_no": "2219614",
                        "title": "형사소송법 일부개정법률안",
                    }
                ],
                "agenda_text": "2219614 형사소송법 일부개정법률안",
            },
        ],
    )

    resolved = resolve_metadata_candidates(plan, metadata)

    assert [item.candidate_id for item in resolved.meetings.accepted] == [
        "meeting:https://record.assembly.go.kr/exact.pdf"
    ]
    wrong = next(
        item
        for item in resolved.meetings.decisions
        if item.candidate_id == "meeting:https://record.assembly.go.kr/wrong.pdf"
    )
    assert wrong.rejection_reasons == ("bill_no_mismatch",)


def test_resolves_all_agendas_and_rejects_maritime_false_positive() -> None:
    plan = plan_research("보완수사권 관련 법안과 회의록", as_of=AS_OF)
    metadata = collection(
        bills=[
            {
                "BILL_NO": "2219564",
                "BILL_NAME": "형사소송법 일부개정법률안",
                "summary": "검사의 보완수사권을 정비한다.",
            },
            {
                "BILL_NO": "2217000",
                "BILL_NAME": "해양사고의 조사 및 심판에 관한 법률 일부개정법률안",
                "summary": "해양사고 조사 권한을 보완한다.",
            },
        ],
        meetings=[
            {
                "PDF_LINK_URL": "https://record.assembly.go.kr/related.pdf",
                "SUB_NAME": "해양사고 조사 제도 정비",
                "agenda_items": [
                    {"bill_no": "2217000", "title": "해양사고 조사법 개정안"},
                    {
                        "bill_no": "2219564",
                        "title": "형사소송법상 보완수사요구권 정비",
                    },
                ],
                "agenda_text": (
                    "2217000 해양사고 조사법 개정안\n"
                    "2219564 형사소송법상 보완수사요구권 정비"
                ),
            },
            {
                "PDF_LINK_URL": "https://record.assembly.go.kr/exact.pdf",
                "agenda_items": [
                    {"bill_no": "2219564", "title": "보완수사권 정비 안건"}
                ],
                "agenda_text": "2219564 보완수사권 정비 안건",
            },
        ],
    )

    resolved = resolve_metadata_candidates(plan, metadata)

    assert resolved.bills.total_candidates == 2
    assert resolved.bills.accepted_count == 1
    assert resolved.bills.rejected_count == 1
    assert resolved.bills.rejection_reason_counts == (("below_minimum_score", 1),)
    assert [item.candidate_id for item in resolved.bills.accepted] == ["bill:2219564"]
    maritime = next(
        item for item in resolved.bills.decisions if item.candidate_id == "bill:2217000"
    )
    assert maritime.accepted is False
    assert maritime.score == 0

    assert resolved.meetings.total_candidates == 2
    assert resolved.meetings.accepted_count == 2
    assert [item.candidate_id for item in resolved.meetings.accepted] == [
        "meeting:https://record.assembly.go.kr/exact.pdf",
        "meeting:https://record.assembly.go.kr/related.pdf",
    ]
    related = resolved.meetings.accepted[1]
    assert related.match_reasons == (
        "related_statute:형사소송법@agenda",
        "related_issue:보완수사요구권@agenda",
    )
    assert related.score < resolved.meetings.accepted[0].score
    assert "related_concept:보완수사권→보완수사요구권" in (
        resolved.criteria.expansion_reasons
    )


def test_recent_ai_resolves_every_relevant_candidate_without_top_n_truncation() -> None:
    plan = plan_research("최근 AI 입법", as_of=AS_OF)
    relevant = [
        {
            "BILL_NO": f"{2200000 + number:07d}",
            "BILL_NAME": f"인공지능 산업 진흥 제{number}호 법안",
            "PROPOSE_DT": "2026-06-01",
        }
        for number in range(100)
    ]
    irrelevant = [
        {
            "BILL_NO": f"{2210000 + number:07d}",
            "BILL_NAME": f"해양사고 조사 제{number}호 법안",
            "PROPOSE_DT": "2026-06-01",
        }
        for number in range(3)
    ]

    forward = resolve_metadata_candidates(
        plan, collection(bills=[*irrelevant, *relevant])
    )
    reverse = resolve_metadata_candidates(
        plan, collection(bills=list(reversed([*irrelevant, *relevant])))
    )

    assert forward.bills.total_candidates == 103
    assert forward.bills.accepted_count == 100
    assert forward.bills.rejected_count == 3
    assert len(forward.bills.accepted) == 100
    assert [item.candidate_id for item in forward.bills.accepted] == [
        item.candidate_id for item in reverse.bills.accepted
    ]
    assert forward.bills.to_dict() == reverse.bills.to_dict()
    assert forward.bills.rejection_reason_counts == (("below_minimum_score", 3),)


def test_resolver_evaluates_each_candidate_exactly_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = plan_research("최근 AI 입법", as_of=AS_OF)
    metadata = collection(
        bills=[
            {
                "BILL_NO": f"{2210000 + number:07d}",
                "BILL_NAME": (
                    "인공지능 안전법안" if number == 1 else "민법 일부개정법률안"
                ),
            }
            for number in range(1, 4)
        ]
    )
    original = resolver_module.evaluate_candidate
    calls = 0

    def counted(candidate, criteria):
        nonlocal calls
        calls += 1
        return original(candidate, criteria)

    monkeypatch.setattr(resolver_module, "evaluate_candidate", counted)

    resolved = resolve_metadata_candidates(plan, metadata)

    assert resolved.bills.total_candidates == 3
    assert calls == 3


def test_threshold_rejections_preserve_partial_match_reason_and_score() -> None:
    plan = plan_research("보완수사권 관련 법안", as_of=AS_OF)
    metadata = collection(
        bills=[
            {
                "BILL_NO": "2218000",
                "BILL_NAME": "수사제도 일부개정법률안",
                # A related term in body text scores 5, below the default threshold 10.
                "summary": "보완수사요구권을 정비한다.",
            }
        ]
    )

    resolved = resolve_metadata_candidates(plan, metadata)
    decision = resolved.bills.decisions[0]

    assert decision.accepted is False
    assert decision.score == 5
    assert decision.match_reasons == ("related_issue:보완수사요구권@body",)
    assert decision.rejection_reasons == ("below_minimum_score",)
    assert resolved.bills.rejection_reason_counts == (("below_minimum_score", 1),)


def test_a_full_statute_title_selects_that_law_only() -> None:
    names = {
        "2213407": "채용절차의 공정화에 관한 법률 일부개정법률안",
        "2203724": "하도급거래 공정화에 관한 법률 일부개정법률안",
        "2210000": "공공기관의 운영에 관한 법률 일부개정법률안",
    }
    bills = [
        {"BILL_NO": number, "BILL_NAME": name, "PROPOSE_DT": "2025-10-01"}
        for number, name in names.items()
    ]
    plan = plan_research("22대 국회의 채용절차의 공정화에 관한 법률 전수조사", as_of=AS_OF)

    resolved = resolve_metadata_candidates(plan, collection(bills=bills))

    assert [item.candidate_id for item in resolved.bills.accepted] == ["bill:2213407"]


@pytest.mark.parametrize(
    ("query", "accepted"), (("종부세 완화 전수조사", 1), ("규제 완화 전수조사", 2))
)
def test_an_action_word_selects_alone_only_when_no_subject_is_named(
    query: str, accepted: int
) -> None:
    bills = [
        {"BILL_NO": "2200001", "BILL_NAME": "종합부동산세법 일부개정법률안"},
        {"BILL_NO": "2200002", "BILL_NAME": "소상공인 규제 완화에 관한 특별법안"},
        {"BILL_NO": "2200003", "BILL_NAME": "행정규제 완화 기본법안"},
    ]

    resolved = resolve_metadata_candidates(
        plan_research(query, as_of=AS_OF), collection(bills=bills)
    )

    assert resolved.bills.accepted_count == accepted


def test_resolution_payload_preserves_every_decision_and_accounting() -> None:
    plan = plan_research("최근 AI 입법", as_of=AS_OF)
    metadata = collection(
        bills=[
            {
                "BILL_NO": "2210001",
                "BILL_NAME": "인공지능 안전법안",
                "PROPOSE_DT": "2026-07-01",
            },
            {
                "BILL_NO": "2210002",
                "BILL_NAME": "민법 일부개정법률안",
                "PROPOSE_DT": "2026-07-01",
            },
        ]
    )

    payload = resolve_metadata_candidates(plan, metadata).to_dict()

    assert payload["bills"]["total_candidates"] == 2
    assert payload["bills"]["accepted_count"] == 1
    assert payload["bills"]["rejected_count"] == 1
    assert len(payload["bills"]["decisions"]) == 2
    assert payload["bills"]["accepted_candidate_ids"] == ["bill:2210001"]
    assert payload["criteria"]["minimum_score"] == 10
    assert payload["criteria"]["expansion_reasons"]


def test_recent_meeting_uses_official_conf_date_without_mutating_metadata() -> None:
    plan = plan_research("최근 AI 입법 회의록", as_of=AS_OF)
    meeting = {
        "PDF_LINK_URL": "https://record.assembly.go.kr/ai.pdf",
        "CONF_DATE": "2026-06-02",
        "agenda_items": [{"bill_no": "2219000", "title": "인공지능 안전법안"}],
        "agenda_text": "2219000 인공지능 안전법안",
    }

    resolved = resolve_metadata_candidates(plan, collection(meetings=[meeting]))

    assert resolved.meetings.accepted_count == 1
    assert resolved.meetings.accepted[0].match_reasons == (
        "date_in_range:2026-06-02",
        "issue:인공지능@agenda",
    )
    assert "date" not in resolved.meetings.accepted[0].candidate


def test_proposer_scope_links_meetings_only_through_selected_exact_bill_numbers() -> None:
    plan = plan_research(
        "김남근 의원이 대표발의한 인공지능 법안과 회의록",
        as_of=AS_OF,
    )
    metadata = collection(
        bills=[
            {
                "BILL_NO": "2219951",
                "BILL_NAME": "인공지능 안전법안",
                "RST_PROPOSER": "김남근",
                "PUBL_PROPOSER": "김윤,박정",
            },
            {
                "BILL_NO": "2219952",
                "BILL_NAME": "인공지능 산업법안",
                "RST_PROPOSER": "김준환",
                "PUBL_PROPOSER": "김원이,김남근",
            },
        ],
        meetings=[
            {
                "PDF_LINK_URL": "https://record.assembly.go.kr/selected.pdf",
                "agenda_items": [
                    {"bill_no": "2219951", "title": "인공지능 안전법안"}
                ],
                "agenda_text": "2219951 인공지능 안전법안",
            },
            {
                "PDF_LINK_URL": "https://record.assembly.go.kr/unrelated.pdf",
                "agenda_items": [
                    {"bill_no": "2219952", "title": "인공지능 산업법안"}
                ],
                "agenda_text": "2219952 인공지능 산업법안",
            },
        ],
    )

    resolved = resolve_metadata_candidates(plan, metadata)

    assert [item.candidate_id for item in resolved.bills.accepted] == [
        "bill:2219951"
    ]
    assert [item.candidate_id for item in resolved.meetings.accepted] == [
        "meeting:https://record.assembly.go.kr/selected.pdf"
    ]
    unrelated = next(
        item
        for item in resolved.meetings.decisions
        if item.candidate_id.endswith("unrelated.pdf")
    )
    assert unrelated.rejection_reasons == ("bill_no_mismatch",)
    assert resolved.criteria.representative_proposer_names == ("김남근",)


def test_proposer_only_scope_discovers_bills_and_their_exact_agendas() -> None:
    plan = plan_research("김윤 의원이 공동발의한 법안", as_of=AS_OF)
    metadata = collection(
        bills=[
            {
                "BILL_NO": "2219951",
                "BILL_NAME": "지역산업 지원법안",
                "RST_PROPOSER": "김남근",
                "PUBL_PROPOSER": "김윤,박정",
            }
        ],
        meetings=[
            {
                "PDF_LINK_URL": "https://record.assembly.go.kr/co.pdf",
                "agenda_items": [
                    {"bill_no": "2219951", "title": "지역산업 지원법안"}
                ],
                "agenda_text": "2219951 지역산업 지원법안",
            }
        ],
    )

    resolved = resolve_metadata_candidates(plan, metadata)

    assert resolved.bills.accepted_count == 1
    assert resolved.meetings.accepted_count == 1
    assert resolved.meetings.accepted[0].match_reasons == (
        "bill_no_exact:2219951",
    )


def test_no_matching_proposer_bill_rejects_all_topic_similar_meetings() -> None:
    plan = plan_research(
        "김남근 의원이 대표발의한 인공지능 법안과 회의록",
        as_of=AS_OF,
    )
    metadata = collection(
        bills=[
            {
                "BILL_NO": "2219952",
                "BILL_NAME": "인공지능 산업법안",
                "RST_PROPOSER": "김준환",
            }
        ],
        meetings=[
            {
                "PDF_LINK_URL": "https://record.assembly.go.kr/topic.pdf",
                "agenda_items": [
                    {"bill_no": "2219952", "title": "인공지능 산업법안"}
                ],
                "agenda_text": "2219952 인공지능 산업법안",
            }
        ],
    )

    resolved = resolve_metadata_candidates(plan, metadata)

    assert resolved.bills.accepted_count == 0
    assert resolved.meetings.accepted_count == 0
    assert resolved.meetings.decisions[0].rejection_reasons == (
        "no_selected_proposer_bill",
    )
