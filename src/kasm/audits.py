"""Choose which audit (국정감사) minutes to read for a question.

An audit has no agenda, so its official row names only the committee and the date. A
committee audits its ministry on the first days, then the agencies, and closes with the
ministry again. Those days are read first because that is where a policy is discussed.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Final

from kasm.search.terminology import committee_names

_AUDIT: Final = re.compile(
    r"(?:(?<!\d)(?P<year>20\d{2})\s*년도?\s*)?(?:국정\s*감사|국감)"
    r"(?:\s*회의록)?(?:에서의|에서|에는|에선|때|의|은|는|을|를|과|와|이|도)?"
    r"(?:\s+(?:나온|나왔던|있었던|다룬|다뤄진|제기된|지적된|지적한|논의된|언급된|오간))?"
    r"(?=[\s,.?!]|$)"
)
_AUDIT_LAW: Final = re.compile(r"국정\s*감사\s*및\s*조사")
_MAX_COMMITTEES: Final = 2
# Which committee audits a subject when no bill title has it. Only words that belong to one
# committee are listed. They choose what to read and never narrow a search.
_SUBJECTS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    (
        "법제사법위원회",
        ("검찰", "법원", "공수처", "헌법재판소", "교정시설", "형사소송", "스토킹", "촉법소년")
        + ("공소시효", "변호사", "임대차"),
    ),
    (
        "정무위원회",
        ("가상자산", "금융위", "금감원", "은행", "공매도", "공정거래", "개인정보", "보훈")
        + ("중고거래", "가맹점", "온라인플랫폼", "보이스피싱", "실손보험"),
    ),
    (
        "재정경제기획위원회",
        ("세제", "소득세", "상속세", "법인세", "종합부동산세", "종부세", "금투세", "관세")
        + ("국세청", "담배"),
    ),
    (
        "교육위원회",
        ("학교폭력", "교권", "유치원", "사교육", "수능", "대입", "등록금", "늘봄", "교과서")
        + ("학자금", "학교급식"),
    ),
    (
        "과학기술정보방송통신위원회",
        ("통신비", "통신사", "단통법", "방송", "인공지능", "유심", "과학기술", "우주항공")
        + ("가짜뉴스", "허위조작정보", "알뜰폰"),
    ),
    ("외교통일위원회", ("북한", "통일부", "외교", "재외국민", "재외동포", "대사관", "영사")),
    ("국방위원회", ("병역", "군인", "장병", "방위산업", "국방", "예비군")),
    (
        "행정안전위원회",
        ("경찰", "소방", "지방자치", "지방세", "선거관리", "재난안전", "주민등록")
        + ("음주운전", "집회", "옥외광고"),
    ),
    (
        "문화체육관광위원회",
        ("축구협회", "체육회", "관광", "저작권", "게임", "웹툰", "국가유산")
        + ("암표", "공연", "출판"),
    ),
    (
        "농림축산식품해양수산위원회",
        ("양곡", "쌀값", "농업", "농민", "농협", "어업", "어민", "축산", "산림", "해양")
        + ("반려동물", "동물보호", "개식용", "유기견"),
    ),
    (
        "산업통상자원중소벤처기업위원회",
        ("전통시장", "소상공인", "자영업", "중소기업", "반도체", "특허", "온누리상품권")
        + ("대형마트", "새벽배송"),
    ),
    (
        "보건복지위원회",
        ("진료", "의료", "의대", "의사인력", "간호", "간병", "약국", "의약품", "건강보험")
        + ("국민연금", "연금개혁", "기초연금", "장애인", "아동수당", "저출생", "백신", "요양")
        + ("치매", "마약류", "문신", "탈모", "비급여", "응급실", "수술실"),
    ),
    (
        "기후에너지환경노동위원회",
        ("노동", "고용", "임금", "산업재해", "산재", "중대재해", "근로", "퇴직금", "채용")
        + ("온실가스", "미세먼지", "폐기물", "탄소중립")
        + ("노란봉투", "주휴수당", "직장내괴롭힘", "육아휴직", "정년연장", "일회용컵"),
    ),
    (
        "국토교통위원회",
        ("전세", "부동산", "주택", "재건축", "재개발", "철도", "공항", "택시", "교통", "건설")
        + ("층간소음", "싱크홀", "급발진"),
    ),
    ("성평등가족위원회", ("한부모", "양육비", "여성가족부", "성평등")),
)
STANDING_COMMITTEES: Final = tuple(name for name, _words in _SUBJECTS)


def split_audit_question(query: str) -> tuple[str, bool, tuple[int, ...]]:
    """Return the question without its audit wording, whether it had any, and the years named.

    "2025년 국정감사에서 비대면진료" asks about 비대면진료. Left in place, 국정감사 would be
    searched for as if it were the title of a bill.
    """

    if _AUDIT_LAW.search(query) or not (found := list(_AUDIT.finditer(query))):
        return query, False, ()
    rest = " ".join(_AUDIT.sub(" ", query).split())
    years = tuple(sorted({int(match["year"]) for match in found if match["year"]}))
    return (rest or query), True, years


def committees_of_bills(bills: Iterable[Mapping[str, Any]]) -> tuple[str, ...]:
    """Return the committees that handle most of *bills*, the most frequent first."""

    counted = Counter(str(bill["committee"]) for bill in bills if bill.get("committee"))
    return tuple(name for name, _count in counted.most_common(_MAX_COMMITTEES))


def committees_of_subject(query: str) -> tuple[str, ...]:
    """Return the committee that audits the subject of *query*, judged by its words.

    The longest word decides, because it says the most: 중대재해 before 건설. Two committees
    are returned when their words are equally long, and none when it could be any of them.
    """

    letters = "".join(query.split())
    longest = {
        committee: length
        for committee, words in _SUBJECTS
        if (length := max((len(word) for word in words if word in letters), default=0))
    }
    best = max(longest.values(), default=0)
    found = tuple(committee for committee, length in longest.items() if length == best)
    return found if len(found) <= _MAX_COMMITTEES else ()


def audits_to_read(
    rows: Iterable[Mapping[str, Any]],
    committees: Sequence[str],
    *,
    years: Sequence[int] = (),
    date_from: str | None = None,
    date_to: str | None = None,
) -> list[dict[str, Any]]:
    """Return the audits of *committees* within the scope, in the order to read them."""

    wanted = {name for committee in committees for name in committee_names(committee)}
    by_year: dict[tuple[str, str], dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in rows:
        held_on, url = str(row.get("CONF_DT") or "")[:10], str(row.get("DOWN_URL") or "")
        if (
            not url
            or row.get("CMIT_NM") not in wanted
            or (years and held_on[:4] not in {str(year) for year in years})
            or (date_from and held_on < date_from)
            or (date_to and held_on > date_to)
        ):
            continue
        by_year[(held_on[:4], str(row["CMIT_NM"]))].setdefault(url, dict(row))
    ranked: list[tuple[tuple[bool, int, int], dict[str, Any]]] = []
    for (year, _committee), sittings in by_year.items():
        days = sorted(sittings.values(), key=lambda row: str(row["CONF_DT"]))
        first = [days[-1], *days[1:3], days[0]]
        order = [*first, *reversed(days)]
        distinct = {str(row["DOWN_URL"]): row for row in order}
        ranked += [
            ((position > 2, -int(year), position), row)
            for position, row in enumerate(distinct.values())
        ]
    return [row for _key, row in sorted(ranked, key=lambda item: item[0])]


__all__ = [
    "STANDING_COMMITTEES",
    "audits_to_read",
    "committees_of_bills",
    "committees_of_subject",
    "split_audit_question",
]
