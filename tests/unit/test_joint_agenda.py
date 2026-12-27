"""Bills on the table together are told apart by what the chair announces."""

from __future__ import annotations

import pytest

from kasm.adapters.korea.parser import parse_transcript
from kasm.core.issue_digest import speaker_label

BLOCK = """10. 약사법 일부개정법률안(김윤 의원 대표발의)(의안번호 2205513)
11. 의료기기법 일부개정법률안(김선민 의원 대표발의)(의안번호 2212252)
12. 의료기기법 일부개정법률안(서영석 의원 대표발의)(의안번호 2212253)
13. 아동복지법 일부개정법률안(김영호 의원 대표발의)(의안번호 2209508)
"""
CHAIR = "◯소위원장    김미애  "


def agendas(debate: str, block: str = BLOCK) -> list[str | None]:
    return [speech.agenda for speech in parse_transcript(block + debate).speeches]


def test_a_member_is_heard_on_the_item_the_chair_announced() -> None:
    labels = agendas(
        CHAIR + "의사일정 제10항부터 제13항까지 일괄하여 상정합니다. "
        "의사일정 제10항 약사법 일부개정법률안을 심사하겠습니다.\n"
        "◯김윤    위원 이 법은 이해충돌을 막자는 것입니다.\n"
        + CHAIR + "의사일정 제11항부터 제12항까지 의료기기법 일부개정법률안을 심사하겠습니다.\n"
        "◯서영석    위원 시행일을 늦춰야 합니다.\n"
    )

    assert labels[1] == "10. 약사법 일부개정법률안(김윤 의원 대표발의)(의안번호 2205513)"
    assert labels[3] == "의사일정 제11항~제12항 의료기기법 일부개정법률안 2건"


@pytest.mark.parametrize(
    "aside",
    (
        # A paragraph of a statute, an item for later, and a page of the handout.
        "수석전문위원 이지민  안 제12항은 도매상 허가를 금지하는 내용입니다.",
        "수석전문위원 이지민  이 부분은 뒤의 13항에서 논의해 주시면 될 것 같습니다.",
        "이지민    수석전문위원 의료법 제34조제11항에 따른 신고를 말씀드리겠습니다.",
    ),
)
def test_a_number_mentioned_in_passing_does_not_change_the_item(aside: str) -> None:
    labels = agendas(
        CHAIR + "의사일정 제10항을 심사하겠습니다. 보고해 주시기 바랍니다.\n"
        f"◯{aside}\n"
        "◯김윤    위원 이 법은 이해충돌을 막자는 것입니다.\n"
    )

    assert labels[-1] is not None and labels[-1].startswith("10. 약사법")


def test_the_block_is_the_agenda_again_after_a_vote_or_a_mismatch() -> None:
    after_vote = agendas(
        CHAIR + "의사일정 제10항을 심사하겠습니다.\n"
        + CHAIR + "의사일정 제10항은 가결되었음을 선포합니다.\n"
        "◯김윤    위원 감사드립니다. 한 가지 말씀드리면 급여 문제도 봐야 합니다.\n"
    )
    # The number is on this list, the law is not.
    mismatch = agendas(
        CHAIR + "의사일정 제10항 형사소송법 일부개정법률안을 심사하겠습니다.\n"
        "◯김윤    위원 이 법은 이해충돌을 막자는 것입니다.\n"
    )

    assert after_vote[-1] == "복수 의사일정 제10항~제13항 일괄 심사"
    assert mismatch[-1] == "복수 의사일정 제10항~제13항 일괄 심사"


def test_a_chair_can_return_to_an_item_of_an_earlier_list() -> None:
    labels = agendas(
        CHAIR + "의사일정 제10항을 심사하겠습니다.\n"
        "14. 국민연금법 일부개정법률안(박희승 의원 대표발의)(의안번호 2209999)\n"
        + CHAIR + "의사일정 제14항을 상정합니다.\n"
        + CHAIR + "아까 13항 아동복지법 일부개정법률안 논의를 마저 하겠습니다.\n"
        "◯김윤    위원 시설 기준이 빠졌습니다.\n"
    )

    assert labels[1] is not None and labels[1].startswith("14. 국민연금법")
    assert labels[-1] is not None and labels[-1].startswith("13. 아동복지법")


def test_figures_and_lists_read_aloud_are_not_agenda_items() -> None:
    labels = agendas(
        CHAIR + "의사일정 제10항을 심사하겠습니다.\n"
        "◯김윤    위원 지지율이\n40.5%로 올랐습니다. 대상은 다음과 같습니다.\n"
        "1. 특별검사\n2. 특별검사보\n"
        "◯서영석    위원 동의합니다. 도매상 문제가 심각합니다.\n"
    )

    assert labels[-1] is not None and labels[-1].startswith("10. 약사법")


