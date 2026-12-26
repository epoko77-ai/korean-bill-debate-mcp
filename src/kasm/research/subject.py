"""What a research question is about, in the words that speakers use for it."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import replace

from kasm.audits import split_audit_question
from kasm.search.law_names import full_law_titles
from kasm.search.lexical import WORDS, query_terms
from kasm.search.terminology import LEGAL_TERMINOLOGY

from .relevance import is_generic_term, is_policy_action, title_key
from .request_scope import exhaustive_requested
from .resolver import merged_title
from .transcript_evidence import TranscriptEvidence


def subject_concepts(query: str) -> tuple[tuple[str, ...], ...]:
    """Return the subjects of *query*, each with its reviewed names, the leading one first.

    A statute is known by the word that opens its title: 채용절차 stands for 채용절차의
    공정화에 관한 법률, while 공정화 also opens other laws.
    """

    query = split_audit_question(query)[0]
    titles = full_law_titles(query)
    concepts: dict[str, tuple[str, ...]] = {}
    for word in WORDS.findall(query):
        forms = query_terms(word)
        if (
            word[0].isdigit()
            or exhaustive_requested(word)
            or any(map(_names_no_subject, forms))
            or any(form.endswith("위원회") for form in (word, *forms))
        ):
            continue
        names = (form for form in LEGAL_TERMINOLOGY.surfaces(forms[-1]) if " " not in form)
        concepts.setdefault(LEGAL_TERMINOLOGY.canonicalize(forms[-1]), tuple(names))
    found = tuple(concepts.values())
    return found[:1] if titles else found


def _names_no_subject(form: str) -> bool:
    """Return whether *form* says what is wanted, or only that a law is meant (방지법)."""

    stem = re.sub(r"법안?$", "", form)
    return any(
        is_generic_term(part.casefold()) or is_policy_action(part) or part == "특별"
        for part in (form, stem)
        if part
    )


def mentions(text: str, concepts: Sequence[Sequence[str]]) -> bool:
    """Return whether *text* is about the subject: one of two words alone names another one."""

    letters = re.sub(r"\s+", "", text)
    named = sum(any(name in letters for name in names) for names in concepts)
    return named >= min(2, len(concepts)) and named > 0


# A summary closes with what the bill does: "이에 ... 하려는 것임(안 제34조)." Inside a
# sentence, "이에 맞추어" refers to something else.
_PURPOSE = re.compile(r"(?:^|[.\n])\s*(?:이에|따라서|그러므로)[,\s]")
_FEW_BILLS = 3
_SUMMARY_SENTENCE = re.compile(r"(?<=[임음함됨])\.\s+")


def bills_on_subject(summaries: Mapping[str, str], query: str) -> dict[str, int]:
    """Return the bills whose summary is about the subject of *query*, with its mentions.

    One mention can be background ("희귀질환으로 병원에 다녔으나"). A bill counts when the
    subject comes up again or stands in the sentence that says what the bill does.
    """

    concepts = subject_concepts(query)
    if not concepts:
        return {}
    # "간병비 급여화" is worth finding as 간병비 when hardly any bill has both words.
    found: dict[str, int] = {}
    for wanted in dict.fromkeys((concepts, concepts[:1])):
        if len(found) >= _FEW_BILLS:
            break
        found |= {
            number: count
            for number, text in summaries.items()
            if (count := _times_named(text, wanted))
            and (count > 1 or mentions(_PURPOSE.split(text)[-1], wanted))
        }
    return found


def _times_named(text: str, concepts: Sequence[Sequence[str]]) -> int:
    """Count the subject in *text*, or return 0 when the text is about something else."""

    if not mentions(text, concepts):
        return 0
    letters = re.sub(r"\s+", "", text)
    return max(sum(letters.count(name) for name in names) for names in concepts)


def purpose_of(summary: str, query: str, limit: int = 160) -> str:
    """Return the sentence of *summary* that says what the bill does, cut to *limit*.

    Where no sentence is marked as such, the first one about the subject of *query* stands in.
    """

    *before, said = _PURPOSE.split(summary)
    if not before:
        said = re.sub(r"^\s*제안\s?이유(?:\s*및\s*주요\s?내용)?\s", "", said)
        concepts = subject_concepts(query)
        sentences = _SUMMARY_SENTENCE.split(said)
        said = next((item for item in sentences if mentions(item, concepts)), said)
    said = " ".join(said.split())
    return said if len(said) <= limit else said[: limit - 1].rstrip() + "…"


def is_agenda_of(agenda: str, bills: Mapping[str, str]) -> bool | None:
    """Return whether an agenda item is one of *bills* (number to title), or None if it may be.

    "의사일정 제27항~제33항 의료법 일부개정법률안 7건" names the law but not which bills.
    """

    numbers = set(re.findall(r"(?<!\d)\d{7}(?!\d)", agenda))
    if numbers & bills.keys():
        return True
    titles = {title_key(title) for title in bills.values()}
    if merged := merged_title(agenda):
        return title_key(merged) in titles
    named = not numbers and any(title in title_key(agenda) for title in titles)
    return None if named else False


def keep_subject(
    transcript: TranscriptEvidence,
    concepts: Sequence[Sequence[str]],
    bills: Mapping[str, str] | None = None,
) -> TranscriptEvidence:
    """Keep the turns about the subject, with the turns around them.

    An audit has no agenda and one or two thousand turns, nearly all on something else. A
    committee that had *bills* on its agenda took many others the same day; there the whole
    deliberation of those bills is kept. Sequence numbers and locators stay those of the
    complete minutes.
    """

    turns = transcript.speeches
    on_subject = {index for index, turn in enumerate(turns) if mentions(turn.text, concepts)}
    mentioned_under = {turns[index].agenda for index in on_subject}
    whole_items = {
        agenda
        for agenda in {turn.agenda for turn in turns if turn.agenda}
        if (listed := is_agenda_of(agenda, bills or {}))
        or (listed is None and agenda in mentioned_under)
    }
    kept = {
        near
        for index in on_subject
        for near in (index - 1, index, index + 1)
        if 0 <= near < len(turns)
    } | {index for index, turn in enumerate(turns) if turn.agenda in whole_items}
    identifiers = {turns[index].id for index in kept}
    speeches = tuple(
        replace(
            turns[index],
            previous_speech_id=turns[index - 1].id if index - 1 in kept else None,
            next_speech_id=turns[index + 1].id if index + 1 in kept else None,
        )
        for index in sorted(kept)
    )
    return replace(
        transcript,
        speeches=speeches,
        relations=tuple(
            relation
            for relation in transcript.relations
            if {relation.source_speech_id, relation.target_speech_id} <= identifiers
        ),
        speech_characters=sum(len(turn.text) for turn in speeches),
    )


__all__ = [
    "bills_on_subject",
    "is_agenda_of",
    "keep_subject",
    "mentions",
    "purpose_of",
    "subject_concepts",
]
