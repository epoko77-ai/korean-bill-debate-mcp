"""Exhaustive research: what counts as on the subject, and what the result says about itself."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest

from kasm.adapters.korea.bills import official_stages
from kasm.adapters.korea.parser import PARSER_VERSION
from kasm.core.models import Speech, SpeechRelation
from kasm.research.collector import CollectionCoverage, MetadataCollection
from kasm.research.contracts import CoverageLedger, EvidenceCoverage, EvidenceType
from kasm.research.coverage_view import public_coverage
from kasm.research.engine import _strict_filter
from kasm.research.finalizer import _pages_on_subject
from kasm.research.planner import plan_research
from kasm.research.resolver import resolve_metadata_candidates
from kasm.research.subject import keep_subject, mentions, subject_concepts
from kasm.research.transcript_evidence import TranscriptEvidence

AS_OF = datetime(2026, 12, 24, tzinfo=UTC)
STAGES = {
    "COMMITTEE_DT": "2024-06-12",
    "CMT_PRESENT_DT": "2024-09-09",
    "CMT_PROC_DT": None,
    "CMT_PROC_RESULT_CD": None,
    "LAW_SUBMIT_DT": None,
    "LAW_PRESENT_DT": None,
    "LAW_PROC_DT": None,
    "LAW_PROC_RESULT_CD": None,
    "PROC_DT": None,
    "PROC_RESULT": None,
}


def collection(
    *, bills: list[dict[str, Any]] | None = None, meetings: list[dict[str, Any]] | None = None
) -> MetadataCollection:
    return MetadataCollection(
        tuple(bills or ()), tuple(meetings or ()), (), CollectionCoverage(*[0] * 12)
    )


def test_the_stages_of_a_pending_bill_come_from_the_bill_list() -> None:
    assert official_stages(STAGES) == (
        "소관위 회부(2024-06-12) → 소관위 상정(2024-09-09) → 본회의 결과 없음"
    )
    passed = {
        **STAGES,
        "CMT_PROC_DT": "2025-02-20",
        "CMT_PROC_RESULT_CD": "수정가결",
        "PROC_DT": "2025-03-13",
        "PROC_RESULT": "수정가결",
    }
    assert official_stages(passed) == (
        "소관위 회부(2024-06-12) → 소관위 상정(2024-09-09) → 소관위 수정가결(2025-02-20) "
        "→ 본회의 수정가결(2025-03-13)"
    )


def test_a_row_without_the_stage_fields_says_nothing_about_the_stage() -> None:
    assert official_stages({"BILL_NO": "2200330", "PROC_RESULT": None}) is None


@pytest.mark.parametrize(
    ("query", "concepts"),
    (
        ("채용절차의 공정화에 관한 법률 관련 법안과 논의를 전건 빠짐없이", (("채용절차",),)),
        ("닥터나우 방지법 모든 법안과 회의록", (("닥터나우",),)),
        ("2025년 플랫폼 노동 관련 법안 전부", (("플랫폼",), ("노동",))),
        ("2025년 국정감사에서 비대면진료 전수조사", (("비대면진료",),)),
        ("보건복지위원회 비대면진료 관련 논의 전건", (("비대면진료",),)),
    ),
)
def test_the_subject_leaves_out_the_request(
    query: str, concepts: tuple[tuple[str, ...], ...]
) -> None:
    assert subject_concepts(query) == concepts


def test_one_of_two_words_names_something_else() -> None:
    concepts = subject_concepts("의대 정원 전수조사")

    assert mentions("의과대학 정원을 늘리겠습니다.", concepts)
    assert mentions("의대  정\n원 문제입니다.", concepts)
    assert not mentions("국가정원 지정이 늦어지고 있습니다.", concepts)
    assert not mentions("무엇이든", ())


def _turn(number: int, text: str) -> Speech:
    return Speech(
        id=f"m:speech-{number:04d}",
        meeting_id="m",
        sequence=number,
        speaker_id=None,
        speaker_name="김윤",
        speaker_role="위원",
        organization=None,
        text=text,
        agenda=None,
        previous_speech_id=f"m:speech-{number - 1:04d}" if number > 1 else None,
        next_speech_id=f"m:speech-{number + 1:04d}",
        source_locator=f"p.{number}:0-10",
        source_hash="a" * 64,
        parser_version=PARSER_VERSION,
    )


def _relation(source: int, target: int) -> SpeechRelation:
    return SpeechRelation(
        source_speech_id=f"m:speech-{source:04d}",
        target_speech_id=f"m:speech-{target:04d}",
        relation_type="ANSWER_TO",
        confidence=0.9,
    )


def test_an_audit_keeps_the_subject_with_its_question_and_answer() -> None:
    turns = tuple(
        _turn(number, "채용절차법을 지켜야 합니다." if number == 4 else "다른 이야기입니다.")
        for number in range(1, 9)
    )
    audit = TranscriptEvidence(
        meeting_id="m",
        document_url="https://record.assembly.go.kr/a.pdf",
        document_source_hash="a" * 64,
        speeches=turns,
        relations=(_relation(5, 4), _relation(7, 6)),
        failures=(),
        page_count=8,
        source_characters=80,
        speech_characters=80,
    )

    kept = keep_subject(audit, (("채용절차",),))

    assert [turn.sequence for turn in kept.speeches] == [3, 4, 5]
    assert kept.speeches[0].previous_speech_id is None
    assert kept.speeches[-1].next_speech_id is None
    assert kept.speeches[1].source_locator == "p.4:0-10"
    assert [relation.source_speech_id for relation in kept.relations] == ["m:speech-0005"]
    assert keep_subject(audit, (("담배",),)).speeches == ()


def test_only_the_audit_pages_with_the_subject_are_evidence() -> None:
    turn = _turn(4, "채용절차법을 지켜야 합니다.")
    prepared = SimpleNamespace(
        meetings=(
            SimpleNamespace(id="m", meeting_type="audit", source_url="https://record/m"),
            SimpleNamespace(id="other", meeting_type="committee", source_url="https://record/o"),
        ),
        speeches=(
            SimpleNamespace(speech=replace(turn, source_locator="p.4:9-80|p.5:0-12")),
            SimpleNamespace(speech=replace(turn, meeting_id="other")),
        ),
    )

    # Pages of an ordinary sitting stay complete, so it is not listed here.
    assert _pages_on_subject(prepared, ()) == {"m": {"p.4", "p.5"}}  # type: ignore[arg-type]
    # A sitting selected for one bill on its agenda has other pages too.
    assert _pages_on_subject(prepared, {"https://record/o"}) == {  # type: ignore[arg-type]
        "m": {"p.4", "p.5"},
        "other": {"p.4"},
    }


def _bill(number: str, committee: str) -> dict[str, Any]:
    return {
        "BILL_NO": number,
        "BILL_NAME": "채용절차의 공정화에 관한 법률 일부개정법률안",
        "COMMITTEE": committee,
        "PROPOSE_DT": "2024-06-11",
    }


def _audit(number: int, committee: str, day: str = "2025-10-14") -> dict[str, str]:
    return {
        "CONF_KND": "국정감사 회의록",
        "CMIT_NM": committee,
        "CONF_DT": day,
        "DOWN_URL": f"https://record.assembly.go.kr/pdf.do?id={number}",
    }


def test_audits_of_the_committee_in_charge_are_selected() -> None:
    question = plan_research("채용절차의 공정화에 관한 법률 전건", as_of=AS_OF)
    labour = "기후에너지환경노동위원회"
    audits = [
        _audit(1, "환경노동위원회", "2024-10-10"),
        _audit(2, labour, "2025-10-30"),
        _audit(3, "국방위원회"),
    ]
    bills = [_bill(f"22000{number:02d}", labour) for number in range(8)]

    resolution = resolve_metadata_candidates(
        question, collection(bills=[*bills, _bill("2200099", "국방위원회")], meetings=audits)
    )

    # The newest first; one bill out of nine does not make a committee worth reading.
    assert [item.candidate["DOWN_URL"][-1] for item in resolution.meetings.accepted] == ["2", "1"]
    assert resolution.meetings.accepted[0].match_reasons == (f"audit_of_committee:{labour}",)
    assert resolution.meetings.total_candidates == 3


def test_a_named_committee_is_enough_when_no_bill_title_has_the_subject() -> None:
    question = plan_research("보건복지위원회 비대면진료 논의 전건", as_of=AS_OF)
    audits = [_audit(1, "보건복지위원회"), _audit(2, "국방위원회")]

    resolution = resolve_metadata_candidates(question, collection(meetings=audits))

    assert [item.candidate["DOWN_URL"][-1] for item in resolution.meetings.accepted] == ["1"]


def test_the_dedicated_minutes_lists_are_filtered_by_their_own_date_field() -> None:
    rows = [_audit(1, "환경노동위원회", "2024-10-10"), _audit(2, "국방위원회", "2025-10-30")]

    kept, report = _strict_filter(
        collection(meetings=list(rows)),
        date_from=datetime(2025, 1, 1).date(),
        date_to=datetime(2025, 12, 31).date(),
        committees=("국방위원회",),
    )

    assert [row["DOWN_URL"][-1] for row in kept.meetings] == ["2"]
    assert report.meetings.missing_date_count == 0
    assert report.meetings.outside_date_count == 1


def _levels(*reasons: str, pending: int = 0) -> dict[str, Any]:
    ledger = CoverageLedger(
        (EvidenceType.SPEECHES,),
        (
            EvidenceCoverage(
                EvidenceType.SPEECHES, None, 10, 5, pending_count=pending, gap_reasons=reasons
            ),
        ),
    )
    view = public_coverage(json.loads(json.dumps(ledger.to_dict())))
    return view["levels"]


def test_a_partial_result_says_which_level_is_complete() -> None:
    levels = _levels(
        "bill_full_text_candidate_universe_not_scanned:22197",
        "meeting_full_text_candidate_universe_not_scanned:2169",
        "evidence_graph:missing_bill:2200001",
    )

    assert levels["official_lists"]["complete"]
    assert levels["selected_documents"]["complete"]
    assert not levels["documents_with_other_titles"]["complete"]
    assert levels["documents_with_other_titles"]["not_opened"] == {
        "bills": 22197,
        "meetings": 2169,
    }


def test_an_empty_selection_is_not_reported_as_read() -> None:
    ledger = CoverageLedger(
        (EvidenceType.SPEECHES,), (EvidenceCoverage(EvidenceType.SPEECHES, None, 10, 0),)
    )
    selected = public_coverage(ledger.to_dict())["levels"]["selected_documents"]

    assert not selected["complete"]
    assert "위원회" in selected["meaning_ko"]


def test_a_failed_document_or_unfinished_work_is_not_complete() -> None:
    failed = _levels("document_failed:minutes:abc:damaged_pdf")

    assert failed["official_lists"]["complete"]
    assert failed["selected_documents"] == {
        "complete": False,
        "meaning_ko": failed["selected_documents"]["meaning_ko"],
        "gaps": {"document_failed": 1},
    }
    assert not any(level["complete"] for level in _levels("running", pending=3).values())
