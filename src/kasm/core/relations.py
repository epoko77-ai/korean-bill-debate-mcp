"""Conservative, explainable question-answer relation inference."""

from __future__ import annotations

from collections.abc import Sequence

from .models import Speech, SpeechRelation

# People who answer members' questions: officials, and anyone called to a hearing.
# Heads and managers of public agencies, who answer in audits, and nominees in hearings.
AGENCY_ROLES = frozenset(
    {
        "이사장",
        "부이사장",
        "사장",
        "부사장",
        "회장",
        "부회장",
        "총재",
        "부총재",
        "총장",
        "사무총장",
        "소장",
        "본부장",
        "부장",
        "센터장",
        "관장",
        "팀장",
        "지사장",
        "대표이사",
        "대표",
        "상임이사",
        "이사",
        "상임감사",
        "감사",
        "지원관",
        "대책관",
        "관리관",
        "담당관",
        "감사관",
        "조정관",
        "협력관",
        "비서관",
        "대변인",
        "후보자",
    }
)
_ACTING = ("직무대행", "직무대리", "권한대행")
ANSWERING_ROLES = AGENCY_ROLES | frozenset(
    {
        "국무총리",
        "장관",
        "차관",
        "처장",
        "청장",
        "원장",
        "실장",
        "국장",
        "과장",
        "사무처장",
        "사무차장",
        "입법차장",
        "차장",
        "본부장",
        "단장",
        "정책관",
        "정책관직무대리",
        "직무대리",
        "기획관",
        "심의관",
        "정부위원",
        "증인",
        "참고인",
        "진술인",
    }
)
_QUESTION_SIGNALS = ("?", "습니까", "합니까", "인가요", "맞습니까", "어떻습니까")


def is_answering_role(role: str | None) -> bool:
    """Return whether *role* is there to answer questions, also when held for the time being."""

    title = role or ""
    for suffix in _ACTING:
        title = title.removesuffix(suffix) or title
    return title in ANSWERING_ROLES


def looks_like_question(text: str) -> bool:
    compact = text.rstrip()
    return any(signal in compact for signal in _QUESTION_SIGNALS)


def infer_question_answer_relations(speeches: Sequence[Speech]) -> list[SpeechRelation]:
    """Link explicit adjacent Q&A and conservative same-member follow-up questions."""

    relations: list[SpeechRelation] = []
    for question, answer in zip(speeches, speeches[1:], strict=False):
        if not looks_like_question(question.text):
            continue
        if not is_answering_role(answer.speaker_role):
            continue
        relations.append(SpeechRelation(question.id, answer.id, "QUESTION_TO", confidence=0.9))
        relations.append(SpeechRelation(answer.id, question.id, "ANSWER_TO", confidence=0.9))
    for first, answer, follow_up in zip(speeches, speeches[1:], speeches[2:], strict=False):
        if (
            looks_like_question(first.text)
            and is_answering_role(answer.speaker_role)
            and looks_like_question(follow_up.text)
            and follow_up.speaker_name == first.speaker_name
        ):
            relations.append(SpeechRelation(follow_up.id, first.id, "FOLLOW_UP_TO", confidence=0.8))
    return relations
