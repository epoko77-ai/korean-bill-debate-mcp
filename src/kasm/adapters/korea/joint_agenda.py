"""Follow which bill is under discussion when several are put on the table together.

The minutes print one block of agenda items and then hours of debate. Most of that debate is
about one item at a time, and the chair says which: "의사일정 제16항부터 제17항까지 의료기기법
일부개정법률안을 심사하겠습니다." Members refer to it as "이 법", so without this step their
remarks could not be told apart. A remark is only assigned to an item that was announced;
otherwise the whole block stays its agenda.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Final

from .normalizer import normalize_text

_LAW: Final = re.compile(
    r"^(?P<law>.+?(?:법률|법))\s*(?:일부\s*개정|전부\s*개정|폐지|제정)?\s*(?:법률)?안"
)
_CHAIR: Final = re.compile(r"위원장|의장")
_EXPERT: Final = re.compile(r"전문위원")
_SENTENCE_END: Final = re.compile(r"(?<=[.?!…])\s+")
# "의사일정 제10항부터 제12항까지", but not a paragraph of a statute: "제58조제5항", "안 제2항".
_ITEMS: Final = re.compile(
    r"(?<![조안법의\d])제?(?P<first>\d{1,3})항(?!제?\d)"
    r"(?:(?:부터|에서|내지|~)(?:의사일정)?제?(?P<last>\d{1,3})항)?"
)
_REVISION: Final = r"(?:(?:일부|전부)?개정|폐지)?(?:법률)?안"
_BILL: Final = re.compile(rf"(?:법률|법){_REVISION}")
_CHAIR_OPENS: Final = re.compile(
    r"(?:보고|설명)해?(?:주|하)|상정|(?:심사|논의|토론|검토)(?:를|을)?(?:하|시작|계속|이어|마저|다시)"
    r"|마무리|순서"
)
_EXPERT_OPENS: Final = re.compile(r"(?:보고|설명|말씀)(?:을|를)?드리")
_PAGE: Final = r"(?:\d+(?:페이지|쪽)(?:입니다)?[,.]?)?"
_CLOSES: Final = re.compile(
    r"가결|부결|의결하고자|의결하(?:도록|겠)|채택하|이의(?:가)?없|보류|계속(?:하여)?심사하(?:기로|도록)"
    r"|대안으로|종결|부의하지"
)
_Items = tuple[tuple[int, str], ...]


class JointAgenda:
    """The agenda items printed together before a debate, and the one now under discussion."""

    def __init__(
        self, items: Iterable[tuple[int, str]], earlier: Mapping[int, str] | None = None
    ) -> None:
        self._block: _Items = tuple(items)
        titles: dict[int, str] = {}
        repeated: set[int] = set()
        for number, title in self._block:
            if titles.setdefault(number, title) != title:
                repeated.add(number)
        # Two lists printed in a row use the same numbers for different bills.
        self._titles = {
            number: title for number, title in titles.items() if number not in repeated
        }
        # A chair also returns to a bill that was put aside: "아까 18항 마무리합시다."
        self._earlier = dict(earlier or {})
        self._current: _Items = ()

    @property
    def titles(self) -> dict[int, str]:
        """Return the title of each number printed so far."""

        return {**self._earlier, **self._titles}

    def agenda_of(self, role: str | None, text: str) -> str:
        """Return the agenda of the next remark, following the announcements in it."""

        chair = bool(_CHAIR.search(role or ""))
        if not chair and not _EXPERT.search(role or ""):
            return self._label(self._current or self._introduced(text))
        opens = _CHAIR_OPENS if chair else _EXPERT_OPENS
        announced: list[_Items] = []
        following = self._current
        for raw in _SENTENCE_END.split(text):
            sentence = re.sub(r"\s+", "", raw)
            closes = bool(chair and _CLOSES.search(sentence))
            if closes or opens.search(sentence):
                items = self._announced(sentence)
            else:
                items = None if chair else self._paper_on(sentence)
            if items is None:
                continue
            announced.append(items)
            following = () if closes else items
        if not announced:
            return self._label(self._current)
        # An expert who reports on one item after another leaves the choice to the chair.
        if chair or len(set(announced)) == 1:
            self._current = following
        return self._label(tuple(dict.fromkeys(item for items in announced for item in items)))

    def _announced(self, sentence: str) -> _Items | None:
        """Return the items a sentence names, or None when it names none."""

        numbers: set[int] = set()
        for match in _ITEMS.finditer(sentence):
            first = int(match["first"])
            numbers.update(range(first, int(match["last"] or first) + 1))
        names_bill = bool(_BILL.search(sentence))
        if numbers:
            for titles in (self._titles, self._earlier):
                found = tuple((number, titles[number]) for number in sorted(numbers & set(titles)))
                # The number and the name of the bill have to agree.
                if found and (
                    not names_bill or any(_law(title) in sentence for _, title in found)
                ):
                    return found
            return ()
        if not names_bill:
            return None
        # "다음은 의료법 일부개정법률안에 대해 보고드리겠습니다."
        laws = {_law(title) for title in self._titles.values()}
        named, rest = set(), sentence
        for law in sorted(laws, key=len, reverse=True):
            if re.search(re.escape(law) + _REVISION, rest):
                named.add(law)
                rest = rest.replace(law, "|")
        return tuple(item for item in self._titles.items() if _law(item[1]) in named) or None

    def _paper_on(self, sentence: str) -> _Items | None:
        """Return the items of the law whose working paper an expert opens.

        The chair may only have said "다음으로 갑시다". Then the expert names the next law in a
        sentence of its own: "담배사업법 보고자료입니다." or "65페이지, 수도법 개정법률안입니다."
        A law named inside a longer sentence is mostly a comparison with another item.
        """

        paper = rf"(?:(?:보고|심사)자료|{_REVISION})입니다[.]?"
        under_discussion = {_law(title) for _, title in self._current}
        for law in {_law(title) for title in self._titles.values()} - under_discussion:
            if re.fullmatch(_PAGE + re.escape(law) + paper, sentence):
                return tuple(item for item in self._titles.items() if _law(item[1]) == law)
        return None

    def _introduced(self, text: str) -> _Items:
        """Return the items of the one law whose bill a member names before any is called.

        "산업안전보건법 개정안 제안설명드리겠습니다." Naming a law alone is not enough: most
        such remarks are about how it is enforced, not about a bill.
        """

        found = self._announced(re.sub(r"\s+", "", text)) if _BILL.search(
            re.sub(r"\s+", "", text)
        ) else None
        return found if found and len({_law(title) for _, title in found}) == 1 else ()

    def _label(self, items: _Items) -> str:
        chosen = items or self._block
        first, last = chosen[0], chosen[-1]
        if len(chosen) == 1:
            return f"{first[0]}. {first[1]}"
        if len({_law(title) for _, title in chosen}) == 1 and _LAW.match(first[1]):
            title = first[1].partition("(")[0].strip()
            return f"의사일정 제{first[0]}항~제{last[0]}항 {title} {len(chosen)}건"
        return f"복수 의사일정 제{first[0]}항~제{last[0]}항 일괄 심사"


def _law(title: str) -> str:
    title = normalize_text(title)
    match = _LAW.match(title)
    return re.sub(r"\s+", "", match["law"] if match else title.partition("(")[0])


__all__ = ["JointAgenda"]
