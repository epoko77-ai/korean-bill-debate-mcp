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


__all__ = ["audits_to_read", "committees_of_bills", "split_audit_question"]
