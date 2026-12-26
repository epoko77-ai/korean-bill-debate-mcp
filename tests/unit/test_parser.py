import pytest

from kasm.adapters.korea.normalizer import normalize_text
from kasm.adapters.korea.parser import parse_transcript, split_speaker_label


def test_realistic_markers_roles_agenda_and_locators():
    source = """제22대 국회
1. 인공지능 정책 현안
○위원장 홍길동  회의를 시작합니다.
○과학기술정보통신부 장관 이영희: 자체 모델이 필요합니다.
○김철수 위원  해외 모델 의존이 우려됩니다.
"""
    result = parse_transcript(source, locator_prefix="page-3")
    assert [speech.speaker_name for speech in result.speeches] == ["홍길동", "이영희", "김철수"]
    assert result.speeches[1].organization == "과학기술정보통신부"
    assert result.speeches[1].speaker_role == "장관"
    assert result.speeches[2].agenda == "1. 인공지능 정책 현안"
    assert result.speeches[0].source_locator.startswith("page-3:")
    assert result.failures == []


def test_failure_is_not_silently_discarded():
    result = parse_transcript("마커가 없는 원문 발언입니다")
    assert not result.speeches
    assert result.failures[0].reason == "no speaker markers found"
    assert result.failures[0].excerpt == "마커가 없는 원문 발언입니다"


def test_normalizer_is_conservative():
    assert normalize_text("  안녕\t 하세요.\r\n\r\n\r\n 다음  문단 ") == "안녕 하세요.\n\n다음 문단"
    assert split_speaker_label("위원장홍길동") == ("홍길동", "위원장", None)
    assert split_speaker_label("소위원장이원택") == ("이원택", "소위원장", None)
    assert split_speaker_label("농림축산식품부차관박범수") == (
        "박범수",
        "차관",
        "농림축산식품부",
    )
    assert split_speaker_label("진술인원승연") == ("원승연", "진술인", None)
    assert split_speaker_label("김용민위원갑") == ("김용민", "위원", None)
    assert split_speaker_label("박은정위원녕십까?") == ("박은정", "위원", None)
    assert split_speaker_label("위원장김정호맙") == ("김정호", "위원장", None)
    assert split_speaker_label("한국수출입은행장황기연") == (
        "황기연",
        "은행장",
        "한국수출입",
    )
    assert split_speaker_label("법원행정처장권한대행기우종") == (
        "기우종",
        "처장권한대행",
        "법원행정",
    )
    assert split_speaker_label("이해민 위원 녕십까?") == ("이해민", "위원", None)
    assert split_speaker_label("보건복지위원장대리 이수진") == (
        "이수진",
        "위원장대리",
        "보건복지",
    )


def test_structural_and_role_only_labels_are_never_emitted_as_people():
    for label in ("소위", "소위원회", "의안", "안건", "보고", "심사경과", "심사경과보고"):
        assert split_speaker_label(label) == ("", None, None)
    assert split_speaker_label("위원장") == ("", None, None)


def test_structural_markers_are_quarantined_but_roleless_personal_name_is_preserved():
    source = """○소위  법안심사 결과입니다.
○의안: 약사법 일부개정법률안
○안건  의사일정 제1항
○보고  심사 결과를 보고합니다.
○심사경과  위원회 심사를 마쳤습니다.
○위원장  다음 순서로 넘어가겠습니다.
○조정식  법안의 취지를 말씀드리겠습니다.
"""

    result = parse_transcript(source)

    assert [speech.speaker_name for speech in result.speeches] == ["조정식"]
    assert result.speeches[0].speaker_role is None
    assert len(result.failures) == 6
    assert {failure.reason for failure in result.failures} == {
        "non-speaker or ambiguous marker label"
    }


def test_speaker_shifted_entirely_into_inline_text_is_recovered_from_repetition():
    source = """◯   소위원장 김미애법안심사제1소위원장 김미애 위원입니다.
우리 법안심사제1소위원회는 49건의 법안을 심사했습니다.
◯위원장 박주민  수고하셨습니다.
"""

    result = parse_transcript(source)

    assert [(speech.speaker_name, speech.speaker_role) for speech in result.speeches] == [
        ("김미애", "소위원장"),
        ("박주민", "위원장"),
    ]
    assert "49건의 법안" in result.speeches[0].text
    assert result.failures == []


