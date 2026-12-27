"""Everyday law names must reach their bills, and evidence must argue something."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from kasm.adapters.korea.bills import BILL_DATASET
from kasm.adapters.korea.client import ApiPage
from kasm.app import LocalServices
from kasm.core.answer_brief import build_answer_brief
from kasm.core.models import Meeting, Speech
from kasm.core.remarks import RemarkKind, classify_remark
from kasm.live import LiveAssemblyServices
from kasm.mcp.tools import KasmTools, ServiceContext
from kasm.search.law_names import everyday_law_names, law_name_steps, law_subject
from kasm.search.terminology import LEGAL_TERMINOLOGY
from kasm.storage.database import Database
from kasm.storage.repositories import MeetingRepository, SpeechRepository

STALKING = "스토킹방지 및 피해자보호 등에 관한 법률"


@pytest.mark.parametrize(
    ("name", "steps"),
    (
        ("채용절차법", [("채용절차", "채용절차")]),
        ("층간소음방지법", [("층간소음방지", "층간소음방지"), ("층간소음", "층간소음 방지")]),
        ("해상풍력특별법", [("해상풍력", "해상풍력")]),
        ("산재예방법", [("산재예방", "산재예방"), ("산재", "산재 예방")]),
        ("지역의사법안", [("지역의사", "지역의사")]),
    ),
)
def test_a_law_name_is_shortened_step_by_step(name: str, steps: list[tuple[str, str]]) -> None:
    assert [(step.title_part, step.topic) for step in law_name_steps(name)] == steps


@pytest.mark.parametrize(
    "word",
    ("촬영방법", "정부입법", "수사기법", "민법", "방지법", "특별법", "노동", "스토킹방지법"),
)
def test_words_that_need_no_shortening_are_left_alone(word: str) -> None:
    # The dictionary already knows 스토킹방지법, and "스토킹 방지법" names its subject apart.
    assert everyday_law_names(f"{word}은 어떻게 논의됐어?") == ()


def test_reviewed_names_resolve_to_the_official_title() -> None:
    for name, title in (
        ("스토킹방지법", STALKING),
        ("전세사기특별법", "전세사기피해자 지원 및 주거안정에 관한 특별법"),
        ("공정거래법", "독점규제 및 공정거래에 관한 법률"),
        ("도정법", "도시 및 주거환경정비법"),
        ("개인정보보호법", "개인정보 보호법"),
    ):
        assert LEGAL_TERMINOLOGY.canonicalize(name) == title


def test_speakers_name_the_subject_of_a_law_rather_than_the_law() -> None:
    assert law_subject("전세사기특별법") == "전세사기"
    assert law_subject("중대재해처벌법") == "중대재해"
    # "공정거래" would match every mention of the 공정거래위원회.
    assert law_subject("공정거래법") is None
    assert law_subject("촬영방법") is None


class TitleClient:
    """An official title search over a fixed list of bills."""

    api_key = "fixture-key"

    def __init__(self, *titles: str) -> None:
        self.titles = titles
        self.asked: list[str] = []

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
        rows: list[dict[str, Any]] = []
        term = str((parameters or {}).get("BILL_NAME") or "")
        if dataset == BILL_DATASET and term:
            self.asked.append(term)
            rows = [
                {
                    "BILL_ID": f"PRC_{number}",
                    "BILL_NO": str(2210000 + number),
                    "BILL_NAME": title,
                    "AGE": "22",
                    "PROPOSE_DT": "2026-06-26",
                    "COMMITTEE": "환경노동위원회",
                }
                for number, title in enumerate(self.titles)
                if term in title
            ]
        return ApiPage(dataset, page, page_size, len(rows), tuple(rows), "https://fixture", dataset)


def _live(tmp_path: Path, client: TitleClient) -> LiveAssemblyServices:
    database = Database(tmp_path / "names.sqlite3")
    database.initialize()
    return LiveAssemblyServices(
        database,
        client=client,  # type: ignore[arg-type]
        fetcher=None,  # type: ignore[arg-type]
        now=lambda: datetime(2026, 12, 24, tzinfo=UTC),
    )


def test_an_unknown_law_name_finds_its_bill_and_says_how(tmp_path: Path) -> None:
    client = TitleClient(
        "채용절차의 공정화에 관한 법률 일부개정법률안(대안)", "지방세특례제한법 일부개정법률안"
    )
    live = _live(tmp_path, client)
    tools = KasmTools(ServiceContext(search=live, repository=live, catalog=live))

    answer = tools.search_bills("채용절차법은 어떻게 논의됐어?")

    assert [bill["name"] for bill in answer["results"]] == [
        "채용절차의 공정화에 관한 법률 일부개정법률안(대안)"
    ]
    (resolution,) = answer["law_name_resolution"]
    assert (resolution["asked"], resolution["searched"]) == ("채용절차법", "채용절차")
    assert resolution["official_titles"] == ["채용절차의 공정화에 관한 법률"]


def test_an_official_title_is_never_replaced(tmp_path: Path) -> None:
    client = TitleClient("노인복지법 일부개정법률안", "노인복지시설 지원법안")
    live = _live(tmp_path, client)

    found = live.search_bills("노인복지법 개정안")

    assert [bill["name"] for bill in found] == ["노인복지법 일부개정법률안"]
    assert live.last_law_names == []
    assert "노인복지" not in client.asked


@pytest.mark.parametrize(
    ("role", "text", "kind"),
    (
        ("소위원장", "정부 측 의견 말씀해 주십시오.", RemarkKind.PROCEDURAL),
        ("위원장", "수고하셨습니다. 이수진 위원님 보고해 주시기 바랍니다.", RemarkKind.PROCEDURAL),
        ("위원장", "의사일정 제30항 출석요구의 건을 상정합\n니다.", RemarkKind.PROCEDURAL),
        ("소위원장", "시간 1분 추가할까요?", RemarkKind.PROCEDURAL),
        ("증인", "“선서, 본인은 양심에 따라 증언할 것을 맹세합니다.”", RemarkKind.PROCEDURAL),
        ("위원", "이상입니다. ………… 제437회-법제사법제5차(2026년7월29일) 35", RemarkKind.PROCEDURAL),
        # A member who called a witness runs that part of an audit.
        (
            "위원",
            "말씀 잘 들었습니다. 시간 멈춰 주시고요. 다음 번 참고인, 이윤지 참고인분 앞으로 나와 "
            "주시기 바랍니다. 참고인께서 간단한 자기소개와 함께 비대면진료가 어떤 도움이 되는지 "
            "말씀 부탁드립\n니다.",
            RemarkKind.PROCEDURAL,
        ),
        ("위원", "잠시 멈춰 주시고요. 다음 참고인 나오셨으면 좋겠습니다.", RemarkKind.PROCEDURAL),
        ("위원장", "이의 없으십니까? 가결되었음을 선포합니다.", RemarkKind.VOTE),
        ("차관", "예, 그렇습니다.", RemarkKind.REPLY),
        ("증인", "의대 증원을 하고……", RemarkKind.FRAGMENT),
        ("장관", "같은 말씀을 드려서 송구한데요. 의대 정원 증원……", RemarkKind.FRAGMENT),
        (
            "장관",
            "의대 증원 때문에 많은 국민들이 불편을 겪으신 것에 대해서 송구합니다.",
            RemarkKind.SUBSTANTIVE,
        ),
        # Shorter than most procedural remarks, yet each one is a position or a fact.
        ("차관", "검토의견에 동의합니다.", RemarkKind.SUBSTANTIVE),
        ("과장", "소유자 총수의 3분의 2로 돼 있습니다.", RemarkKind.SUBSTANTIVE),
        ("위원", "대책 마련해 가지고 보고해 주시기 바랍니다.", RemarkKind.SUBSTANTIVE),
        ("위원", "퇴장시키고 법안 이것 보류하십시오.", RemarkKind.SUBSTANTIVE),
        ("위원", "증인이 나오지 않은 것은 국회를 무시한 처사입니다.", RemarkKind.SUBSTANTIVE),
        ("위원", "증인이 나와서 사과해 주시기 바랍니다.", RemarkKind.SUBSTANTIVE),
        ("위원", "공사를 당장 멈춰 주십시오.", RemarkKind.SUBSTANTIVE),
        ("위원", "의대 정원을 늘려야 한다고 생각합니다.", RemarkKind.SUBSTANTIVE),
    ),
)
def test_remarks_are_told_apart_by_what_they_say(role: str, text: str, kind: RemarkKind) -> None:
    assert classify_remark(text, role) is kind


def _brief(turns: list[tuple[str, str]], direct: set[int]) -> dict[str, Any]:
    rows = [
        {
            "speech_id": f"s{number}",
            "sequence": number,
            "speaker": f"발언자{number}",
            "speaker_role": role,
            "text": text,
            "meeting_id": "m1",
            "meeting_type": "subcommittee",
        }
        for number, (role, text) in enumerate(turns)
    ]
    thread = {"meeting_id": "m1", "meeting_type": "subcommittee", "turns": rows}
    return build_answer_brief(
        {
            "speeches": [row for number, row in enumerate(rows) if number in direct],
            "discussion_threads": [thread],
        },
        requested_stages=("subcommittee",),
    )


def test_context_keeps_answers_and_drops_remarks_that_run_the_meeting() -> None:
    brief = _brief(
        [
            ("소위원장", "시간 1분 추가할까요?"),
            ("위원", "예."),
            ("위원", "과태료로 부족해서 벌금으로 하겠다는 것입니까?"),
            ("차관", "예, 그렇습니다."),
            ("소위원장", "정부 측 의견 말씀해 주십시오."),
            ("차관", "검토의견에 동의합니다."),
        ],
        direct={2},
    )

    evidence = brief["stages"]["subcommittee"]["evidence"]
    assert [item["speech_id"] for item in evidence] == ["s2", "s3", "s5"]
    counts = brief["evidence_ledger"]["by_stage"]["subcommittee"]
    assert counts["procedural_context_omitted_count"] == 3
    assert counts["context_only_returned_count"] == 2


def test_crowded_context_keeps_the_turns_next_to_the_evidence() -> None:
    turns = [("위원", f"형벌로 올리는 데 대한 {number}번째 의견입니다.") for number in range(40)]

    evidence = _brief(turns, direct={30})["stages"]["subcommittee"]["evidence"]

    assert len(evidence) == 16
    kept = [item["sequence"] for item in evidence[1:]]
    assert kept == sorted(kept)
    assert min(kept) >= 22 and max(kept) <= 38


def _library(
    tmp_path: Path, turns: list[tuple[str, str, str]], *, committee: str = "성평등가족위원회"
) -> LocalServices:
    database = Database(tmp_path / "debate.sqlite3")
    database.initialize()
    MeetingRepository(database).save(
        Meeting(
            id="m1",
            assembly_term=22,
            committee_id=None,
            committee_name_ko=committee,
            committee_name_en=None,
            title="제1차 소위원회",
            meeting_type="subcommittee",
            meeting_number="1",
            date=date(2026, 3, 17),
            source_url="https://record.assembly.go.kr/1",
            source_hash="hash",
            retrieved_at=datetime(2026, 12, 24, tzinfo=UTC),
        )
    )
    SpeechRepository(database).save_many(
        Speech(
            id=f"s{number}",
            meeting_id="m1",
            sequence=number,
            speaker_id=None,
            speaker_name=f"발언자{number}",
            speaker_role=role,
            organization=None,
            text=text,
            agenda=agenda,
            previous_speech_id=None,
            next_speech_id=None,
            source_locator=None,
            source_hash="hash",
            parser_version="fixture",
        )
        for number, (role, agenda, text) in enumerate(turns)
    )
    return LocalServices(database)


def test_a_debate_counts_even_when_nobody_repeats_the_name_of_the_law(tmp_path: Path) -> None:
    single = f"9. {STALKING} 일부개정법률안(위성곤 의원 대표발의)"
    services = _library(
        tmp_path,
        [
            ("위원", "복수 의사일정 제1항~제2항 일괄 심사", "과태료를 올리는 다른 법입니다."),
            ("소위원장", single, f"{STALKING} 일부개정법률안을 상정합니다."),
            (
                "차관",
                single,
                "과태료를 벌금으로 올리면 수사기관이 초기에 더 빨리 대응할 수 있다고 봅니다.",
            ),
            (
                "위원",
                single,
                "내용에는 동의하지만 법무부가 신중검토 의견을 낸 이유를 먼저 들어야 합니다.",
            ),
        ],
    )

    speeches = services.explore_issue("스토킹방지법 논의 정리해줘", 2)["speeches"]

    # Neither names the law; the call of the agenda item (s1) argues nothing.
    assert {item["speech_id"] for item in speeches} == {"s2", "s3"}


def test_the_full_title_counts_as_the_everyday_name(tmp_path: Path) -> None:
    several = "복수 의사일정 제1항~제2항 일괄 심사"
    services = _library(
        tmp_path,
        [
            ("위원", several, "독점규제 및 공정\n거래에 관한 법률의 과징금을 올려야 합니다."),
            ("위원", several, "공정거래위원회 직원이 부족하다는 말씀을 드리겠습니다."),
        ],
        committee="정무위원회",
    )

    speeches = services.explore_issue("공정거래법 과징금 쟁점", 5)["speeches"]

    assert [item["speech_id"] for item in speeches] == ["s0"]


def test_a_remark_need_not_repeat_what_the_question_wants_done(tmp_path: Path) -> None:
    title = "담배사업법 일부개정법률안"
    services = _library(
        tmp_path,
        [
            ("수석전문위원", title, "전자담배에 대한 규제 방안을 마련할 필요가 있습니다."),
            ("위원", title, "합성니코틴 가게에서는 기존 담배를 못 팝니까?"),
            ("위원", title, "규제를 완화해야 한다는 의견도 많이 있습니다."),
        ],
        committee="기획재정위원회",
    )

    speeches = services.explore_issue("전자담배 규제 법안 논의 정리해줘", 10)["speeches"]

    # Both are about the subject. "규제" alone is not.
    assert {item["speech_id"] for item in speeches} == {"s0", "s1"}
