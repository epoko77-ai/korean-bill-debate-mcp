"""Lossless projection of an answer payload before it is sent to an MCP client.

The payload repeats the same facts at several levels: a citation restates its row,
a turn restates its thread, and every unread candidate meeting carries a full record.
Only values that stay readable elsewhere in the same payload, and empty values, are
removed here. No evidence text is shortened; that is the response budget's job.
Short answers are left alone, so their long-standing shape does not change.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

_LARGE_PAYLOAD_BYTES = 48 * 1024
# The response budget may later shorten longer excerpts, so only shorter ones can
# stand in for the same text elsewhere.
_STABLE_EXCERPT_BYTES = {"direct_claim_evidence": 2400}
_STABLE_CONTEXT_BYTES = 800
_CITATION_ECHOES = ("speaker", "date", "meeting")
_ROW_ECHOES = {"official_source": "official_url", "source_locator": "source_locator"}
_THREAD_FIELDS = ("meeting_id", "date", "committee", "meeting_type", "meeting")
# Enough to name an unread meeting; its record returns once its minutes are read.
_UNREAD_MEETING_FIELDS = (
    "meeting_id",
    "date",
    "committee",
    "related_bill_numbers",
    "full_text_loaded",
    "evidence_state",
)


def compact_answer_transport(
    payload: dict[str, Any], *, threshold: int = _LARGE_PAYLOAD_BYTES
) -> None:
    """Remove empty and restated values from a payload larger than *threshold* bytes."""

    if len(json.dumps(payload, ensure_ascii=False, default=str).encode()) <= threshold:
        return
    brief = payload.get("answer_brief")
    quoted = _quoted_texts(brief)
    if isinstance(brief, dict):
        stages = brief.get("stages")
        for stage in stages.values() if isinstance(stages, Mapping) else ():
            if not isinstance(stage, dict):
                continue
            if isinstance(stage.get("evidence"), list):
                stage["evidence"] = [_compact_row(item) for item in stage["evidence"]]
            if isinstance(stage.get("meetings"), list):
                stage["meetings"] = [_compact_meeting(item) for item in stage["meetings"]]
        processing = brief.get("processing")
        timeline = payload.get("timeline")
        if timeline and isinstance(processing, Mapping) and processing.get("timeline") == timeline:
            payload.pop("timeline")
    if isinstance(payload.get("bills"), list):
        payload["bills"] = [
            _without_empty(item) if isinstance(item, Mapping) else item
            for item in payload["bills"]
        ]
    if isinstance(payload.get("speeches"), list):
        payload["speeches"] = [
            _compact_row(item, quoted=quoted) for item in payload["speeches"]
        ]
    if isinstance(payload.get("discussion_threads"), list):
        payload["discussion_threads"] = [
            _compact_thread(item, quoted) for item in payload["discussion_threads"]
        ]


def _normalized(value: Any) -> str:
    return "".join(str(value or "").split())


def _quoted_texts(brief: Any) -> dict[str, str]:
    """Map each speech that the brief quotes in full to its text."""

    stages = brief.get("stages") if isinstance(brief, Mapping) else None
    quoted: dict[str, str] = {}
    for stage in stages.values() if isinstance(stages, Mapping) else ():
        for item in (stage.get("evidence") or ()) if isinstance(stage, Mapping) else ():
            if not isinstance(item, Mapping) or item.get("excerpt_inline_complete") is not True:
                continue
            excerpt = str(item.get("excerpt_verbatim") or "")
            limit = _STABLE_EXCERPT_BYTES.get(
                str(item.get("evidence_use") or ""), _STABLE_CONTEXT_BYTES
            )
            if item.get("speech_id") and 0 < len(excerpt.encode()) <= limit:
                quoted[str(item["speech_id"])] = _normalized(excerpt)
    return quoted


def _without_empty(item: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in item.items() if value not in (None, "", [], {})}


def _compact_row(
    item: Any,
    *,
    stated: Mapping[str, Any] | None = None,
    quoted: Mapping[str, str] | None = None,
) -> Any:
    if not isinstance(item, Mapping):
        return item
    row = _without_empty(item)
    for field, id_field in (
        ("text", "speech_id"),
        ("context_before", "previous_speech_id"),
        ("context_after", "next_speech_id"),
    ):
        quote = (quoted or {}).get(str(row.get(id_field) or ""))
        if quote and isinstance(row.get(field), str) and _normalized(row[field]) == quote:
            del row[field]
            row.setdefault("quoted_in_answer_brief", []).append(field)
    citation = row.get("citation")
    if isinstance(citation, Mapping):
        for field, cited in _ROW_ECHOES.items():
            if field in row and row[field] == citation.get(cited):
                del row[field]
        row["citation"] = {
            key: value
            for key, value in citation.items()
            if not (key in _CITATION_ECHOES and row.get(key) == value)
        }
    for field in _THREAD_FIELDS if stated else ():
        if field in row and stated and row[field] == stated.get(field):
            del row[field]
    return row


def _compact_thread(item: Any, quoted: Mapping[str, str]) -> Any:
    if not isinstance(item, Mapping):
        return item
    thread = _without_empty(item)
    turns = thread.get("turns")
    if isinstance(turns, Iterable) and not isinstance(turns, str | bytes | Mapping):
        thread["turns"] = [_compact_row(turn, stated=thread, quoted=quoted) for turn in turns]
    return thread


def _compact_meeting(item: Any) -> Any:
    if not isinstance(item, Mapping):
        return item
    meeting = _without_empty(item)
    if item.get("full_text_loaded") is not False or not item.get("meeting_id"):
        return meeting
    return {key: meeting[key] for key in _UNREAD_MEETING_FIELDS if key in meeting}


__all__ = ["compact_answer_transport"]
