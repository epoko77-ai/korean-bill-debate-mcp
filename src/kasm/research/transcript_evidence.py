"""Page-aware transcript extraction for evidence-linked research."""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from kasm.adapters.korea.parser import (
    PARSER_VERSION,
    ParseFailure,
    parse_transcript,
)
from kasm.core.ids import speech_id
from kasm.core.models import Meeting, Speech, SpeechRelation
from kasm.core.relations import infer_question_answer_relations
from kasm.core.remarks import PAGE_HEADER

from .documents import OfficialDocumentKind, ParsedOfficialDocument

_PAGE_LOCATOR_VERSION = "whole-minutes-v1"
_PAGE_BREAK = "\n"


@dataclass(frozen=True, slots=True)
class TranscriptEvidence:
    """Every parsed speech and every unparsed source region from one PDF."""

    meeting_id: str
    document_url: str
    document_source_hash: str
    speeches: tuple[Speech, ...]
    relations: tuple[SpeechRelation, ...]
    failures: tuple[ParseFailure, ...]
    page_count: int
    source_characters: int
    speech_characters: int

    @property
    def complete_parse(self) -> bool:
        return not self.failures


def extract_transcript_evidence(
    meeting: Meeting,
    document: ParsedOfficialDocument,
) -> TranscriptEvidence:
    """Parse the complete minutes once and cite the pages that each speech stands on.

    Read one page at a time, the attendance list ends up in the last speech and nothing
    says which office a witness holds. The quick answers read the minutes the same way,
    so a speech has the same number, and therefore the same ID, in both.
    """

    if document.kind is not OfficialDocumentKind.MINUTES:
        raise ValueError("transcript evidence requires an official minutes document")
    if meeting.source_url != document.official_url:
        raise ValueError("minutes document URL does not match its meeting")

    pages = _Pages(document)
    parsed = parse_transcript(pages.text)
    speeches = tuple(
        Speech(
            id=speech_id(meeting.id, item.sequence),
            meeting_id=meeting.id,
            sequence=item.sequence,
            speaker_id=None,
            speaker_name=item.speaker_name,
            speaker_role=item.speaker_role,
            organization=item.organization,
            text=item.text,
            agenda=item.agenda,
            previous_speech_id=(
                speech_id(meeting.id, item.sequence - 1) if item.sequence > 1 else None
            ),
            next_speech_id=(
                speech_id(meeting.id, item.sequence + 1)
                if item.sequence < len(parsed.speeches)
                else None
            ),
            source_locator=pages.locator(item.source_locator),
            source_hash=document.source_hash,
            parser_version=(f"{PARSER_VERSION}+{document.parser_version}+{_PAGE_LOCATOR_VERSION}"),
        )
        for item in parsed.speeches
    )
    return TranscriptEvidence(
        meeting_id=meeting.id,
        document_url=document.official_url,
        document_source_hash=document.source_hash,
        speeches=speeches,
        relations=tuple(infer_question_answer_relations(speeches)),
        failures=tuple(
            replace(failure, source_locator=pages.locator(failure.source_locator) or "")
            for failure in parsed.failures
        ),
        page_count=len(document.segments),
        source_characters=len(document.full_text),
        speech_characters=sum(len(item.text) for item in speeches),
    )


class _Pages:
    """The pages of a document as one text, and the way back to each page."""

    def __init__(self, document: ParsedOfficialDocument) -> None:
        self._starts: list[int] = []
        self._segments = document.segments
        joined: list[str] = []
        position = 0
        for segment in document.segments:
            self._starts.append(position)
            joined.append(_blank_running_title(segment.text))
            position += len(segment.text) + len(_PAGE_BREAK)
        self.text = _PAGE_BREAK.join(joined)

    def locator(self, whole: str | None) -> str | None:
        """Turn "offset:120-980" of the whole text into "p.1:120-600|p.2:0-377"."""

        span = re.fullmatch(r"offset:(\d+)-(\d+)", whole or "")
        if span is None:
            return whole
        start, end = int(span[1]), int(span[2])
        parts = []
        for segment, first in zip(self._segments, self._starts, strict=True):
            begin, stop = max(start - first, 0), min(end - first, len(segment.text))
            if begin < stop and self.text[first + begin : first + stop].strip():
                parts.append(f"{segment.locator}:{begin}-{stop}")
        return "|".join(parts) or whole


def _blank_running_title(page: str) -> str:
    """Blank the title and number printed on every page; every position stays the same.

    The line break goes too: a sentence that runs over the page stays in one paragraph.
    """

    lines = page.splitlines(keepends=True)
    started = False
    for index, line in enumerate(lines):
        title = PAGE_HEADER.fullmatch(line.strip()) is not None
        if title or not (started or line.strip()):
            lines[index] = " " * len(line)
        started = started or not (title or not line.strip())
    return "".join(lines)


__all__ = ["TranscriptEvidence", "extract_transcript_evidence"]
