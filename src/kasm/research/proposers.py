"""Strict Korean legislator-name scopes for proposer searches.

The Open Assembly bill feed separates the representative proposer
(``RST_PROPOSER``) from the other proposers (``PUBL_PROPOSER``).  This module
only interprets an ordinary Korean name when the user also writes an explicit
proposer role.  A bare name or a surname is intentionally not guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

_NAME_TEXT: Final = r"(?P<name>[가-힣]{2,5})"
_INVALID_NAMES: Final = frozenset(
    {
        "관련",
        "공동",
        "국회",
        "국회의원",
        "국민",
        "대표",
        "대통령",
        "모든",
        "법률안",
        "법안",
        "어떤",
        "여러",
        "여야",
        "여당",
        "의원",
        "위원회",
        "정부",
        "정당",
        "전체",
        "해당",
        "현직",
        "야당",
        # Words that ordinarily precede "발의" or "의원" without naming anyone.
        "각각",
        "금년",
        "남성",
        "누가",
        "누구",
        "다선",
        "다수",
        "당시",
        "동료",
        "모두",
        "비례",
        "비례대표",
        "소속",
        "신규",
        "여성",
        "오늘",
        "올해",
        "의원들",
        "어제",
        "우리",
        "이달",
        "이들",
        "이미",
        "이번",
        "이번달",
        "이번주",
        "이전",
        "이후",
        "일부",
        "작년",
        "재선",
        "전직",
        "정식",
        "제정안",
        "조례안",
        "주로",
        "주민",
        "중진",
        "지금",
        "지난달",
        "지난해",
        "지역구",
        "직접",
        "처음",
        "청년",
        "초선",
        "최근",
        "최다",
        "최초",
        "추가",
        "출신",
        "함께",
        "현재",
    }
)
_INVALID_NAME_SUFFIXES: Final = (
    "국회",
    "국민의힘",
    "당",
    "대통령",
    "위원회",
)
# "이번에 발의된", "조례안을 발의한": an adverbial or object phrase, not a name.
_NON_NAME_ENDINGS: Final = ("에", "에서", "까지", "부터", "를", "으로", "안을", "안이")
# Without an explicit "의원", a bare word before "발의" must at least begin with
# a Korean surname before it may become a hard proposer filter.
_SURNAMES: Final = frozenset(
    "가간갈감강견경계고공곽구국권금기길김나남노당도동두라류마맹명모목문민박반방배백범변복봉부빈"
    "사서석선설성소손송승시신심안양어엄여연염영예오옥온왕용우원위유육윤은음이인임장전정제조종주"
    "지진차채천초최추탁태편표피하한함허현형호홍화황"
)


def _name_first(role: str) -> re.Pattern[str]:
    return re.compile(
        rf"(?<![가-힣0-9]){_NAME_TEXT}\s*의원(?:이|가|은|는|의)?\s*{role}\s*발의"
    )


def _role_first(role: str) -> re.Pattern[str]:
    return re.compile(
        rf"{role}\s*발의자(?:인|는|가|의|로)?\s*{_NAME_TEXT}\s*(?:의원)?(?![가-힣])"
    )


def _explicit_role_name_first(role: str) -> re.Pattern[str]:
    return re.compile(
        rf"(?<![가-힣0-9])(?P<bare>[가-힣]{{2,5}}?)(?:이|가|은|는|의)?\s*"
        rf"{role}\s*발의"
    )


_REPRESENTATIVE_PATTERNS: Final = (
    _name_first(r"대표"),
    _explicit_role_name_first(r"대표"),
    _role_first(r"대표"),
)
_CO_PROPOSER_PATTERNS: Final = (
    _name_first(r"공동"),
    _explicit_role_name_first(r"공동"),
    _role_first(r"공동"),
)
_ANY_PROPOSER_PATTERNS: Final = (
    re.compile(
        rf"(?<![가-힣0-9]){_NAME_TEXT}\s*의원(?:이|가|은|는|의)?\s*"
        rf"(?!대표\s*|공동\s*)발의"
    ),
    re.compile(
        r"(?<![가-힣0-9])(?P<bare>[가-힣]{2,5}?)(?:이|가|은|는|의)?\s*"
        r"(?!대표\s*|공동\s*)발의"
    ),
    re.compile(
        rf"(?<!대표)(?<!공동)발의자(?:인|는|가|의|로)?\s*"
        rf"{_NAME_TEXT}\s*(?:의원)?(?![가-힣])"
    ),
)


@dataclass(frozen=True, slots=True)
class ProposerQueryScope:
    """Exact names requested for each official proposer role."""

    representative_proposer_names: tuple[str, ...] = ()
    co_proposer_names: tuple[str, ...] = ()
    proposer_names: tuple[str, ...] = ()

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                (
                    *self.representative_proposer_names,
                    *self.co_proposer_names,
                    *self.proposer_names,
                )
            )
        )

    @property
    def explicit(self) -> bool:
        return bool(self.names)


def extract_proposer_query_scope(query: str) -> ProposerQueryScope:
    """Extract only names tied to an explicit proposer expression.

    Role-specific expressions win over the generic ``발의자`` form.  Exact
    full-name matching later prevents ``김민`` from matching ``김민석`` and
    avoids treating an ordinary mention of a legislator as a proposer filter.
    """

    representatives = _names_for_patterns(query, _REPRESENTATIVE_PATTERNS)
    co_proposers = _names_for_patterns(query, _CO_PROPOSER_PATTERNS)
    role_specific = {*representatives, *co_proposers}
    proposers = tuple(
        name
        for name in _names_for_patterns(query, _ANY_PROPOSER_PATTERNS)
        if name not in role_specific
    )
    return ProposerQueryScope(representatives, co_proposers, proposers)


def valid_member_name(value: str) -> bool:
    """Return whether *value* is an unambiguous Korean full-name token."""

    return bool(
        re.fullmatch(r"[가-힣]{2,5}", value)
        and value not in _INVALID_NAMES
        and not value.endswith(_INVALID_NAME_SUFFIXES)
    )


def _plausible_bare_name(value: str) -> bool:
    """Accept a role-only word as a member only when it is shaped like a name."""

    return (
        valid_member_name(value)
        and value[0] in _SURNAMES
        and not value.endswith(_NON_NAME_ENDINGS)
    )


def _names_for_patterns(
    query: str,
    patterns: tuple[re.Pattern[str], ...],
) -> tuple[str, ...]:
    located: list[tuple[int, str]] = []
    for pattern in patterns:
        for match in pattern.finditer(query):
            group = "bare" if "bare" in pattern.groupindex else "name"
            name = match.group(group)
            accepted = _plausible_bare_name(name) if group == "bare" else valid_member_name(name)
            if accepted:
                located.append((match.start(group), name))
    located.sort()
    return tuple(dict.fromkeys(name for _position, name in located))


__all__ = [
    "ProposerQueryScope",
    "extract_proposer_query_scope",
    "valid_member_name",
]