def test_wide_gap_between_role_and_name_recovers_production_pypdf_markers():
    source = """◯소위원장      김미애  조율 여부를 확인하겠습니다.
◯수석전문위원  이지민   검토 결과를 보고드리겠습니다.
◯위원장   박주민  의결 절차를 진행하겠습니다.
◯보건복지부제2차관   이형훈  정부 의견과 경과규정을 설명하겠습니다.
◯보건복지부 장관   정은경   집행 과정에서 관리하겠습니다.
◯보건복지위원장대리    이수진   심사 결과를 보고드리겠습니다.
◯서영석  위원 개연성이 높은 사안입니다.
◯위원장  회의를 시작합니다.
◯김미애  위원 여러분의 의견을 듣겠습니다.
"""

    result = parse_transcript(source)

    assert [
        (speech.speaker_name, speech.speaker_role, speech.organization)
        for speech in result.speeches
    ] == [
        ("김미애", "소위원장", None),
        ("이지민", "수석전문위원", None),
        ("박주민", "위원장", None),
        ("이형훈", "차관", "보건복지부"),
        ("정은경", "장관", "보건복지부"),
        ("이수진", "위원장대리", "보건복지"),
        ("서영석", "위원", None),
        ("김미애", None, None),
    ]
    assert [speech.text for speech in result.speeches] == [
        "조율 여부를 확인하겠습니다.",
        "검토 결과를 보고드리겠습니다.",
        "의결 절차를 진행하겠습니다.",
        "정부 의견과 경과규정을 설명하겠습니다.",
        "집행 과정에서 관리하겠습니다.",
        "심사 결과를 보고드리겠습니다.",
        "개연성이 높은 사안입니다.",
        "위원 여러분의 의견을 듣겠습니다.",
    ]
    assert len(result.failures) == 1
    assert "위원장 회의를 시작합니다" in result.failures[0].excerpt


def test_wide_gap_recovery_rejects_structural_selection_and_spoken_title():
    source = """◯안건조정위원장    선임
◯소위원장   선임
◯김윤  위원장, 이 법안은 다시 검토해야 합니다.
"""

    result = parse_transcript(source)

    observed = [
        (speech.speaker_name, speech.speaker_role, speech.text)
        for speech in result.speeches
    ]
    assert observed == [
        ("김윤", None, "위원장, 이 법안은 다시 검토해야 합니다."),
    ]
    assert len(result.failures) == 2
    assert all("선임" in failure.excerpt for failure in result.failures)


def test_role_only_prose_is_not_manufactured_as_a_person():
    source = """◯위원장    이제 시작하겠습니다.
◯소위원장   정리 후 의결하겠습니다.
◯의장    선포하겠습니다.
"""

    result = parse_transcript(source)

    assert result.speeches == []
    assert len(result.failures) == 3


def test_next_bill_agenda_heading_is_not_appended_to_previous_speech():
    source = """1. 약사법 일부개정법률안 (의안번호 2205513)
○김윤 위원  첫 의안에 대한 질문입니다.
○보건복지부장관 정은경  첫 의안에 대한 정부 답변입니다.
2. 다른 약사법 일부개정법률안 (의안번호 2299999)
○무관 위원  다음 의안에 대한 발언입니다.
"""

    result = parse_transcript(source)

    assert [speech.speaker_name for speech in result.speeches] == [
        "김윤",
        "정은경",
        "무관",
    ]
    assert result.speeches[1].text == "첫 의안에 대한 정부 답변입니다."
    assert "2299999" not in result.speeches[1].text
    assert result.speeches[2].agenda and "2299999" in result.speeches[2].agenda


def test_multiple_agendas_are_not_misattributed_to_the_last_bill():
    source = """48. 공수처법 일부개정법률안(의안번호 1)
64. 형사소송법 일부개정법률안(의안번호 2)
65. 형사소송법 일부개정법률안(의안번호 3)
○위원장 홍길동  여러 법안을 일괄 상정합니다.
○김용민 위원  보완수사권 폐지에 관하여 질의하겠습니다.
○법무부 장관 이영희  정부 입장을 말씀드리겠습니다.
"""
    speeches = parse_transcript(source).speeches
    assert {speech.agenda for speech in speeches} == {"복수 의사일정 제48항~제65항 일괄 심사"}
    assert all("의안번호 3" not in (speech.agenda or "") for speech in speeches)


