"""Find the official wording behind an everyday law name that no bill title contains.

People say 채용절차법 for "채용절차의 공정화에 관한 법률". The official search matches
substrings of the title, so the everyday name finds nothing. Removing the ending one
step at a time (공익신고자보호법 → 공익신고자보호 → 공익신고자) usually leaves words that
the title does contain. The official row count decides which step is used; this module
only proposes the steps and never claims that a result is the law the user meant.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from .lexical import WORDS, query_terms
from .terminology import LEGAL_TERMINOLOGY

MAX_LAW_NAMES_PER_QUERY: Final = 3
_MIN_SUBJECT_CHARS: Final = 3
_LAW_ENDING = re.compile(r"(?:법률안|법안|법률|법)$")
# These end in 법 without naming a statute; 학교폭력예방법 does name one.
_NOT_A_LAW = re.compile(r"(?:(?<!예)방|입|불|위|합|편|탈|수사기|수|사용|요|문)법$")
# What a law does, as written at the end of its everyday name.
_PURPOSES: Final = (
    "가중처벌",
    "처벌",
    "방지",
    "보호",
    "지원",
    "예방",
    "금지",
    "촉진",
    "진흥",
    "육성",
    "관리",
    "규제",
    "보장",
)
# Kinds of law. "전세사기특별" can never occur in a title, so this step is skipped.
_KINDS: Final = ("특별", "특례", "기본", "임시")


# "…에 관한 법률", "…을 위한 특별법": how the full title of a statute ends.
_TITLE_END: Final = re.compile(r"(?:관한|위한)\s+(?:[가-힣]{2,4}\s*)?법(?:률)?(?![가-힣])")
_TITLE_WORD: Final = re.compile(r"[0-9A-Za-z가-힣ㆍ·,]+")
_TITLE_JOINTS: Final = frozenset({"및", "등", "등에", "등의", "또는", "하는", "과", "와"})
_MAX_TITLE_WORDS: Final = 12
_MIN_TITLE_NOUNS: Final = 2


@dataclass(frozen=True, slots=True)
class LawNameStep:
    """One official title search, and the topic words that replace the everyday name."""

    title_part: str
    topic: str


def law_name_steps(name: str) -> tuple[LawNameStep, ...]:
    """Return ever broader title searches for *name*, or nothing if it is no law name."""

    if _NOT_A_LAW.search(name) or LEGAL_TERMINOLOGY.canonicalize(name) != name:
        return ()
    stem = _LAW_ENDING.sub("", name)
    if stem == name or len(stem) < 2 or stem in (*_PURPOSES, *_KINDS):
        return ()
    stem = _without_ending(stem, _KINDS)
    steps = [LawNameStep(stem, stem)]
    if (subject := _without_ending(stem, _PURPOSES)) != stem:
        # The purpose stays in the topic: 처벌 tells 가정폭력처벌법 from 가정폭력방지법.
        steps.append(LawNameStep(subject, f"{subject} {stem.removeprefix(subject)}"))
    return tuple(steps)


def law_subject(name: str) -> str | None:
    """Return what a law is about when its everyday name is a subject plus a purpose.

    Speakers say "전세사기" far more often than 전세사기특별법. The rest of a name such as
    공정거래법 is no subject: "공정거래" would match every mention of the 공정거래위원회.
    """

    stem = _LAW_ENDING.sub("", name)
    if stem == name or _NOT_A_LAW.search(name):
        return None
    subject = _without_ending(_without_ending(stem, _KINDS), _PURPOSES)
    return subject if subject != stem and len(subject) >= _MIN_SUBJECT_CHARS else None


def full_law_titles(query: str) -> tuple[str, ...]:
    """Return the readings of a full statute title in *query*, longest first.

    Nothing in "환노위에서 다룬 채용절차의 공정화에 관한 법률" marks where the title begins, so
    each possible beginning is a reading and the official titles decide. A reading keeps at
    least two nouns: "공정화에 관한 법률" alone is the end of several unrelated statutes.
    """

    titles: list[str] = []
    for end in _TITLE_END.finditer(query):
        words = list(_TITLE_WORD.finditer(query, 0, end.start()))[-_MAX_TITLE_WORDS:]
        nouns = [word.start() for word in words if word.group() not in _TITLE_JOINTS]
        readings = nouns[: 1 - _MIN_TITLE_NOUNS] or nouns
        titles.extend(query[start : end.end()] for start in readings)
    return tuple(dict.fromkeys(titles))


def _without_ending(stem: str, endings: tuple[str, ...]) -> str:
    for ending in endings:
        if stem.endswith(ending) and len(stem) >= len(ending) + 2:
            return stem[: -len(ending)]
    return stem


def everyday_law_names(query: str) -> tuple[str, ...]:
    """Return the words of *query* that look like a law name the registry does not know."""

    names = (query_terms(word)[-1] for word in WORDS.findall(query))
    return tuple(dict.fromkeys(name for name in names if law_name_steps(name)))[
        :MAX_LAW_NAMES_PER_QUERY
    ]
