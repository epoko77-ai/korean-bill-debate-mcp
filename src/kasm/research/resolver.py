"""Resolve every collected bill and meeting candidate against a research plan.

This stage is deliberately exhaustive.  It applies the deterministic relevance
contract to every normalized metadata record, preserves both positive and
negative decisions, and never imposes a top-N limit.  Paging belongs to the
result layer after the complete candidate set has been resolved.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from kasm.adapters.korea.sources import MeetingSource, classify_meeting
from kasm.audits import committees_of_subject, split_audit_question
from kasm.search.law_names import full_law_titles
from kasm.search.terminology import committee_names

from .collector import MetadataCollection, MetadataKind
from .planner import ResearchPlan
from .relevance import (
    DEFAULT_MINIMUM_SCORE,
    RelevanceCriteria,
    RelevanceResult,
    candidate_bill_numbers,
    evaluate_candidate,
    rank_relevance_results,
    title_key,
)

# Audits are long. Only the committees that handle a real share of the bills are read.
_MAX_AUDITED_COMMITTEES = 2
_MIN_AUDITED_SHARE = 0.2


# The title said nothing of the subject; these say what the bill's summary added to that.
SUMMARY_ON_ANOTHER_SUBJECT = "summary_on_another_subject"
SUMMARY_NOT_READ = "summary_not_read"
# Why a meeting was accepted for such a bill. Its other agenda items are on other subjects.
_AGENDA_OF_BILL = "agenda_of_bill_by_summary:"


# Meeting rows that have been put together start with the bill number: "2214616 56. 의료법 ...".
_MERGED = re.compile(r"(?:\d{7}\s+)?(?:\d{1,3}\.\s*)?(?P<title>[^()]+?)\s*\(대안\)")


class ExactBillNotFoundError(ValueError):
    """Raised when an explicitly requested bill is absent from full metadata."""

    def __init__(self, missing_bill_numbers: Sequence[str]) -> None:
        self.missing_bill_numbers = tuple(sorted(set(missing_bill_numbers)))
        numbers = ", ".join(self.missing_bill_numbers)
        super().__init__(
            f"exact requested bill number is absent from collected metadata: {numbers}"
        )


@dataclass(frozen=True, slots=True)
class CandidateDecision:
    """Auditable resolution of one complete metadata candidate."""

    kind: MetadataKind
    candidate_id: str
    accepted: bool
    score: int
    match_reasons: tuple[str, ...]
    rejection_reasons: tuple[str, ...]
    candidate: Mapping[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "candidate_id": self.candidate_id,
            "accepted": self.accepted,
            "score": self.score,
            "match_reasons": list(self.match_reasons),
            "rejection_reasons": list(self.rejection_reasons),
            "candidate": dict(self.candidate),
        }


@dataclass(frozen=True, slots=True)
class CandidateSetResolution:
    """Complete accounting for one bill or meeting candidate family."""

    kind: MetadataKind
    decisions: tuple[CandidateDecision, ...]
    accepted: tuple[CandidateDecision, ...]

    def __post_init__(self) -> None:
        identifiers = tuple(item.candidate_id for item in self.decisions)
        if len(identifiers) != len(set(identifiers)):
            raise ValueError(f"{self.kind.value} candidate ids must be unique")
        if any(item.kind is not self.kind for item in (*self.decisions, *self.accepted)):
            raise ValueError("candidate resolution contains the wrong metadata kind")
        accepted_ids = tuple(item.candidate_id for item in self.accepted)
        decision_by_id = {item.candidate_id: item for item in self.decisions}
        if len(accepted_ids) != len(set(accepted_ids)) or any(
            identifier not in decision_by_id for identifier in accepted_ids
        ):
            raise ValueError("accepted candidates must be unique resolved candidates")
        if any(not item.accepted for item in self.accepted):
            raise ValueError("accepted candidates must carry an accepted decision")
        if set(accepted_ids) != {item.candidate_id for item in self.decisions if item.accepted}:
            raise ValueError("accepted candidates must include every accepted decision")

    @property
    def total_candidates(self) -> int:
        return len(self.decisions)

    @property
    def accepted_count(self) -> int:
        return len(self.accepted)

    @property
    def rejected_count(self) -> int:
        return self.total_candidates - self.accepted_count

    @property
    def rejection_reason_counts(self) -> tuple[tuple[str, int], ...]:
        counts = Counter(
            reason
            for decision in self.decisions
            if not decision.accepted
            for reason in decision.rejection_reasons
        )
        return tuple(sorted(counts.items()))

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "total_candidates": self.total_candidates,
            "accepted_count": self.accepted_count,
            "rejected_count": self.rejected_count,
            "rejection_reason_counts": dict(self.rejection_reason_counts),
            # Ranking is complete, not paged or truncated.  The explicit IDs
            # make this observable without duplicating every candidate payload.
            "accepted_candidate_ids": [item.candidate_id for item in self.accepted],
            "decisions": [item.to_dict() for item in self.decisions],
        }


@dataclass(frozen=True, slots=True)
class MetadataResolution:
    """Complete deterministic resolution of one metadata snapshot."""

    query: str
    source_hash: str
    criteria: RelevanceCriteria
    bills: CandidateSetResolution
    meetings: CandidateSetResolution

    def __post_init__(self) -> None:
        if self.bills.kind is not MetadataKind.BILL:
            raise ValueError("bills resolution must contain bill candidates")
        if self.meetings.kind is not MetadataKind.MEETING:
            raise ValueError("meetings resolution must contain meeting candidates")

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "source_hash": self.source_hash,
            "criteria": {
                "bill_numbers": list(self.criteria.bill_numbers),
                "statute_terms": list(self.criteria.statute_terms),
                "issue_terms": list(self.criteria.issue_terms),
                "related_statute_terms": list(self.criteria.related_statute_terms),
                "related_issue_terms": list(self.criteria.related_issue_terms),
                "committees": list(self.criteria.committees),
                "representative_proposer_names": list(self.criteria.representative_proposer_names),
                "co_proposer_names": list(self.criteria.co_proposer_names),
                "proposer_names": list(self.criteria.proposer_names),
                "date_from": (
                    self.criteria.date_from.isoformat() if self.criteria.date_from else None
                ),
                "date_to": (self.criteria.date_to.isoformat() if self.criteria.date_to else None),
                "bill_date_basis": self.criteria.bill_date_basis.value,
                "minimum_score": self.criteria.minimum_score,
                "terminology_version": self.criteria.terminology_version,
                "expansion_reasons": list(self.criteria.expansion_reasons),
            },
            "bills": self.bills.to_dict(),
            "meetings": self.meetings.to_dict(),
        }


    def titles_by_bill_number(self) -> dict[str, str]:
        """Return the title of every accepted bill."""

        return {
            _decision_bill_number(decision): str(
                decision.candidate.get("BILL_NAME") or decision.candidate.get("bill_name") or ""
            )
            for decision in self.bills.accepted
        }


class MetadataCandidateResolver:
    """Apply one plan to all metadata candidates without arbitrary truncation."""

    def __init__(self, *, minimum_score: int = DEFAULT_MINIMUM_SCORE) -> None:
        if minimum_score < 1:
            raise ValueError("minimum_score must be positive")
        self.minimum_score = minimum_score

    def resolve(self, plan: ResearchPlan, collection: MetadataCollection) -> MetadataResolution:
        criteria = RelevanceCriteria.from_query(
            split_audit_question(plan.contract.query)[0],
            full_title=_confirmed_full_title(plan.contract.query, collection.bills),
            bill_numbers=plan.contract.bill_numbers,
            committees=plan.contract.committees,
            representative_proposer_names=(plan.contract.representative_proposer_names),
            co_proposer_names=plan.contract.co_proposer_names,
            proposer_names=plan.contract.proposer_names,
            date_from=plan.contract.date_from,
            date_to=plan.contract.date_to,
            minimum_score=self.minimum_score,
        ).without_lone_actions()
        self._require_exact_bills(criteria.bill_numbers, collection.bills)
        bills = _resolve_set(MetadataKind.BILL, collection.bills, criteria)
        if _has_proposer_scope(criteria):
            # Meeting feeds do not publish proposer identities.  Resolve bills
            # first against RST_PROPOSER/PUBL_PROPOSER, then admit only agendas
            # carrying an exact BILL_NO from that accepted set.  This prevents
            # an unrelated same-topic meeting from bypassing the name filter.
            accepted_bill_numbers = tuple(
                sorted(_decision_bill_number(item) for item in bills.accepted)
            )
            meetings = _resolve_proposer_meetings(
                collection.meetings,
                criteria,
                accepted_bill_numbers,
            )
        else:
            meetings = _with_audits(
                _resolve_set(MetadataKind.MEETING, collection.meetings, criteria),
                criteria.committees
                or _committees_in_charge(bills)
                or committees_of_subject(plan.contract.query),
            )
        return MetadataResolution(
            query=plan.contract.query,
            source_hash=collection.source_hash,
            criteria=criteria,
            bills=bills,
            meetings=meetings,
        )

    @staticmethod
    def _require_exact_bills(requested: Sequence[str], bills: Sequence[Mapping[str, Any]]) -> None:
        available = {
            str(value).strip()
            for bill in bills
            if (value := bill.get("BILL_NO", bill.get("bill_no"))) is not None
        }
        missing = tuple(number for number in requested if number not in available)
        if missing:
            raise ExactBillNotFoundError(missing)


def _confirmed_full_title(query: str, bills: Sequence[Mapping[str, Any]]) -> str | None:
    """Return the longest reading of a statute title in *query* that a bill carries."""

    readings = full_law_titles(query)
    if not readings:
        return None
    official = {
        title_key(str(bill.get("BILL_NAME") or bill.get("bill_name") or "")) for bill in bills
    }
    return next(
        (title for title in readings if any(title_key(title) in name for name in official)),
        None,
    )


def accept_exact_corpus_candidates(
    resolution: MetadataResolution,
    *,
    bill_candidate_ids: Sequence[str] = (),
    meeting_candidate_ids: Sequence[str] = (),
) -> MetadataResolution:
    """Promote only exact, already-collected identities proven by corpus mapping.

    The caller must first map every lexical hit through ``corpus_bridge`` and
    verify that each resulting identity exists in this complete metadata
    resolution. Titles and fuzzy text never enter this function.
    """

    bills = _accept_exact_ids(
        resolution.bills,
        tuple(bill_candidate_ids),
        prefix="bill:",
    )
    meetings = _accept_exact_ids(
        resolution.meetings,
        tuple(meeting_candidate_ids),
        prefix="meeting:",
    )
    return MetadataResolution(
        query=resolution.query,
        source_hash=resolution.source_hash,
        criteria=resolution.criteria,
        bills=bills,
        meetings=meetings,
    )


def bills_to_check_by_summary(
    resolution: MetadataResolution, query: str
) -> dict[str, tuple[str, ...]]:
    """Return the bills whose title does not name the subject, by committee, newest first.

    "의료법 일부개정법률안" can be about anything, so its summary has to decide. Only the
    committees in charge of the subject are looked at. A question about one statute or one
    proposer needs none of this: there the title or the name is the answer.
    """

    criteria = resolution.criteria
    if not criteria.issue_terms or criteria.bill_numbers or _has_proposer_scope(criteria):
        return {}
    committees = (
        criteria.committees
        or _committees_in_charge(resolution.bills)
        or committees_of_subject(query)
    )
    names = {name for committee in committees for name in committee_names(committee)}
    by_committee: dict[str, list[str]] = {}
    for decision in resolution.bills.decisions:
        committee = str(decision.candidate.get("COMMITTEE") or "")
        if committee in names and not decision.accepted and not _out_of_scope(decision):
            by_committee.setdefault(committee, []).append(_decision_bill_number(decision))
    return {name: tuple(sorted(found, reverse=True)) for name, found in by_committee.items()}


def accept_bills_by_summary(
    resolution: MetadataResolution,
    found: Mapping[str, int],
    *,
    read: Collection[str],
    unread: Collection[str] = (),
) -> MetadataResolution:
    """Accept the bills *found* by their summary and the meetings that had them on the agenda."""

    decisions: dict[str, CandidateDecision] = {}
    for decision in resolution.bills.decisions:
        number = _decision_bill_number(decision)
        if number in found and not decision.accepted:
            decision = replace(
                decision,
                accepted=True,
                match_reasons=(f"summary_mentions:{found[number]}",),
                rejection_reasons=(),
            )
        elif number in read or number in unread:
            reason = SUMMARY_ON_ANOTHER_SUBJECT if number in read else SUMMARY_NOT_READ
            decision = replace(decision, rejection_reasons=(*decision.rejection_reasons, reason))
        decisions[decision.candidate_id] = decision
    before = {item.candidate_id for item in resolution.bills.accepted}
    most_mentions_first = sorted(
        (item for item in decisions.values() if item.accepted and item.candidate_id not in before),
        key=lambda item: (-found[_decision_bill_number(item)], item.candidate_id),
    )
    bills = CandidateSetResolution(
        kind=resolution.bills.kind,
        decisions=tuple(decisions.values()),
        accepted=(*resolution.bills.accepted, *most_mentions_first),
    )
    meetings = _with_agendas(resolution.meetings, [item.candidate for item in most_mentions_first])
    return replace(resolution, bills=bills, meetings=meetings)


def selected_for_bills(decision: CandidateDecision) -> bool:
    """Return whether a meeting was accepted only because of the bills on its agenda."""

    return any(reason.startswith(_AGENDA_OF_BILL) for reason in decision.match_reasons)


def agenda_matcher(
    bills: Iterable[Mapping[str, Any]],
) -> Callable[[Mapping[str, Any]], tuple[str, ...]]:
    """Return a test for meetings that had one of *bills* on the agenda, alone or merged.

    The test names the bills it found, by number or by the title of the merged version.

    A committee merges the bills on one law into its own version (대안), which then goes to
    the plenary under a new number. It is the item with that law's title and "대안" between
    the day the committee disposed of the bill and the day the plenary did.
    """

    bills = tuple(bills)
    numbers = {str(bill.get("BILL_NO") or "") for bill in bills}
    merged = {
        (title_key(str(bill["BILL_NAME"])), str(bill["CMT_PROC_DT"]), str(bill["PROC_DT"]))
        for bill in bills
        if "대안" in str(bill.get("PROC_RESULT") or "")
        and bill.get("BILL_NAME")
        and bill.get("CMT_PROC_DT")
        and bill.get("PROC_DT")
    }

    def on_agenda(candidate: Mapping[str, Any]) -> tuple[str, ...]:
        listed_numbers = candidate_bill_numbers(candidate).intersection(numbers)
        held_on = str(candidate.get("CONF_DATE") or candidate.get("CONF_DT") or "")[:10]
        versions = {
            title
            for title, first_day, last_day in merged
            if first_day <= held_on <= last_day and title in _merged_titles(candidate)
        }
        return tuple(sorted({*listed_numbers, *versions}))

    return on_agenda


def merged_versions(
    bills: Iterable[Mapping[str, Any]], meetings: Iterable[Mapping[str, Any]]
) -> dict[str, tuple[str, ...]]:
    """Return the number of each committee's own version (대안) with the *bills* it replaced.

    The number stands in the agenda of the plenary that disposed of them all on one day.
    """

    replaced: dict[tuple[str, str], list[str]] = {}
    for bill in bills:
        if "대안" in str(bill.get("PROC_RESULT") or "") and bill.get("PROC_DT"):
            key = (title_key(str(bill.get("BILL_NAME") or "")), str(bill["PROC_DT"]))
            replaced.setdefault(key, []).append(str(bill.get("BILL_NO") or ""))
    found: dict[str, tuple[str, ...]] = {}
    for meeting in meetings:
        held_on = str(meeting.get("CONF_DATE") or meeting.get("CONF_DT") or "")[:10]
        agenda = str(meeting.get("agenda_text") or meeting.get("SUB_NAME") or "")
        for line in agenda.splitlines():
            merged = replaced.get((title_key(merged_title(line)), held_on))
            number = re.search(r"의안번호\s*(\d{7})(?!\d)", line)
            if merged and number:
                found[number[1]] = tuple(sorted(merged))
    return found


def _with_agendas(
    meetings: CandidateSetResolution, bills: Sequence[Mapping[str, Any]]
) -> CandidateSetResolution:
    """Accept the meetings that had one of *bills* on the agenda."""

    on_agenda = agenda_matcher(bills)
    listed = {
        decision.candidate_id: replace(
            decision,
            accepted=True,
            match_reasons=tuple(f"{_AGENDA_OF_BILL}{item}" for item in found),
            rejection_reasons=(),
        )
        for decision in meetings.decisions
        if not decision.accepted
        and not _out_of_scope(decision)
        and (found := on_agenda(decision.candidate))
    }
    if not listed:
        return meetings
    # The meeting that had most of them on its agenda says most about the subject.
    ranked = sorted(
        listed.values(), key=lambda item: (-len(item.match_reasons), item.candidate_id)
    )
    return CandidateSetResolution(
        kind=meetings.kind,
        decisions=tuple(listed.get(item.candidate_id, item) for item in meetings.decisions),
        accepted=(*meetings.accepted, *ranked),
    )


def _merged_titles(candidate: Mapping[str, Any]) -> set[str]:
    """Return the titles of the laws whose merged version (대안) is on this agenda."""

    lines = str(candidate.get("agenda_text") or candidate.get("SUB_NAME") or "").splitlines()
    return {title_key(merged_title(line)) for line in lines if merged_title(line)}


def merged_title(agenda: str) -> str:
    """Return the title of a merged version, or an empty string for any other item.

    "56. 의료법 일부개정법률안(대안)(보건복지위원장 제출)" is the merged 의료법 일부개정법률안.
    """

    found = _MERGED.match(agenda.strip())
    return found["title"] if found else ""


def _out_of_scope(decision: CandidateDecision) -> bool:
    """Return whether the date or the committee the user asked for ruled a candidate out."""

    return any("mismatch" in reason or "date" in reason for reason in decision.rejection_reasons)


def _accept_exact_ids(
    resolution: CandidateSetResolution,
    candidate_ids: tuple[str, ...],
    *,
    prefix: str,
) -> CandidateSetResolution:
    if len(candidate_ids) != len(set(candidate_ids)):
        raise ValueError("exact corpus candidate ids must be unique")
    if any(not candidate_id.startswith(prefix) for candidate_id in candidate_ids):
        raise ValueError("exact corpus candidate id has the wrong metadata kind")
    by_id = {item.candidate_id: item for item in resolution.decisions}
    missing = tuple(candidate_id for candidate_id in candidate_ids if candidate_id not in by_id)
    if missing:
        raise ValueError("exact corpus candidate is absent from metadata resolution")
    exact = set(candidate_ids)
    updated: dict[str, CandidateDecision] = {}
    for decision in resolution.decisions:
        if decision.candidate_id not in exact:
            updated[decision.candidate_id] = decision
            continue
        updated[decision.candidate_id] = CandidateDecision(
            kind=decision.kind,
            candidate_id=decision.candidate_id,
            accepted=True,
            score=decision.score,
            match_reasons=tuple(dict.fromkeys((*decision.match_reasons, "corpus_exact_identity"))),
            rejection_reasons=(),
            candidate=decision.candidate,
        )
    accepted_order = [item.candidate_id for item in resolution.accepted]
    accepted_order.extend(
        candidate_id for candidate_id in sorted(exact) if candidate_id not in accepted_order
    )
    decisions = tuple(updated[item.candidate_id] for item in resolution.decisions)
    accepted = tuple(updated[candidate_id] for candidate_id in accepted_order)
    return CandidateSetResolution(resolution.kind, decisions, accepted)


def resolve_metadata_candidates(
    plan: ResearchPlan,
    collection: MetadataCollection,
    *,
    minimum_score: int = DEFAULT_MINIMUM_SCORE,
) -> MetadataResolution:
    """Resolve a plan and metadata snapshot through the exhaustive default resolver."""

    return MetadataCandidateResolver(minimum_score=minimum_score).resolve(plan, collection)


def _resolve_set(
    kind: MetadataKind,
    candidates: Sequence[Mapping[str, Any]],
    criteria: RelevanceCriteria,
) -> CandidateSetResolution:
    prepared = tuple(_prepare_candidate(kind, candidate) for candidate in candidates)
    identifiers = tuple(candidate_id for candidate_id, _original, _scored in prepared)
    if len(identifiers) != len(set(identifiers)):
        raise ValueError(f"{kind.value} candidate ids must be unique")
    original_by_id = {candidate_id: original for candidate_id, original, _scored in prepared}
    evaluated = tuple(
        evaluate_candidate(scored, criteria) for _candidate_id, _original, scored in prepared
    )
    if any(
        result.candidate_id != candidate_id
        for (candidate_id, _original, _scored), result in zip(prepared, evaluated, strict=True)
    ):
        raise ValueError("relevance result identity does not match its candidate")

    ranked = rank_relevance_results(evaluated)
    decision_by_id = {
        result.candidate_id: _decision(kind, original_by_id[result.candidate_id], result)
        for result in evaluated
    }

    decisions = tuple(decision_by_id[key] for key in sorted(decision_by_id))
    accepted = tuple(decision_by_id[result.candidate_id] for result in ranked)
    return CandidateSetResolution(kind=kind, decisions=decisions, accepted=accepted)


def _committees_in_charge(bills: CandidateSetResolution) -> tuple[str, ...]:
    """Return the committees that handle a real share of the accepted bills."""

    handled = Counter(
        str(decision.candidate.get("COMMITTEE") or decision.candidate.get("COMMITTEE_NM") or "")
        for decision in bills.accepted
    )
    handled.pop("", None)
    return tuple(
        committee
        for committee, count in handled.most_common(_MAX_AUDITED_COMMITTEES)
        if count >= _MIN_AUDITED_SHARE * bills.accepted_count
    )


def _with_audits(
    meetings: CandidateSetResolution, committees: Sequence[str]
) -> CandidateSetResolution:
    """Accept the audits held by *committees*.

    An audit has no agenda, so nothing in its row can match a topic. Whether the subject
    came up is decided from the minutes.
    """

    names = {name for committee in committees for name in committee_names(committee)}
    audits = {
        decision.candidate_id: replace(
            decision,
            accepted=True,
            match_reasons=(f"audit_of_committee:{decision.candidate['CMIT_NM']}",),
            rejection_reasons=(),
        )
        for decision in meetings.decisions
        if not decision.accepted
        and classify_meeting(decision.candidate) is MeetingSource.AUDIT
        and decision.candidate.get("CMIT_NM") in names
        and not _out_of_scope(decision)
    }
    if not audits:
        return meetings
    newest_first = sorted(
        audits.values(),
        key=lambda decision: (str(decision.candidate.get("CONF_DT") or ""), decision.candidate_id),
        reverse=True,
    )
    return CandidateSetResolution(
        kind=meetings.kind,
        decisions=tuple(audits.get(item.candidate_id, item) for item in meetings.decisions),
        accepted=(*meetings.accepted, *newest_first),
    )


def _has_proposer_scope(criteria: RelevanceCriteria) -> bool:
    return bool(
        criteria.representative_proposer_names
        or criteria.co_proposer_names
        or criteria.proposer_names
    )


def _decision_bill_number(decision: CandidateDecision) -> str:
    value = decision.candidate.get("BILL_NO", decision.candidate.get("bill_no"))
    number = str(value).strip() if value is not None else ""
    if len(number) != 7 or not number.isdigit():
        raise ValueError("accepted proposer bill lacks an exact seven-digit number")
    return number


def _resolve_proposer_meetings(
    candidates: Sequence[Mapping[str, Any]],
    criteria: RelevanceCriteria,
    accepted_bill_numbers: tuple[str, ...],
) -> CandidateSetResolution:
    if accepted_bill_numbers:
        meeting_criteria = replace(
            criteria,
            bill_numbers=accepted_bill_numbers,
            representative_proposer_names=(),
            co_proposer_names=(),
            proposer_names=(),
        )
        return _resolve_set(MetadataKind.MEETING, candidates, meeting_criteria)

    # Preserve complete negative accounting even when no bill survived the
    # exact role/name gate.  Topic similarity alone is not authorization to
    # attach a meeting to a proposer-scoped request.
    prepared = tuple(
        _prepare_candidate(MetadataKind.MEETING, candidate) for candidate in candidates
    )
    decisions = tuple(
        CandidateDecision(
            kind=MetadataKind.MEETING,
            candidate_id=candidate_id,
            accepted=False,
            score=0,
            match_reasons=(),
            rejection_reasons=("no_selected_proposer_bill",),
            candidate=original,
        )
        for candidate_id, original, _scored in sorted(
            prepared,
            key=lambda item: item[0],
        )
    )
    return CandidateSetResolution(MetadataKind.MEETING, decisions, ())


def _prepare_candidate(
    kind: MetadataKind, candidate: Mapping[str, Any]
) -> tuple[str, Mapping[str, Any], dict[str, Any]]:
    original = dict(candidate)
    scored = dict(candidate)
    if kind is MetadataKind.BILL:
        raw_number = candidate.get("BILL_NO", candidate.get("bill_no"))
        bill_no = str(raw_number).strip() if raw_number is not None else ""
        if len(bill_no) != 7 or not bill_no.isdigit():
            raise ValueError("resolved bill candidates require an exact seven-digit bill number")
        candidate_id = f"bill:{bill_no}"
    else:
        raw_url = candidate.get("PDF_LINK_URL", candidate.get("DOWN_URL"))
        source_url = str(raw_url).strip() if raw_url is not None else ""
        if not source_url:
            raise ValueError("resolved meeting candidates require an official PDF URL")
        candidate_id = f"meeting:{source_url}"
        # Official meeting datasets use several date labels.  Relevance keeps
        # one canonical field contract, so adapt the metadata without dropping
        # or rewriting the original candidate returned in the decision.
        if "date" not in scored:
            for field in ("CONF_DATE", "CONF_DT", "MEETING_DATE", "MTG_DATE"):
                value = candidate.get(field)
                if value is not None and str(value).strip():
                    scored["date"] = value
                    break
    scored["id"] = candidate_id
    return candidate_id, original, scored


def _decision(
    kind: MetadataKind,
    original: Mapping[str, Any],
    result: RelevanceResult,
) -> CandidateDecision:
    return CandidateDecision(
        kind=kind,
        candidate_id=result.candidate_id,
        accepted=result.relevant,
        score=result.score,
        match_reasons=result.match_reasons,
        rejection_reasons=result.rejection_reasons,
        candidate=original,
    )


__all__ = [
    "SUMMARY_NOT_READ",
    "SUMMARY_ON_ANOTHER_SUBJECT",
    "CandidateDecision",
    "CandidateSetResolution",
    "ExactBillNotFoundError",
    "MetadataCandidateResolver",
    "MetadataResolution",
    "accept_bills_by_summary",
    "accept_exact_corpus_candidates",
    "agenda_matcher",
    "bills_to_check_by_summary",
    "merged_title",
    "resolve_metadata_candidates",
    "selected_for_bills",
]