APPENDIX = """(17시10분 산회)
◯출석 위원(2인)
  김윤  서영석
◯출석 증인
  이주호(교육부장관)
  장상윤(대통령비서실
  사회수석비서관)
◯출석 참고인
  고창섭(충북대학교 총장)
◯정부 측 및 기타 참석자
  법무부
    장관 이용철
"""


def test_witnesses_and_officials_carry_the_office_in_the_attendance_list() -> None:
    speeches = parse_transcript(
        BLOCK
        + "◯증인 이주호  배정위원회의 자문을 거쳐 결정했습니다.\n"
        "◯증인 장상윤  의료계와 여러 차례 협의했습니다.\n"
        "◯참고인 고창섭  시설 투자가 먼저 필요합니다.\n"
        "◯장관 이용철  취지에 공감합니다.\n"
        "◯김윤    위원 자료를 제출해 주십시오.\n" + APPENDIX
    ).speeches

    labels = [speaker_label(s.speaker_name, s.speaker_role, s.organization) for s in speeches]
    assert labels == [
        "이주호(증인·교육부장관)",
        "장상윤(증인·대통령비서실 사회수석비서관)",
        "고창섭(참고인·충북대학교 총장)",
        "이용철(법무부장관)",
        "김윤(위원)",
    ]


def test_a_name_with_two_offices_is_left_open() -> None:
    listed = "  이주호(교육부장관)\n"
    twice = APPENDIX.replace(listed, listed + "  이주호(서울대학교 교수)\n")
    speeches = parse_transcript(
        BLOCK + "◯증인 이주호  배정위원회의 자문을 거쳐 결정했습니다.\n" + twice
    ).speeches

    assert speeches[0].organization is None


def test_a_member_who_introduces_one_bill_is_heard_on_that_bill() -> None:
    labels = agendas(
        "◯김선민    의원 의료기기법 개정안 제안설명드리겠습니다. 안전 문제가 있기 때문입니다.\n"
        "◯김윤    위원 의료기기법 제10조를 정부가 제대로 집행하지 않고 있습니다.\n"
        "◯김영호    의원 약사법 개정안과 아동복지법 개정안을 함께 설명드리겠습니다.\n"
    )

    assert labels[0] == "의사일정 제11항~제12항 의료기기법 일부개정법률안 2건"
    # Naming a law, or two bills, does not say which item a remark belongs to.
    assert labels[1] == labels[2] == "복수 의사일정 제10항~제13항 일괄 심사"


@pytest.mark.parametrize(
    "opening",
    (
        "다음으로 심사자료 4권입니다. 의료기기법 보고자료입니다. 1페이지 보고드리겠습니다.",
        "다음입니다. 65페이지, 의료기기법 일부개정법률안입니다. 70페이지를 참고해 주십시오.",
    ),
)
def test_an_expert_opens_the_next_paper_when_the_chair_names_no_item(opening: str) -> None:
    labels = agendas(
        CHAIR + "의사일정 제10항 약사법 일부개정법률안을 심사하겠습니다.\n"
        + CHAIR + "다음으로 갑시다. 갈 길이 멉니다.\n"
        f"◯수석전문위원 이지민  {opening}\n"
        "◯서영석    위원 시행일을 늦춰야 합니다.\n"
    )

    assert labels[1] is not None and labels[1].startswith("10. 약사법")
    assert labels[2] == labels[3] == "의사일정 제11항~제12항 의료기기법 일부개정법률안 2건"


@pytest.mark.parametrize(
    "aside",
    (
        # A comparison with another item, and one of the bills already under discussion.
        "앞서 논의하신 아동복지법 개정안과 같은 취지의 개정법률안입니다.",
        "서영석 의원님 의료기기법 개정안입니다.",
        "의료기기법 일부개정법률안입니다.",
    ),
)
def test_a_bill_an_expert_mentions_does_not_change_the_item(aside: str) -> None:
    labels = agendas(
        CHAIR + "의사일정 제11항을 심사하겠습니다. 보고해 주시기 바랍니다.\n"
        f"◯수석전문위원 이지민  {aside}\n"
        "◯김윤    위원 이 법은 이해충돌을 막자는 것입니다.\n"
    )

    assert labels[-1] is not None and labels[-1].startswith("11. 의료기기법")