def test_prose_reference_does_not_change_agenda_for_next_speaker():
    source = """64. 형사소송법 일부개정법률안
○김용민 위원  의사일정 제101항은 별도 검토가 필요합니다.
○법무부 장관 이영희  답변드리겠습니다.
"""
    speeches = parse_transcript(source).speeches
    assert speeches[1].agenda == "64. 형사소송법 일부개정법률안"


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("증인 이주호", ("이주호", "증인", None)),
        ("증인조규홍", ("조규홍", "증인", None)),
        ("참고인 안덕선", ("안덕선", "참고인", None)),
        ("법원행정처차장 기우종", ("기우종", "차장", "법원행정처")),
        ("산업통상부통상교섭본부장 박정성", ("박정성", "본부장", "산업통상부통상교섭")),
        ("국토교통부주거복지정책관 이기봉", ("이기봉", "정책관", "국토교통부주거복지")),
        ("柳榮夏 위원", ("柳榮夏", "위원", None)),
        ("李憲昇위원", ("李憲昇", "위원", None)),
    ],
)
def test_witnesses_and_officials_keep_a_name_and_a_role(label, expected) -> None:
    assert split_speaker_label(label) == expected


def test_one_space_after_the_label_still_starts_a_new_turn() -> None:
    source = (
        "◯소위원장 김영호 질의해 주십시오.\n"
        "◯정성국 위원 자료를 제출했습니까?\n"
        "◯증인 이주호 예, 그렇습니다.\n"
        "◯보건복지부장관 조규홍 답변드리겠습니다.\n"
    )

    speeches = parse_transcript(source).speeches

    assert [(speech.speaker_name, speech.speaker_role, speech.text) for speech in speeches] == [
        ("김영호", "소위원장", "질의해 주십시오."),
        ("정성국", "위원", "자료를 제출했습니까?"),
        ("이주호", "증인", "예, 그렇습니다."),
        ("조규홍", "장관", "답변드리겠습니다."),
    ]


@pytest.mark.parametrize("heading", ["출석 위원", "청가 위원(3인)", "출석 전문위원", "의안 회부"])
def test_attendance_headings_are_not_speakers(heading: str) -> None:
    source = f"◯위원장 김영호 산회를 선포합니다.\n◯{heading}\n고민정 김문수\n"

    assert [speech.speaker_name for speech in parse_transcript(source).speeches] == ["김영호"]


@pytest.mark.parametrize(
    ("line", "speaker"),
    (
        ("◯국민연금공단이사장 김태현  확인하겠습니다.", ("김태현", "이사장", "국민연금공단")),
        ("◯고용노동부장관후보자 김영훈  준비하겠습니다.", ("김영훈", "후보자", None)),
        ("◯질병관리청장직무대행 임승관  보고드리겠습니다.", ("임승관", None, None)),
        ("◯나경원 위원  질의하겠습니다.", ("나경원", "위원", None)),
    ),
)
def test_agency_heads_nominees_and_acting_heads_are_speakers(
    line: str, speaker: tuple[str, str | None, str | None]
) -> None:
    speeches = parse_transcript("◯김윤 위원  묻겠습니다.\n" + line).speeches

    assert len(speeches) == 2
    name, role, organization = speaker
    assert speeches[1].speaker_name == name
    if role is not None:
        assert (speeches[1].speaker_role or "").endswith(role)
    if organization is not None:
        assert speeches[1].organization == organization


def test_an_audit_ends_with_its_own_closing_note() -> None:
    speeches = parse_transcript(
        "◯위원장 박주민  감사를 마치겠습니다.\n(21시02분 감사종료)\n"
        "◯출석 감사위원(2인)\n김윤  박주민\n"
    ).speeches

    assert [speech.speaker_name for speech in speeches] == ["박주민"]
    assert "출석" not in speeches[0].text
