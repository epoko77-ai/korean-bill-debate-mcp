"""Shape one issue search into an answer that a person can read.

The complete payload of an issue search is an audit record: the same remarks in several
arrays, ledgers of what was counted, and rules for the reader. It runs to 50,000-90,000
characters, of which about 4,000 are what was said. The digest keeps what an answer needs
(the bills, the remarks that matter, what was checked) and says how to open the rest.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Literal

from kasm.core.remarks import PAGE_HEADER, REASONING, remark_weight

DetailLevel = Literal["standard", "full", "audit"]

_STAGES: Final = {
    "subcommittee": "소위원회",
    "standing_committee": "상임위원회",
    "plenary": "본회의",
    "audit": "국정감사",
    "investigation": "국정조사",
    "hearing": "청문회",
}


@dataclass(frozen=True, slots=True)
class _Shape:
    remarks: int
    passage_chars: int
    # All passages together: many remarks get shorter passages, not a longer answer.
    total_chars: int
    listed: int
    guide: str


_HONESTY: Final = (
    "입장은 발언에 있는 것만 쓰고 발언자를 섞지 마세요. "
    "limits는 '논의가 없었다'가 아니라 '확인하지 못했다'로 쓰세요."
)
_SHAPES: Final = {
    "standard": _Shape(
        remarks=12,
        passage_chars=450,
        total_chars=12 * 450,
        listed=10,
        guide=(
            "읽기 좋은 길이로 정리해 답하세요. 보통 1,500자 안팎이고 쟁점이 많으면 조금 더 써도 "
            "됩니다. 순서: 결론 2~3문장, 법안과 처리 상태, 쟁점별 요점, 확인한 범위와 확인하지 "
            "못한 것. 쟁점마다 누가 언제 어떤 이유로 말했는지 쓰고, 핵심은 짧게 직접 인용해 "
            "회의록 링크를 붙이세요. 반대 의견이나 정부 답변이 있으면 빠뜨리지 마세요. "
            "끝에 더 볼 수 있는 것을 한 줄로 알려 주세요. " + _HONESTY
        ),
    ),
    "full": _Shape(
        remarks=48,
        passage_chars=900,
        total_chars=20_000,
        listed=20,
        guide=(
            "쟁점별로 묶어 자세히 답하세요. 주장과 이유, 반론이나 정부 답변, 결과를 회의록 "
            "링크와 함께 쓰고 같은 말은 합치세요. " + _HONESTY
        ),
    ),
}
_MIN_PASSAGE_CHARS: Final = 240
_SEARCH_PASSAGE_CHARS: Final = 450
_CONTEXT_CHARS: Final = 120
_LISTED_CHARS: Final = 60
_MIN_PER_STAGE: Final = 2
_MAX_PER_SPEAKER: Final = 3
_MAX_EVENTS: Final = 10

_SENTENCE_END: Final = re.compile(r"(?<=[.?!…])\s+")
_STANCE: Final = re.compile(r"반대|찬성|동의")
_NUMBERED: Final = re.compile(
    r"(?:첫째|둘째|셋째|넷째|다섯째|(?:첫|두|세|네|다섯)\s?번째|마지막으로)(?:는|로)?[,\s]"
)
_INVITED: Final = frozenset({"증인", "참고인", "진술인", "공술인"})
_JOINT: Final = "복수 의사일정"
_AGENDA_NUMBER: Final = re.compile(r"^(?:\d{1,3}\.\s*|의사일정 제\d+항~제\d+항\s*)")
_BILL_NUMBER_NOTE: Final = re.compile(r"\s*\(의안번호[^()]*\)?|\s*·{3,}.*$")
_TITLE_DATE: Final = re.compile(r"\s*\(\d{4}년 \d{2}월 \d{2}일\)$")


def build_issue_digest(
    payload: Mapping[str, Any], *, detail: Literal["standard", "full"], terms: Iterable[str]
) -> dict[str, Any]:
    """Return the readable form of an issue payload that already carries ``answer_brief``."""

    shape = _SHAPES[detail]
    stages = _mapping(_mapping(payload.get("answer_brief")).get("stages"))
    remarks = _remarks(payload, stages, tuple(terms))
    shown = _select(remarks, shape.remarks, by_rank=not payload.get("target_resolution"))
    shown_ids = {item.speech_id for item in shown}
    rest = [item for item in remarks if item.speech_id not in shown_ids]
    passage_chars = max(
        _MIN_PASSAGE_CHARS, min(shape.passage_chars, shape.total_chars // max(1, len(shown)))
    )
    checked = _checked(payload, stages, remarks)
    digest: dict[str, Any] = {
        "query": payload.get("query"),
        "searched_as": _searched_as(payload),
        "answer_guide": shape.guide,
        "bills": [_bill(item) for item in _mappings(payload.get("bills"))],
        "decisions": _decisions(payload),
        "discussions": _discussions(shown, stages, passage_chars),
        "checked": checked,
        "more": _more(
            payload,
            rest,
            shape.listed,
            detail=detail,
            unseen=sum(row["remarks_found"] for row in checked) - len(shown),
        ),
        "limits": [
            *_limits(payload),
            *(_joint_limits(shown) if payload.get("target_resolution") else ()),
        ],
    }
    return {name: value for name, value in digest.items() if value not in ([], {}, None)}


def build_speech_digest(payload: Mapping[str, Any], *, terms: Iterable[str]) -> dict[str, Any]:
    """Return the readable form of a speech search: what was said, by whom, and where.

    The complete results carry every speech in full, both neighbouring speeches in full, and
    the fields of the search index. Ten results came to about 20,000 characters.
    """

    asked = tuple(terms)
    rows = _mappings(payload.get("results"))
    results: list[dict[str, Any]] = []
    for row in rows:
        words = tuple(str(term) for term in row.get("matched_terms") or ()) or asked
        result = {
            "speech_id": row.get("speech_id"),
            "speaker": speaker_label(
                row.get("speaker"), row.get("speaker_role"), row.get("organization")
            ),
            "date": row.get("date"),
            "meeting": _TITLE_DATE.sub("", str(row.get("meeting") or row.get("committee") or "")),
            **_agenda(row.get("agenda")),
            "said": passage(str(row.get("text") or ""), words, _SEARCH_PASSAGE_CHARS),
            "official_source": row.get("official_source"),
        }
        if before := str(row.get("context_before") or ""):
            result["previous_remark"] = passage(before, words, _CONTEXT_CHARS)
        results.append({name: value for name, value in result.items() if value})
    pagination = _mapping(payload.get("research_pagination"))
    how = [
        "발언 전문은 get_speech(speech_id)",
        "앞뒤 문답은 get_speech_context(speech_id)",
        '검색 결과를 전문으로 모두 받으려면 search_speeches(같은 질문, detail="full")',
    ]
    more: dict[str, Any] = {}
    if (offset := pagination.get("next_minutes_offset")) is not None:
        more["unread_meetings"] = _unread(payload)
        more["next_minutes_offset"] = offset
        how.append("남은 회의는 search_speeches(같은 질문, minutes_offset=next_minutes_offset)")
    more["how"] = " / ".join(how)
    digest = {
        name: value
        for name, value in payload.items()
        if name not in {"results", "live_refresh", "research_pagination", "selection"}
    }
    digest["results"] = results
    digest["more"] = more
    digest["limits"] = [
        f"관련도가 높은 발언 {len(results)}건이며, 전체 목록이 아닙니다.",
        *_limits({**payload, "speeches": rows}),
    ]
    return digest


def speaker_label(name: Any, role: Any, organization: Any) -> str:
    """Name a speaker with the office they hold, as the minutes print it.

    A minister who testifies is a 증인 in the debate and holds an office in the attendance list.
    """

    person = str(name or "발언자 미상")
    title = re.sub(r"\s+", "", str(role or ""))
    office = " ".join(str(organization or "").split())
    if not office:
        return f"{person}({title})" if title else person
    if title in _INVITED:
        return f"{person}({title}·{office})"
    if title and not _letters(office).endswith(title):
        office += title
    return f"{person}({office})"


def _agenda(value: Any) -> dict[str, str]:
    """Return the bill under discussion, when the minutes single one out."""

    agenda = str(value or "")
    if agenda.startswith(_JOINT):
        return {}
    title = _AGENDA_NUMBER.sub("", agenda)
    title = _BILL_NUMBER_NOTE.sub("", title).strip()
    return {"agenda": title} if title else {}


def _unread(payload: Mapping[str, Any]) -> int:
    """Return how many of the meetings that were found have not been read."""

    return max(
        _integer(_mapping(payload.get(name)).get("unselected_candidate_count"))
        for name in ("research_pagination", "live_refresh")
    )


def _joint_limits(shown: Sequence[_Remark]) -> list[str]:
    count = sum(str(item.evidence.get("agenda") or "").startswith(_JOINT) for item in shown)
    if not count:
        return []
    return [
        f"발언 {count}건은 여러 안건을 함께 다룬 자리에서 나와, 어느 법안에 대한 말인지 "
        "발언 내용으로 확인해야 합니다."
    ]


@dataclass(frozen=True, slots=True)
class _Remark:
    speech_id: str
    stage: str
    evidence: Mapping[str, Any]
    text: str
    terms: tuple[str, ...]
    rank: int
    weight: float
    elsewhere: bool = False

    @property
    def speaker(self) -> str:
        return speaker_label(
            self.evidence.get("speaker"),
            self.evidence.get("role"),
            self.evidence.get("organization"),
        )


def _remarks(
    payload: Mapping[str, Any], stages: Mapping[str, Any], terms: tuple[str, ...]
) -> list[_Remark]:
    """List each remark that can support a claim once, with its complete text when present."""

    # A chair puts the bill to the vote by its title and says nothing else about it.
    titles = tuple(
        str(bill.get("name") or "").partition("(")[0] for bill in _mappings(payload.get("bills"))
    )
    # The words matched for a named measure include its agenda, not only what was said.
    named = bool(payload.get("target_resolution"))
    rows = _mappings(payload.get("speeches"))
    for thread in _mappings(payload.get("discussion_threads")):
        rows = [*rows, *_mappings(thread.get("turns"))]
    texts: dict[str, str] = {}
    matched: dict[str, tuple[str, ...]] = {}
    rank: dict[str, int] = {}
    for row in rows:
        speech_id = str(row.get("speech_id") or "")
        text = str(row.get("text") or "")
        if len(text) > len(texts.get(speech_id, "")):
            texts[speech_id] = text
        if row.get("matched_terms"):
            matched.setdefault(speech_id, tuple(str(term) for term in row["matched_terms"]))
        rank.setdefault(speech_id, len(rank))
    found: dict[str, _Remark] = {}
    for stage, value in stages.items():
        for item in _mappings(_mapping(value).get("evidence")):
            speech_id = str(item.get("speech_id") or item.get("evidence_id") or "")
            if item.get("evidence_use") != "direct_claim_evidence" or speech_id in found:
                continue
            text = texts.get(speech_id) or str(item.get("excerpt_verbatim") or "")
            words = (*(terms if named else matched.get(speech_id) or terms), *titles)
            # Several bills were on the table and nothing said points to the one asked for.
            elsewhere = (
                named
                and str(item.get("agenda") or "").startswith(_JOINT)
                and not any(_letters(word) in _letters(text) for word in words)
            )
            weight = 0.0 if elsewhere else remark_weight(text, str(item.get("role") or ""), words)
            found[speech_id] = _Remark(
                speech_id=speech_id,
                stage=str(stage),
                evidence=item,
                text=text,
                terms=words,
                rank=rank.get(speech_id, len(rank)),
                weight=weight,
                elsewhere=elsewhere,
            )
    return list(found.values())


def _select(remarks: Sequence[_Remark], limit: int, *, by_rank: bool) -> list[_Remark]:
    """Pick the leading remarks without dropping a stage or quoting one person throughout."""

    ordered = sorted(
        (item for item in remarks if not item.elsewhere),
        key=lambda item: (item.rank if by_rank else 0, -item.weight),
    )
    if len(ordered) <= limit:
        return ordered
    picked: list[_Remark] = []
    speakers: Counter[str] = Counter()

    def take(item: _Remark) -> None:
        picked.append(item)
        speakers[item.speaker] += 1

    for stage in dict.fromkeys(item.stage for item in ordered):
        for item in [item for item in ordered if item.stage == stage][:_MIN_PER_STAGE]:
            if len(picked) < limit:
                take(item)
    for capped in (True, False):
        for item in ordered:
            if len(picked) == limit:
                return picked
            if item not in picked and (not capped or speakers[item.speaker] < _MAX_PER_SPEAKER):
                take(item)
    return picked


def _discussions(
    shown: Iterable[_Remark], stages: Mapping[str, Any], passage_chars: int
) -> list[dict[str, Any]]:
    """Group remarks by meeting, so date, title and link are written once."""

    meetings: dict[str, dict[str, Any]] = {}
    in_order = sorted(
        shown,
        key=lambda item: (
            str(item.evidence.get("date") or ""),
            str(item.evidence.get("meeting_id") or ""),
            _integer(item.evidence.get("sequence")),
        ),
    )
    for item in in_order:
        citation = _mapping(item.evidence.get("citation"))
        meeting = meetings.setdefault(
            str(item.evidence.get("meeting_id") or citation.get("official_url") or item.speech_id),
            {
                "date": item.evidence.get("date"),
                "stage": _STAGES.get(item.stage, item.stage),
                "meeting": _TITLE_DATE.sub(
                    "", str(item.evidence.get("meeting") or item.evidence.get("committee") or "")
                ),
                "url": citation.get("official_url"),
                "remarks": [],
            },
        )
        meeting["remarks"].append(
            {
                "speaker": item.speaker,
                **_agenda(item.evidence.get("agenda")),
                "said": passage(item.text, item.terms, passage_chars),
                "speech_id": item.speech_id,
            }
        )
    return list(meetings.values())


def _checked(
    payload: Mapping[str, Any], stages: Mapping[str, Any], remarks: Iterable[_Remark]
) -> list[dict[str, Any]]:
    """Say per stage how many meetings were found and read, and how many remarks they gave."""

    requested = {str(value) for value in payload.get("requested_stages") or ()}
    ledger = _mapping(
        _mapping(_mapping(payload.get("answer_brief")).get("evidence_ledger")).get("by_stage")
    )
    spoken = Counter(item.stage for item in remarks)
    rows: list[dict[str, Any]] = []
    for stage, value in stages.items():
        meetings = _mappings(_mapping(value).get("meetings"))
        if not meetings and stage not in requested:
            continue
        row: dict[str, Any] = {
            "stage": _STAGES.get(stage, stage),
            "meetings_found": len(meetings),
            # Minutes read for an earlier question are kept and searched, too.
            "meetings_read": len(meetings)
            if stage == "audit"
            else sum(item.get("full_text_loaded") is True for item in meetings),
            "remarks_found": max(
                spoken[stage], _integer(_mapping(ledger.get(stage)).get("discovered_count"))
            ),
        }
        state = str(_mapping(value).get("state") or "")
        if not spoken[stage] and state not in {"", "not_checked", "discussion_found"}:
            row["state"] = state
        rows.append(row)
    audits = _mapping(_mapping(payload.get("live_refresh")).get("audits"))
    if found := _integer(audits.get("found")):
        # The rows above count only the audits that were quoted.
        rows = [row for row in rows if row["stage"] != _STAGES["audit"]]
        rows.append(
            {
                "stage": _STAGES["audit"],
                "meetings_found": found,
                "meetings_read": _integer(audits.get("read")),
                "remarks_found": max(
                    spoken["audit"],
                    _integer(_mapping(ledger.get("audit")).get("discovered_count")),
                ),
            }
        )
    return rows


def _more(
    payload: Mapping[str, Any],
    rest: Sequence[_Remark],
    listed: int,
    *,
    detail: str,
    unseen: int,
) -> dict[str, Any]:
    """Name what was left out and the call that opens it."""

    more: dict[str, Any] = {}
    how = [
        "발언 전문은 get_speech(speech_id)",
        "앞뒤 문답은 get_speech_context(speech_id)",
        "검토보고서는 get_bill_status(의안번호)",
    ]
    if rest or unseen > 0:
        more["remarks_not_shown"] = max(len(rest), unseen)
        more["remarks"] = [
            {
                "speaker": item.speaker,
                "date": item.evidence.get("date"),
                "about": passage(item.text, item.terms, _LISTED_CHARS),
                "speech_id": item.speech_id,
            }
            for item in sorted(rest, key=lambda item: -item.weight)[:listed]
        ]
        if detail == "standard":
            how.append('발언을 모두 보려면 explore_issue(같은 질문, detail="full")')
    summaries = _mapping(_mapping(payload.get("live_refresh")).get("bill_summaries"))
    listed_bills = {item.get("bill_no") for item in _mappings(payload.get("bills"))}
    if bills := [str(item) for item in summaries.get("found") or () if item not in listed_bills]:
        more["bills_not_shown"] = bills
    pagination = _mapping(payload.get("research_pagination"))
    offset = pagination.get("next_minutes_offset")
    if offset is not None:
        more["unread_meetings"] = _unread(payload)
        more["next_minutes_offset"] = offset
        how.append("남은 회의는 explore_issue(같은 질문, minutes_offset=next_minutes_offset)")
    more["how"] = " / ".join(how)
    return more


def _searched_as(payload: Mapping[str, Any]) -> str | None:
    """Name the Korean words searched for when the question was put differently."""

    searched = payload.get("search_query_ko")
    return str(searched) if searched and searched != payload.get("query") else None


def _bill(item: Mapping[str, Any]) -> dict[str, Any]:
    status = str(item.get("progress") or item.get("status") or item.get("process_result") or "")
    processed = item.get("processed_at")
    if processed and not item.get("progress"):
        status = f"{status}({processed})"
    row = {
        "bill_no": item.get("bill_no"),
        "name": item.get("name") or item.get("bill_name"),
        "proposer": item.get("proposer"),
        "proposed_at": item.get("proposed_at"),
        "status": status,
        # Present when the title does not say what the bill is about.
        "purpose": item.get("purpose"),
        "url": item.get("official_url") or item.get("source_url"),
    }
    return {name: value for name, value in row.items() if value}


def _decisions(payload: Mapping[str, Any]) -> list[dict[str, Any]]:
    """List the dated decisions on a named measure, or on the version that merged the bills.

    Elsewhere the status of each bill says enough.
    """

    if not payload.get("target_resolution"):
        return [dict(item) for item in _mappings(payload.get("merged_decisions"))]
    processing = _mapping(_mapping(payload.get("answer_brief")).get("processing"))
    rows: dict[tuple[str, ...], dict[str, Any]] = {}
    for item in _mappings(processing.get("timeline")):
        if item.get("event_type") in {"bill_proposed", "debate"}:
            continue
        row = {
            "date": item.get("date"),
            "bill_no": item.get("bill_no"),
            "event": item.get("detail") or item.get("title"),
        }
        kept = {name: value for name, value in row.items() if value}
        rows.setdefault(tuple(str(value) for value in kept.values()), kept)
    return list(rows.values())[-_MAX_EVENTS:]


def _limits(payload: Mapping[str, Any]) -> list[str]:
    """State in plain words what this answer does not cover."""

    refresh = _mapping(payload.get("live_refresh"))
    limits: list[str] = []
    if _mapping(payload.get("compatibility")).get("entrypoint") == "start_research":
        limits.append(
            "전수조사가 아니라 핵심만 찾은 결과입니다. "
            "전체 조사는 질문에 '전건'이나 '빠짐없이'를 넣어 요청하면 시작합니다."
        )
    limits += [
        str(item["instruction"])
        for item in _mappings(payload.get("law_name_resolution"))
        if item.get("instruction")
    ]
    validation = _mapping(payload.get("bill_number_validation"))
    if validation and validation.get("exact_match") is not True:
        matched = {str(value) for value in validation.get("matched") or ()}
        missing = [str(value) for value in validation.get("requested") or ()]
        numbers = ", ".join(value for value in missing if value not in matched)
        limits.append(f"의안번호 {numbers}은(는) 공식 자료에서 찾지 못했습니다.")
    if words := [str(value) for value in refresh.get("unmatched_subject_terms") or ()]:
        limits.append(
            f"'{', '.join(words)}'이(가) 들어간 의안명이나 발언을 찾지 못했습니다. "
            "정식 법안명이나 다른 표현으로 다시 찾아볼 수 있습니다."
        )
    scope = _mapping(refresh.get("temporal_scope"))
    basis = scope.get("candidate_basis")
    by_agenda = basis == "agenda_title_topic"
    unread = _unread(payload)
    if unread and (by_agenda or payload.get("target_resolution")):
        limits.append(f"찾은 회의 중 {unread}건은 아직 읽지 않았습니다.")
    elif unread and basis != "audits_of_committee":
        names = "·".join(str(name) for name in scope.get("committees_in_charge") or ())
        limits.append(
            f"안건명에 주제어가 있는 회의가 없어 {names + ' ' if names else ''}최근 회의 일부만 "
            "읽었습니다."
        )
    if failed := _integer(refresh.get("minutes_failures")):
        limits.append(f"회의록 {failed}건은 내려받지 못했습니다.")
    if refresh.get("deadline_exceeded"):
        limits.append("시간 제한으로 조회를 일부 마치지 못했습니다.")
    read = _integer(refresh.get("checked_candidate_count"))
    if read and not payload.get("speeches") and not payload.get("discussion_threads"):
        limits.append(f"읽은 회의록 {read}건에 이 주제를 다룬 발언이 없습니다.")
    summaries = _mapping(refresh.get("bill_summaries"))
    limits += _summary_limits(summaries)
    if by_agenda and summaries.get("found"):
        limits.append(
            "이 법안들이 안건에 오른 회의를 찾았습니다. 다른 안건에서 나온 발언은 빠질 수 있습니다."
        )
    elif by_agenda:
        limits.append(
            "안건명에 주제어가 있는 회의를 찾았습니다. 다른 안건에서 나온 발언은 빠질 수 있습니다."
        )
    stages = _mapping(_mapping(payload.get("answer_brief")).get("stages"))
    quoted = len(_mappings(_mapping(stages.get("audit")).get("meetings")))
    limits += _audit_limits(_mapping(refresh.get("audits")), quoted)
    committees = _mapping(payload.get("committee_scope"))
    if committees and committees.get("complete") is not True:
        limits.append(f"요청한 위원회 중 {committees.get('applied')}만 찾아봤습니다.")
    return limits


def _summary_limits(summaries: Mapping[str, Any]) -> list[str]:
    """Say how bills were found whose titles do not name the subject."""

    considered, unread = _integer(summaries.get("considered")), _integer(summaries.get("unread"))
    if summaries and not summaries.get("committees"):
        return [
            "소관 위원회를 정하지 못해 제목에 주제어가 없는 법안은 찾지 못했습니다. "
            "committees에 위원회 이름을 넣으면 제안이유를 읽고 찾습니다."
        ]
    if not considered:
        return []
    names = "·".join(str(name) for name in summaries.get("committees") or ())
    titled = _integer(summaries.get("titled"))
    found = max(0, len(summaries.get("found") or ()) - titled)
    read = (
        f"{names} 법안 {considered:,}건 가운데 {considered - unread:,}건의 제안이유를 읽고"
        if unread
        else f"{names} 법안 {considered:,}건의 제안이유를 모두 읽고"
    )
    limits = [
        f"제목에 주제어가 있는 법안이 {titled}건뿐이라 {read} "
        + (f"{found}건을 더 찾았습니다." if found else "찾았지만 더 나오지 않았습니다.")
        if titled
        else f"제목에 주제어가 있는 법안이 없어 {read} "
        + (f"{found}건을 골랐습니다." if found else "찾았지만 이 주제의 법안이 없었습니다.")
    ]
    if unread and summaries.get("daily_limit"):
        limits.append(
            f"오늘 이 API 키로 부를 수 있는 횟수를 다 써서 제안이유 {unread:,}건은 읽지 "
            "못했습니다. 내일 같은 질문을 다시 하면 이어서 읽습니다."
        )
    elif unread:
        limits.append(
            f"제안이유 {unread:,}건은 아직 읽지 못했습니다. 같은 질문을 다시 하면 이어서 읽습니다."
        )
    return limits


def _audit_limits(audits: Mapping[str, Any], quoted: int) -> list[str]:
    """Say how many audits of the committee were read; an audit has no agenda to search.

    *quoted* audits were read for an earlier question when this one read none.
    """

    if quoted and not _integer(audits.get("found")):
        return [
            f"국정감사 회의록은 앞서 받아 둔 {quoted}건에서만 찾았습니다. "
            "질문에 '국정감사에서'를 넣으면 소관 위원회의 국정감사를 더 읽습니다."
        ]
    if not audits:
        return [
            "국정감사 회의록은 읽지 않았습니다. "
            "질문에 '국정감사에서'를 넣으면 소관 위원회의 국정감사 발언을 찾습니다."
        ]
    names = "·".join(str(name) for name in audits.get("committees") or ())
    if not names:
        return [
            "소관 위원회를 정하지 못해 국정감사 회의록은 읽지 않았습니다. "
            "committees에 위원회 이름을 넣으면 읽습니다."
        ]
    if audits.get("list_unavailable"):
        return ["국정감사 회의록 목록을 받지 못해 국정감사 발언은 확인하지 못했습니다."]
    found, read = _integer(audits.get("found")), _integer(audits.get("read"))
    if not found:
        return [f"{names}의 국정감사 회의록을 찾지 못했습니다."]
    if read < found:
        by_year = "'2025년 국정감사에서'처럼 연도를 넣으면 그해 회의록을 읽습니다."
        return [
            f"{names} 국정감사 회의록 {found}건 중 {read}건을 읽었습니다."
            + ("" if audits.get("years") else f" {by_year}")
        ]
    return []


def passage(text: str, terms: Iterable[str], limit: int) -> str:
    """Return the sentences of *text* that say most about *terms*, within *limit* characters.

    The words are the speaker's own. "…" marks a place where text was left out. Numbered
    reasons are kept together, in up to half as much room again: a speech against a bill
    that stops after "첫째" would lose the argument.
    """

    body = PAGE_HEADER.sub("\n", text)
    sentences = [
        cleaned
        for part in _SENTENCE_END.split(re.sub(r"\s*\n\s*", "\n", body))
        if (cleaned := part.strip())
    ]
    whole = " ".join(sentences)
    if len(whole) <= limit:
        return whole
    words = tuple(dict.fromkeys(_letters(term) for term in terms if term))
    room = limit - 4
    if points := _numbered_reasons(sentences, room + limit // 2):
        return _joined(sentences, points)
    letters = [_letters(sentence) for sentence in sentences]
    hits = [frozenset(word for word in words if word in value) for value in letters]
    reasons = [bool(REASONING.search(sentence)) for sentence in sentences]
    best: tuple[float, int, int] = (0.0, 0, 0)
    for first in range(len(sentences)):
        length = -1
        covered: frozenset[str] = frozenset()
        mentions = 0.0
        for last in range(first, len(sentences)):
            length += len(sentences[last]) + 1
            if length > room:
                break
            covered |= hits[last]
            mentions += min(2, len(hits[last])) + 0.5 * reasons[last]
            # A report on ten bills repeats "의약품"; the part on this one also has the others.
            score = 4 * len(covered) + mentions if covered else 0.5 * mentions
            if score > best[0]:
                best = (score, first, last + 1)
    _score, start, end = best
    strongest = max(range(len(sentences)), key=lambda index: (len(hits[index]), reasons[index]))
    in_window = frozenset().union(*hits[start:end]) if end else frozenset()
    if not end or len(hits[strongest]) > len(in_window):
        # The sentence that matters is longer than the whole passage may be.
        return _clip(whole, sentences[strongest], words, room)
    return _joined(sentences, range(start, end))


def _numbered_reasons(sentences: Sequence[str], room: int) -> list[int]:
    """Return the sentence that takes a side and those that open its reasons, or nothing."""

    openings = [index for index, value in enumerate(sentences) if _NUMBERED.match(value)]
    if len(openings) < 2:
        return []
    stance = [index for index in range(openings[0]) if _STANCE.search(sentences[index])][:1]
    if not stance:
        return []
    chosen: set[int] = set()
    used = 0
    for index in (*stance, *openings, *(index + 1 for index in openings)):
        if index >= len(sentences) or index in chosen:
            continue
        cost = len(sentences[index]) + 3
        if used + cost <= room:
            chosen.add(index)
            used += cost
    return sorted(chosen) if len(chosen.intersection(openings)) >= 2 else []


def _joined(sentences: Sequence[str], chosen: Iterable[int]) -> str:
    """Join the chosen sentences in order and mark every gap."""

    parts: list[str] = []
    previous = -1
    for index in chosen:
        if index != previous + 1:
            parts.append("…")
        parts.append(sentences[index])
        previous = index
    if previous + 1 < len(sentences):
        parts.append("…")
    return " ".join(parts)


def _letters(value: str) -> str:
    """Drop spacing: the minutes break lines inside words."""

    return re.sub(r"\s+", "", value)


def _clip(whole: str, sentence: str, words: tuple[str, ...], room: int) -> str:
    """Cut one long sentence around the first word that it shares with the question."""

    flat = sentence.replace("\n", " ")
    positions = [index for word in words if (index := flat.find(word)) >= 0]
    start = max(0, min(positions, default=0) - room // 3)
    if start:
        start = flat.find(" ", start) + 1
    cut = sentence[start : start + room]
    if start + room < len(sentence) and " " in cut:
        cut = cut[: cut.rfind(" ")]
    before = start > 0 or not whole.startswith(sentence)
    after = start + len(cut) < len(sentence) or not whole.endswith(sentence)
    return f"{'… ' if before else ''}{cut.strip()}{' …' if after else ''}"


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _mappings(value: Any) -> list[Mapping[str, Any]]:
    if not isinstance(value, list | tuple):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _integer(value: Any) -> int:
    return value if isinstance(value, int) else 0


__all__ = ["DetailLevel", "build_issue_digest", "build_speech_digest", "passage", "speaker_label"]
