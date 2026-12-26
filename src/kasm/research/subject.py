"""What a research question is about, in the words that speakers use for it."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace

from kasm.audits import split_audit_question
from kasm.search.law_names import full_law_titles
from kasm.search.lexical import WORDS, query_terms
from kasm.search.terminology import LEGAL_TERMINOLOGY

from .relevance import is_generic_term, is_policy_action
from .request_scope import exhaustive_requested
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


def keep_subject(
    transcript: TranscriptEvidence, concepts: Sequence[Sequence[str]]
) -> TranscriptEvidence:
    """Keep the turns of an audit that are about the subject, with the turns around them.

    An audit has no agenda and one or two thousand turns, nearly all on something else.
    Sequence numbers and locators stay those of the complete minutes.
    """

    turns = transcript.speeches
    kept = {
        near
        for index, turn in enumerate(turns)
        if mentions(turn.text, concepts)
        for near in (index - 1, index, index + 1)
        if 0 <= near < len(turns)
    }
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


__all__ = ["keep_subject", "mentions", "subject_concepts"]
