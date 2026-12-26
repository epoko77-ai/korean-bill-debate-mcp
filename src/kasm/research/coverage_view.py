"""Coverage facts sized for a client instead of for the ledger.

The stored ledger names every single gap.  One broad committee sitting adds
thousands of them, repeated on each evidence axis, so a finished run used to
answer a status poll with millions of characters.  Clients receive each kind of
gap once: how many records it concerns, which axes it touches, what it means,
and one example.  Counts and hashes still bind the view to the stored ledger.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any

MAX_GAP_KINDS = 24
MAX_GAP_EXAMPLE_CHARACTERS = 200

# A second segment such as ``missing_bill`` narrows the kind; an identifier,
# number, or sentence in that position belongs to one record.
_KIND_SEGMENT = re.compile(r"[a-z]+(?:_[a-z]+)+")
_NESTED_KINDS = frozenset({"evidence_graph", "full_text_corpus"})

_MEANINGS: Mapping[str, str] = {
    "metadata_source_incomplete": "공식 목록을 끝까지 받지 못했습니다.",
    "bill_status_source_incomplete": "처리 상태 자료를 끝까지 받지 못했습니다.",
    "bill_metadata_rejected_rows": "형식이 맞지 않아 쓰지 못한 의안 목록 행입니다.",
    "meeting_metadata_rejected_rows": "형식이 맞지 않아 쓰지 못한 회의 목록 행입니다.",
    "bill_metadata_missing_date": "날짜가 없어 기간을 확인하지 못한 의안입니다.",
    "meeting_metadata_missing_date": "날짜가 없어 기간을 확인하지 못한 회의입니다.",
    "bill_metadata_missing_committee": "위원회 정보가 없는 의안입니다.",
    "meeting_metadata_missing_committee": "위원회 정보가 없는 회의입니다.",
    "requested_date_scope_not_fully_represented": "요청한 기간 일부를 조회하지 못했습니다.",
    "full_text_corpus:corpus_recall_provider_unconfigured": (
        "이 서버에는 모든 원문을 훑는 색인이 없습니다. 제목에 주제어가 없는 자료는 빠질 수 "
        "있습니다."
    ),
    "bill_full_text_candidate_universe_not_scanned": (
        "제목이 주제와 맞지 않아 고르지 않은 의안입니다. 본문은 열어 보지 않았습니다."
    ),
    "bill_summary_on_another_subject": (
        "제목에 주제어가 없어 제안이유를 읽어 본 의안입니다. 다른 주제라서 고르지 않았고 본문은 "
        "열어 보지 않았습니다."
    ),
    "bill_summary_not_read": (
        "제안이유를 시간 안에 읽지 못한 의안입니다. 주제와 맞는 법안이 남아 있을 수 있습니다."
    ),
    "meeting_full_text_candidate_universe_not_scanned": (
        "안건명이 주제와 맞지 않아 고르지 않은 회의입니다. 회의록은 열어 보지 않았습니다."
    ),
    "document_failed": "내려받거나 읽지 못한 원문입니다.",
    "bill_text_missing": "의안 원문을 찾지 못한 법안입니다.",
    "bill_document_discovery_failed": "의안 원문과 검토보고서 링크를 확인하지 못한 법안입니다.",
    "document_parse_warning": "원문 일부를 글자로 읽지 못했습니다(대개 빈 쪽이나 그림).",
    "page_aware_transcript_failed": "발언 단위로 나누지 못한 회의록입니다.",
    "transcript_no_speeches": "발언을 찾지 못한 회의록입니다.",
    "transcript_parse_gaps": (
        "발언자를 확정하지 못한 구간이 있는 회의록입니다. 예시의 끝 숫자는 구간 수입니다."
    ),
    "minutes_metadata_link_missing": "어느 회의의 것인지 연결하지 못한 회의록입니다.",
    "bill_status_missing": (
        "처리 상태 자료에 없는 법안입니다. 아직 처리되지 않은 법안도 여기에 들어갈 수 있습니다."
    ),
    "bill_status_conflict": "공식 자료끼리 처리 정보가 다른 법안입니다.",
    "evidence_graph:missing_bill": (
        "같은 회의 기록에 나오지만 조사 대상으로 고르지 않은 법안입니다. 대개 함께 상정된 다른 "
        "법안입니다."
    ),
    "evidence_graph:agenda_bill_unresolved": "의안번호가 적히지 않은 안건입니다.",
    "agenda_bill_title_missing": "안건명과 이름이 같은 조사 대상 법안이 없습니다.",
    "agenda_bill_title_ambiguous": "안건명이 여러 법안과 같아 하나로 정하지 못했습니다.",
    "evidence_graph:speech_agenda_unresolved": (
        "어느 안건에 대한 말인지 회의록에 적혀 있지 않은 발언입니다."
    ),
    "evidence_graph:speech_agenda_title_inferred": (
        "안건명으로만 이어진 발언입니다. 그 법안에 대한 말인지 내용으로 확인해야 합니다."
    ),
    "speech_agenda_title_inferred_unresolved": (
        "안건명으로만 이어진 발언입니다. 그 법안에 대한 말인지 내용으로 확인해야 합니다."
    ),
    "speech_agenda_title_ambiguous": "안건명이 같은 안건이 여럿이라 하나로 정하지 못한 발언입니다.",
}

# These say how records of a checked sitting relate to each other.  They are
# the bulk of a ledger but never a source that was left unread, so they follow
# the gaps a reader has to know about.
_LINKING_KINDS = frozenset(
    kind
    for kind in _MEANINGS
    if kind.startswith(("evidence_graph:", "agenda_bill_title_", "speech_agenda_title_"))
)


_LIST_KINDS = frozenset(
    {
        "metadata_source_incomplete",
        "bill_metadata_rejected_rows",
        "meeting_metadata_rejected_rows",
        "bill_metadata_missing_date",
        "meeting_metadata_missing_date",
        "bill_metadata_missing_committee",
        "meeting_metadata_missing_committee",
        "requested_date_scope_not_fully_represented",
    }
)
_DOCUMENT_KINDS = frozenset(
    {
        "document_failed",
        "bill_text_missing",
        "bill_document_discovery_failed",
        "page_aware_transcript_failed",
        "transcript_no_speeches",
        "minutes_metadata_link_missing",
    }
)

# One line of these kinds stands for many records and ends with their number.
# Other kinds may end with a number too, but there it is a bill number.
_COUNTED_KINDS = frozenset(
    {
        "bill_metadata_rejected_rows",
        "meeting_metadata_rejected_rows",
        "bill_metadata_missing_date",
        "meeting_metadata_missing_date",
        "bill_metadata_missing_committee",
        "meeting_metadata_missing_committee",
        "bill_full_text_candidate_universe_not_scanned",
        "bill_summary_on_another_subject",
        "bill_summary_not_read",
        "meeting_full_text_candidate_universe_not_scanned",
        "full_text_corpus:corpus_candidate_work_missing",
    }
)


def gap_kind(reason: str) -> str:
    """Return the part of a gap reason that is shared by its whole kind."""

    head, separator, rest = reason.partition(":")
    if separator and head in _NESTED_KINDS:
        nested = rest.partition(":")[0]
        if _KIND_SEGMENT.fullmatch(nested):
            return f"{head}:{nested}"
    return _clipped(head.strip())


def public_coverage(coverage: Mapping[str, Any]) -> dict[str, Any]:
    """Replace per-record gap strings with one accounted line for each kind."""

    evidence = coverage.get("evidence")
    if not isinstance(evidence, Mapping):
        return dict(coverage)

    axes: dict[str, Any] = {}
    kinds: dict[str, _GapKind] = {}
    for name, entry in evidence.items():
        if not isinstance(entry, Mapping) or not isinstance(
            entry.get("gap_reasons"), (list, tuple)
        ):
            axes[name] = entry
            continue
        reasons = [str(reason) for reason in entry["gap_reasons"]]
        axis = {key: value for key, value in entry.items() if key != "gap_reasons"}
        axis["gap_reason_count"] = len(reasons)
        axis["gap_reasons_hash"] = _reasons_hash(reasons)
        axes[name] = axis
        for reason in reasons:
            kinds.setdefault(gap_kind(reason), _GapKind()).add(name, reason)

    ordered = sorted(
        kinds.items(),
        key=lambda item: (item[0] in _LINKING_KINDS, -item[1].records(item[0]), item[0]),
    )
    shown = ordered[:MAX_GAP_KINDS]
    hidden = ordered[MAX_GAP_KINDS:]
    return {
        **coverage,
        "levels": _levels(axes, kinds),
        "evidence": axes,
        "gap_summary": [kind.to_dict(name) for name, kind in shown],
        "gap_kinds_not_shown": len(hidden),
        "gap_records_not_shown": sum(kind.records(name) for name, kind in hidden),
    }


def _levels(axes: Mapping[str, Any], kinds: Mapping[str, _GapKind]) -> dict[str, Any]:
    """Say what is complete and what is not, instead of one "partial" for everything.

    A topic search can finish the official lists and every document it selected. It cannot
    open the tens of thousands of documents whose title names something else, so the ledger
    as a whole never becomes complete, however well the rest went.
    """

    pending = any(
        isinstance(axis, Mapping) and bool(axis.get("pending_count")) for axis in axes.values()
    )

    def records(names: frozenset[str]) -> dict[str, int]:
        return {name: kinds[name].records(name) for name in kinds if name in names}

    matched = any(
        isinstance(axis, Mapping) and bool(axis.get("matched_count")) for axis in axes.values()
    )
    lists, documents = records(_LIST_KINDS), records(_DOCUMENT_KINDS)
    unopened = {
        label: kinds[name].records(name) if name in kinds else 0
        for label, name in (
            ("bills", "bill_full_text_candidate_universe_not_scanned"),
            ("meetings", "meeting_full_text_candidate_universe_not_scanned"),
        )
    }
    by_summary = {
        name: kinds[name].records(name) if name in kinds else 0
        for name in ("bill_summary_on_another_subject", "bill_summary_not_read")
    }
    checked, not_read = by_summary.values()
    unopened["bills"] += checked
    return {
        "official_lists": {
            "complete": not pending and not lists,
            "meaning_ko": "의안·회의 공식 목록을 끝까지 받아 제목과 안건명을 모두 대조했는지",
            **({"gaps": lists} if lists else {}),
        },
        "selected_documents": {
            "complete": matched and not pending and not documents,
            "meaning_ko": (
                "주제와 맞아 고른 의안 원문·검토보고서·회의록을 모두 읽었는지"
                if matched or pending
                else "제목이나 안건명이 주제와 맞는 의안과 회의가 없어 읽은 원문이 없습니다. "
                "질문에 법률 이름이나 소관 위원회를 넣으면 다시 찾습니다. 위원회를 넣으면 그 "
                "위원회의 국정감사까지 읽습니다."
            ),
            **({"gaps": documents} if documents else {}),
        },
        "documents_with_other_titles": {
            "complete": not pending and not any(unopened.values()),
            "meaning_ko": "제목이나 안건명에 주제어가 없는 자료의 본문까지 열어 보았는지",
            "not_opened": unopened,
        },
        **(
            {
                "bill_summaries": {
                    "complete": not not_read,
                    "meaning_ko": (
                        "제목에 주제어가 없는 소관 위원회 의안의 제안이유를 모두 읽었는지"
                    ),
                    "read_on_another_subject": checked,
                    "not_read": not_read,
                }
            }
            if checked or not_read
            else {}
        ),
    }


class _GapKind:
    __slots__ = ("axes", "reasons")

    def __init__(self) -> None:
        # Dictionaries keep first-seen order, so the example and the axis list
        # are the same for every read of one ledger.
        self.axes: dict[str, None] = {}
        self.reasons: dict[str, None] = {}

    def add(self, axis: str, reason: str) -> None:
        self.axes[axis] = None
        self.reasons[reason] = None

    def records(self, name: str) -> int:
        if name not in _COUNTED_KINDS:
            return len(self.reasons)
        tails = (reason.rpartition(":")[2] for reason in self.reasons)
        return sum(int(tail) if tail.isdecimal() else 1 for tail in tails)

    def to_dict(self, name: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "kind": name,
            "records": self.records(name),
            "affects": list(self.axes),
        }
        meaning = _MEANINGS.get(name)
        if meaning is not None:
            payload["meaning_ko"] = meaning
        example = _clipped(next(iter(self.reasons)))
        if example != name and name not in _COUNTED_KINDS:
            payload["example"] = example
        return payload


def _clipped(value: str) -> str:
    if len(value) <= MAX_GAP_EXAMPLE_CHARACTERS:
        return value
    return value[: MAX_GAP_EXAMPLE_CHARACTERS - 1] + "…"


def _reasons_hash(reasons: list[str]) -> str:
    # The overview manifest hashes the same list the same way, so a client can
    # check that both views describe one ledger.
    encoded = json.dumps(
        reasons, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()
    return hashlib.sha256(encoded).hexdigest()
