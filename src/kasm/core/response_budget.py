"""Deterministic byte budgeting for bounded MCP issue responses.

The transport limit in this module is a hard limit, not a best-effort target.
Known evidence sections retain small identifier/provenance projections, while
arbitrary JSON-like additions are bounded recursively and may be omitted as a
last resort. Every sequence reduction is recorded with observed/returned
counts so a bounded prefix cannot be mistaken for a complete result.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from kasm.core.answer_brief import (
    build_synthesis_completion_check,
    reconcile_answer_brief,
)

MAX_BOUNDED_RESPONSE_BYTES = 128 * 1024

_METADATA_RESERVE_BYTES = 12 * 1024
_COMFORTABLE_BYTES = 48 * 1024
_CHECKLIST_PREVIEW_BYTES = 96 * 1024
_GENERIC_STRING_BYTES = 2 * 1024
_GENERIC_LIST_ITEMS = 64
_GENERIC_MAPPING_ITEMS = 64
_GENERIC_DEPTH = 8
_AUDIT_SAMPLE_LIMIT = 64
_ANSWER_DIRECT_EXCERPT_BYTES = 2400
_ANSWER_CONTEXT_EXCERPT_BYTES = 800
_ANSWER_SUPPLEMENTAL_EXCERPT_BYTES = 1800
_ANSWER_SUPPLEMENTAL_EXCERPT_LIMIT = 4

_TOP_LEVEL_PRIORITY = (
    "next_action",
    "answer_scope",
    "answer_brief",
    "scoped_synthesis_allowed",
    "duplicate_evidence_projection",
    "target_resolution",
    "stage_coverage",
    "research_pagination",
    "query",
    "law_name_resolution",
    "evidence_query",
    "quality",
    "provenance",
    "source_provenance",
    "evidence",
    "live_refresh",
    "live_checked_at",
    "data_mode",
    "bills",
    "speeches",
    "discussion_threads",
    "links",
    "scope_inventory",
    "timeline",
)
_ANSWER_BRIEF_PRIORITY = (
    "schema_version",
    "synthesis_contract",
    "mandatory_coverage",
    "required_answer_sections",
    "measure",
    "scope",
    "processing",
    "stages",
    "participant_index",
    "evidence_ledger",
    "comparison_readiness",
    "gaps",
    "transport_compact_mandatory_coverage",
)
_IDENTIFIER_FIELDS = (
    "id",
    "bill_id",
    "bill_no",
    "bill_number",
    "external_id",
    "speech_id",
    "meeting_id",
    "document_id",
    "official_url",
    "source_url",
    "url",
    "citation",
    "official_source",
    "source_locator",
    "speaker",
    "name",
    "title",
    "date",
    "committee",
    "meeting_type",
    "stage",
    "state",
    "status",
    "role",
    "relation",
    "confidence",
    "gap_reason",
    "reason",
    "complete",
    "has_more",
    "next_minutes_offset",
    "total",
    "observed_total",
    "returned_count",
    "candidate_count",
    "checked_count",
    "matched_discussion_count",
    "failed_count",
    "pending_count",
    "text_length",
    "text_sha256",
    "text_inline_complete",
)
_CRITICAL_FIELD_FRAGMENTS = (
    "id",
    "url",
    "source",
    "provenance",
    "citation",
    "gap",
    "reason",
    "state",
    "status",
    "complete",
    "confidence",
    "count",
    "total",
    "route",
    "tool",
    "argument",
    "stage",
    "bill_no",
    "meeting_type",
)


@dataclass
class _BudgetAudit:
    truncated_sections: set[str] = field(default_factory=set)
    section_counts: dict[str, dict[str, Any]] = field(default_factory=dict)
    compacted_values: dict[str, dict[str, Any]] = field(default_factory=dict)
    omitted_top_level: set[str] = field(default_factory=set)
    truncated_section_overflow: int = 0
    section_count_overflow: int = 0
    compacted_value_overflow: int = 0

    @classmethod
    def from_previous(cls, previous: Mapping[str, Any]) -> _BudgetAudit:
        audit = cls()
        raw_sections = previous.get("truncated_sections")
        if isinstance(raw_sections, list):
            for value in raw_sections[:_AUDIT_SAMPLE_LIMIT]:
                audit.truncated_sections.add(str(value))
            audit.truncated_section_overflow += max(0, len(raw_sections) - _AUDIT_SAMPLE_LIMIT)
        raw_counts = previous.get("section_counts")
        if isinstance(raw_counts, Mapping):
            for raw_path in sorted(raw_counts, key=str)[:_AUDIT_SAMPLE_LIMIT]:
                value = raw_counts[raw_path]
                if isinstance(value, Mapping):
                    audit.section_counts[str(raw_path)] = dict(value)
            audit.section_count_overflow += max(0, len(raw_counts) - _AUDIT_SAMPLE_LIMIT)
        raw_values = previous.get("compacted_values")
        if isinstance(raw_values, Mapping):
            for raw_path in sorted(raw_values, key=str)[:_AUDIT_SAMPLE_LIMIT]:
                value = raw_values[raw_path]
                if isinstance(value, Mapping):
                    audit.compacted_values[str(raw_path)] = dict(value)
            audit.compacted_value_overflow += max(0, len(raw_values) - _AUDIT_SAMPLE_LIMIT)
        raw_omitted = previous.get("omitted_top_level")
        if isinstance(raw_omitted, list):
            audit.omitted_top_level.update(str(value) for value in raw_omitted)
        return audit

    def mark_section(self, path: str) -> None:
        if path in self.truncated_sections:
            return
        if len(self.truncated_sections) < _AUDIT_SAMPLE_LIMIT:
            self.truncated_sections.add(path)
        else:
            self.truncated_section_overflow += 1

    def mark_count(
        self,
        path: str,
        *,
        observed: int,
        returned: int,
        kind: str = "sequence",
    ) -> None:
        previous = self.section_counts.get(path)
        previous_observed = _non_negative_int(
            previous.get("observed_count") if previous is not None else None
        )
        truthful_observed = max(observed, returned, previous_observed)
        if path not in self.section_counts and len(self.section_counts) >= _AUDIT_SAMPLE_LIMIT:
            self.section_count_overflow += 1
        else:
            self.section_counts[path] = {
                "kind": kind,
                "observed_count": truthful_observed,
                "returned_count": returned,
                "truncated": returned < truthful_observed,
            }
        if returned < truthful_observed:
            self.mark_section(path)

    def observed_count(self, path: str, fallback: int) -> int:
        previous = self.section_counts.get(path)
        if previous is None:
            return fallback
        return max(fallback, _non_negative_int(previous.get("observed_count")))

    def mark_text(self, path: str, original: str, returned: str) -> None:
        if path not in self.compacted_values:
            if len(self.compacted_values) >= _AUDIT_SAMPLE_LIMIT:
                self.compacted_value_overflow += 1
            else:
                self.compacted_values[path] = {
                    "kind": "string",
                    "original_characters": len(original),
                    "original_bytes": len(original.encode("utf-8")),
                    "returned_bytes": len(returned.encode("utf-8")),
                    "sha256": hashlib.sha256(original.encode("utf-8")).hexdigest(),
                    "inline_complete": False,
                }
        self.mark_section(path)


def enforce_bounded_response_budget(
    payload: dict[str, Any],
    *,
    max_bytes: int = MAX_BOUNDED_RESPONSE_BYTES,
) -> dict[str, Any]:
    """Return a deterministic JSON payload whose encoded size is at most ``max_bytes``.

    A ``max_bytes`` value below two cannot contain even an empty JSON object and
    is rejected. At usable transport sizes the function preserves routing,
    stage-gap and provenance metadata before optional descriptive content.
    """

    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 2:
        raise ValueError("max_bytes must be an integer of at least 2")

    previous_value = payload.pop("response_budget", None)
    previous = previous_value if isinstance(previous_value, Mapping) else {}
    audit = _BudgetAudit.from_previous(previous)
    original_value = previous.get("original_bytes")
    original_bytes = (
        original_value
        if isinstance(original_value, int) and not isinstance(original_value, bool)
        else _size(payload)
    )
    _project_raw_evidence_to_answer_brief(payload, audit)
    quality_present = isinstance(payload.get("quality"), Mapping)
    quality_inputs_before = _quality_input_signature(payload)
    stage_inputs_before = _stage_input_signature(payload)

    _compact_evidence_text(payload, audit)
    _compact_answer_brief(payload, audit)
    _compact_stage_coverage(payload, audit)
    _bound_root(payload, audit)

    # Small envelopes need proportionally more room for the cited answer body;
    # the final-envelope pass still enforces the hard byte ceiling if audit
    # metadata grows beyond this tighter reserve.
    reserve_divisor = 8 if max_bytes < MAX_BOUNDED_RESPONSE_BYTES else 4
    reserve = min(_METADATA_RESERVE_BYTES, max(256, max_bytes // reserve_divisor))
    content_target = max(2, max_bytes - reserve)
    # The candidate lists only index what the brief already covers. They may use spare
    # room in a short answer but must not fill a long one up to the ceiling.
    _trim_candidate_inventory(payload, audit, min(content_target, _COMFORTABLE_BYTES))
    brief = payload.get("answer_brief")
    if _size(payload) > min(content_target, _CHECKLIST_PREVIEW_BYTES) and isinstance(brief, dict):
        # The checklist repeats excerpts of the cited evidence, so it shrinks to
        # evidence IDs in a long answer and before any bill or speech is dropped.
        brief["transport_compact_mandatory_coverage"] = True
        reconcile_answer_brief(brief)
    _reduce_known_sections(payload, audit, content_target)
    _drop_optional_top_level(payload, audit, content_target)
    if _size(payload) > content_target:
        _replace_with_emergency_projection(payload, audit)
    if _size(payload) > content_target:
        _fit_answer_brief_to_target(
            payload,
            audit,
            target=content_target,
            max_bytes=max_bytes,
        )
    _sync_synthesis_completion_check(payload)

    quality_inputs_after = _quality_input_signature(payload)
    stage_inputs_after = _stage_input_signature(payload)
    budget = _budget_payload(
        max_bytes=max_bytes,
        original_bytes=original_bytes,
        audit=audit,
        quality_present=quality_present,
        quality_inputs_changed=quality_inputs_before != quality_inputs_after,
        stage_inputs_preserved=stage_inputs_before == stage_inputs_after,
    )
    payload["response_budget"] = budget
    _settle_final_bytes(payload, budget)

    if _size(payload) > max_bytes:
        _fit_final_envelope(
            payload,
            budget,
            audit,
            max_bytes=max_bytes,
            quality_present=quality_present,
            quality_inputs_before=quality_inputs_before,
            stage_inputs_before=stage_inputs_before,
        )
    if _size(payload) > max_bytes:
        _absolute_fallback(payload, max_bytes=max_bytes, original_bytes=original_bytes)
    return payload


def _project_raw_evidence_to_answer_brief(
    payload: dict[str, Any], audit: _BudgetAudit
) -> None:
    """Prefer the cited selected brief and its truthful omission ledger."""

    brief = payload.get("answer_brief")
    if not isinstance(brief, Mapping):
        return
    measure = brief.get("measure")
    if not isinstance(measure, Mapping) or not measure.get("primary_vehicle_bill_no"):
        # Preserve the legacy raw contract for generic searches, CLI output,
        # and workspace callers.  Answer-first projection is reserved for a
        # verified named measure whose brief can be authoritative.
        return
    raw_stages = brief.get("stages")
    stages = raw_stages if isinstance(raw_stages, Mapping) else {}
    represented_ids = {
        str(item.get("speech_id") or item.get("evidence_id") or "")
        for raw_stage in stages.values()
        if isinstance(raw_stage, Mapping)
        for item in (raw_stage.get("evidence") or [])
        if isinstance(item, Mapping) and (item.get("speech_id") or item.get("evidence_id"))
    }
    raw_speeches = payload.get("speeches")
    speeches = raw_speeches if isinstance(raw_speeches, list) else []
    speech_ids = {
        str(item.get("speech_id") or "")
        for item in speeches
        if isinstance(item, Mapping) and item.get("speech_id")
    }
    raw_threads = payload.get("discussion_threads")
    threads = raw_threads if isinstance(raw_threads, list) else []
    thread_turn_ids = {
        str(turn.get("speech_id") or "")
        for thread in threads
        if isinstance(thread, Mapping)
        for turn in (thread.get("turns") or [])
        if isinstance(turn, Mapping) and turn.get("speech_id")
    }
    speech_rows_identifiable = all(
        isinstance(item, Mapping) and bool(item.get("speech_id")) for item in speeches
    )
    thread_rows_identifiable = all(
        isinstance(thread, Mapping)
        and isinstance(thread.get("turns"), list)
        and all(
            isinstance(turn, Mapping) and bool(turn.get("speech_id"))
            for turn in thread.get("turns", [])
        )
        for thread in threads
    )
    speech_projected = (
        bool(speeches) and speech_rows_identifiable and speech_ids <= represented_ids
    )
    thread_projected = (
        bool(threads) and thread_rows_identifiable and thread_turn_ids <= represented_ids
    )
    if not (speech_projected or thread_projected):
        return
    if speech_projected:
        payload.pop("speeches", None)
        audit.mark_count(
            "speeches",
            observed=len(speeches),
            returned=0,
            kind="duplicate_body_projection",
        )
    if thread_projected:
        payload.pop("discussion_threads", None)
        audit.mark_count(
            "discussion_threads",
            observed=len(threads),
            returned=0,
            kind="duplicate_body_projection",
        )
    existing = payload.get("duplicate_evidence_projection")
    projection = dict(existing) if isinstance(existing, Mapping) else {}
    projection.update(
        {
            "authoritative_body": "answer_brief.stages[*].evidence",
            "reason": "raw evidence bodies duplicate the answer-ready cited projection",
            "speeches_observed_count": len(speeches),
            "speech_bodies_omitted_as_duplicate": speech_projected,
            "discussion_threads_observed_count": len(threads),
            "discussion_turns_observed_count": len(thread_turn_ids),
            "discussion_bodies_omitted_as_duplicate": thread_projected,
            "all_raw_evidence_ids_represented": (
                (speech_ids | thread_turn_ids) <= represented_ids
            ),
        }
    )
    payload["duplicate_evidence_projection"] = projection


def _compact_evidence_text(payload: dict[str, Any], audit: _BudgetAudit) -> None:
    speeches = payload.get("speeches")
    if isinstance(speeches, list):
        for index, speech in enumerate(speeches):
            if not isinstance(speech, dict):
                continue
            if _compact_text(speech, "text", 1600):
                audit.mark_section("speeches[].text")
            for name in ("context_before", "context_after"):
                if _compact_text(speech, name, 600):
                    audit.mark_section(f"speeches[].{name}")
            _bound_record_strings(speech, f"speeches[{index}]", audit)
    threads = payload.get("discussion_threads")
    if isinstance(threads, list):
        for thread_index, thread in enumerate(threads):
            if not isinstance(thread, dict):
                continue
            turns = thread.get("turns")
            if isinstance(turns, list) and len(turns) > 5:
                observed = len(turns)
                thread["turns"] = turns[:5]
                thread["turns_observed"] = observed
                thread["turns_returned"] = 5
                thread["turns_truncated"] = True
                audit.mark_count("discussion_threads[].turns", observed=observed, returned=5)
                turns = thread["turns"]
            if isinstance(turns, list):
                for turn_index, turn in enumerate(turns):
                    if not isinstance(turn, dict):
                        continue
                    if _compact_text(turn, "text", 1200):
                        audit.mark_section("discussion_threads[].turns[].text")
                    _bound_record_strings(
                        turn,
                        f"discussion_threads[{thread_index}].turns[{turn_index}]",
                        audit,
                    )


def _compact_answer_brief(payload: dict[str, Any], audit: _BudgetAudit) -> None:
    """Keep the answer contract useful while bounding duplicated excerpts."""

    raw = payload.get("answer_brief")
    if not isinstance(raw, dict):
        return
    stages = raw.get("stages")
    if isinstance(stages, dict):
        for stage_name, stage in stages.items():
            if not isinstance(stage, dict):
                continue
            evidence = stage.get("evidence")
            if isinstance(evidence, list) and len(evidence) > 16:
                observed = len(evidence)
                for omitted in evidence[16:]:
                    if (
                        isinstance(omitted, Mapping)
                        and omitted.get("evidence_use") == "direct_claim_evidence"
                    ):
                        _record_transport_omitted_evidence(raw, str(stage_name), omitted)
                stage["evidence"] = evidence[:16]
                audit.mark_count(
                    f"answer_brief.stages.{stage_name}.evidence",
                    observed=observed,
                    returned=16,
                )
                evidence = stage["evidence"]
            if isinstance(evidence, list):
                for item in evidence:
                    if not isinstance(item, dict):
                        continue
                    value = item.get("excerpt_verbatim")
                    if isinstance(value, str):
                        excerpt_limit = (
                            _ANSWER_CONTEXT_EXCERPT_BYTES
                            if item.get("evidence_use") == "context_only"
                            else _ANSWER_DIRECT_EXCERPT_BYTES
                        )
                        compact = _truncate_utf8(value, excerpt_limit)
                        if compact != value:
                            item["excerpt_verbatim"] = compact
                            item["excerpt_inline_complete"] = False
                            audit.mark_text(
                                "answer_brief.stages[].evidence[].excerpt_verbatim",
                                value,
                                compact,
                            )
                    supplements = item.get("supplemental_excerpts")
                    if not isinstance(supplements, list):
                        continue
                    if len(supplements) > _ANSWER_SUPPLEMENTAL_EXCERPT_LIMIT:
                        observed = len(supplements)
                        item["supplemental_excerpts"] = supplements[
                            :_ANSWER_SUPPLEMENTAL_EXCERPT_LIMIT
                        ]
                        supplements = item["supplemental_excerpts"]
                        audit.mark_count(
                            "answer_brief.stages[].evidence[].supplemental_excerpts",
                            observed=observed,
                            returned=len(supplements),
                        )
                    for supplement in supplements:
                        if not isinstance(supplement, dict):
                            continue
                        supplemental_text = supplement.get("excerpt_verbatim")
                        if not isinstance(supplemental_text, str):
                            continue
                        compact_supplement = _truncate_utf8(
                            supplemental_text, _ANSWER_SUPPLEMENTAL_EXCERPT_BYTES
                        )
                        if compact_supplement == supplemental_text:
                            continue
                        supplement["excerpt_verbatim"] = compact_supplement
                        supplement["segment_inline_complete"] = False
                        audit.mark_text(
                            "answer_brief.stages[].evidence[].supplemental_excerpts[].excerpt_verbatim",
                            supplemental_text,
                            compact_supplement,
                        )
    reconcile_answer_brief(raw)


def _fit_answer_brief_to_target(
    payload: dict[str, Any],
    audit: _BudgetAudit,
    *,
    target: int,
    max_bytes: int,
) -> None:
    """Shrink only duplicated brief detail, preserving cited stage evidence.

    The normal 128 KiB envelope keeps direct excerpts at 2,400 bytes whenever
    possible and never lowers them below 1,600 bytes.  Smaller stress envelopes
    may progressively shorten excerpts and reduce evidence, but retain one
    cited direct turn for every represented discussion stage.
    """

    raw = payload.get("answer_brief")
    if not isinstance(raw, dict) or _size(payload) <= target:
        return

    # If the normal reductions could not fit the payload, compact the duplicate
    # head manifest before shortening or removing any substantive cited turn.
    # Responses that already fit retain the detailed stage-balanced previews.
    raw["transport_compact_mandatory_coverage"] = True

    _compact_answer_brief_repeated_fields(raw, audit)
    reconcile_answer_brief(raw)
    if _size(payload) <= target:
        return

    _trim_answer_brief_meetings(raw, audit, limit=3)
    if _size(payload) <= target:
        return

    excerpt_levels = (
        ((1600, 640, _ANSWER_SUPPLEMENTAL_EXCERPT_BYTES),)
        if max_bytes >= MAX_BOUNDED_RESPONSE_BYTES
        else (
            (1600, 640, 1600),
            (1200, 560, 1200),
            (720, 400, 720),
            (480, 320, 480),
        )
    )
    for direct_limit, context_limit, supplemental_limit in excerpt_levels:
        _clip_answer_brief_excerpts(
            raw,
            audit,
            direct_limit=direct_limit,
            context_limit=context_limit,
            supplemental_limit=supplemental_limit,
        )
        reconcile_answer_brief(raw)
        if _size(payload) <= target:
            return

    # Small envelopes trade duplicated continuations before they discard an
    # attributed direct-evidence row.  The parent row and its citation remain
    # usable even when every supplemental segment has been removed.
    if max_bytes < MAX_BOUNDED_RESPONSE_BYTES:
        while _size(payload) > target and _remove_one_supplemental_excerpt(raw, audit):
            reconcile_answer_brief(raw)

    while _size(payload) > target and _remove_one_answer_evidence(
        raw,
        audit,
        evidence_use="context_only",
        preserve_per_stage=1,
    ):
        reconcile_answer_brief(raw)

    while _size(payload) > target and _remove_one_answer_evidence(
        raw,
        audit,
        evidence_use="direct_claim_evidence",
        preserve_per_stage=1,
        preserve_cited=True,
        include_omission_detail=max_bytes >= MAX_BOUNDED_RESPONSE_BYTES,
    ):
        reconcile_answer_brief(raw)

    while _size(payload) > target and _remove_one_answer_evidence(
        raw,
        audit,
        evidence_use="context_only",
        preserve_per_stage=0,
    ):
        reconcile_answer_brief(raw)

    if _size(payload) > target:
        _trim_answer_brief_meetings(raw, audit, limit=1)
        _trim_answer_brief_timeline(raw, audit, limit=6)
        reconcile_answer_brief(raw)

    # At sub-128 KiB envelopes, lower excerpts only after direct evidence has
    # been stage-balanced. This preserves useful detail instead of returning a
    # broad list of sentence fragments.
    if _size(payload) > target and max_bytes < MAX_BOUNDED_RESPONSE_BYTES:
        for direct_limit, context_limit in ((320, 240), (192, 160), (96, 96)):
            _clip_answer_brief_excerpts(
                raw,
                audit,
                direct_limit=direct_limit,
                context_limit=context_limit,
                supplemental_limit=direct_limit,
            )
            reconcile_answer_brief(raw)
            if _size(payload) <= target:
                break


def _compact_answer_brief_repeated_fields(brief: dict[str, Any], audit: _BudgetAudit) -> None:
    stages = brief.get("stages")
    if not isinstance(stages, dict):
        return
    changed = False
    for stage in stages.values():
        if not isinstance(stage, dict):
            continue
        evidence = stage.get("evidence")
        if not isinstance(evidence, list):
            continue
        for item in evidence:
            if not isinstance(item, dict):
                continue
            for name in ("stage", "meeting", "committee", "meeting_type"):
                if name in item:
                    item.pop(name, None)
                    changed = True
            for name in [name for name, value in item.items() if value is None]:
                item.pop(name, None)
                changed = True
            agenda = item.get("agenda")
            if isinstance(agenda, str):
                compact_agenda = _truncate_utf8(agenda, 320)
                if compact_agenda != agenda:
                    item["agenda"] = compact_agenda
                    changed = True
            citation = item.get("citation")
            if isinstance(citation, dict):
                for name in ("meeting", "date", "speaker"):
                    if name in citation:
                        citation.pop(name, None)
                        changed = True
            attribution = item.get("attribution")
            if isinstance(attribution, dict):
                projected = {
                    name: attribution[name]
                    for name in ("state", "bill_numbers", "is_legislator")
                    if name in attribution
                }
                if projected != attribution:
                    item["attribution"] = projected
                    changed = True
    if changed:
        audit.mark_section("answer_brief.stages[].evidence[].repeated_fields")


def _clip_answer_brief_excerpts(
    brief: dict[str, Any],
    audit: _BudgetAudit,
    *,
    direct_limit: int,
    context_limit: int,
    supplemental_limit: int,
) -> None:
    stages = brief.get("stages")
    if not isinstance(stages, dict):
        return
    for stage_name, stage in stages.items():
        if not isinstance(stage, dict):
            continue
        evidence = stage.get("evidence")
        if not isinstance(evidence, list):
            continue
        for item in evidence:
            if not isinstance(item, dict):
                continue
            value = item.get("excerpt_verbatim")
            if isinstance(value, str):
                limit = (
                    context_limit if item.get("evidence_use") == "context_only" else direct_limit
                )
                compact = _truncate_utf8(value, limit)
                if compact != value:
                    item["excerpt_verbatim"] = compact
                    item["excerpt_inline_complete"] = False
                    audit.mark_text(
                        f"answer_brief.stages.{stage_name}.evidence[].excerpt_verbatim",
                        value,
                        compact,
                    )
            supplements = item.get("supplemental_excerpts")
            if not isinstance(supplements, list):
                continue
            for supplement in supplements:
                if not isinstance(supplement, dict):
                    continue
                supplemental_text = supplement.get("excerpt_verbatim")
                if not isinstance(supplemental_text, str):
                    continue
                compact_supplement = _truncate_utf8(supplemental_text, supplemental_limit)
                if compact_supplement == supplemental_text:
                    continue
                supplement["excerpt_verbatim"] = compact_supplement
                supplement["segment_inline_complete"] = False
                audit.mark_text(
                    (
                        f"answer_brief.stages.{stage_name}.evidence[]"
                        ".supplemental_excerpts[].excerpt_verbatim"
                    ),
                    supplemental_text,
                    compact_supplement,
                )


def _remove_one_supplemental_excerpt(brief: dict[str, Any], audit: _BudgetAudit) -> bool:
    stages = brief.get("stages")
    if not isinstance(stages, dict):
        return False
    candidates: list[tuple[int, int, str, str, list[Any], int]] = []
    for stage_name, stage in stages.items():
        if not isinstance(stage, dict):
            continue
        evidence = stage.get("evidence")
        if not isinstance(evidence, list):
            continue
        for item in evidence:
            if not isinstance(item, Mapping):
                continue
            supplements = item.get("supplemental_excerpts")
            if not isinstance(supplements, list) or not supplements:
                continue
            evidence_id = str(item.get("evidence_id") or item.get("speech_id") or "turn")
            for index, supplement in enumerate(supplements):
                continuation_priority = int(
                    isinstance(supplement, Mapping)
                    and supplement.get("segment_kind") == "argument_continuation"
                )
                candidates.append(
                    (
                        continuation_priority,
                        _value_size(supplement),
                        str(stage_name),
                        evidence_id,
                        supplements,
                        index,
                    )
                )
    if not candidates:
        return False
    _priority, _bytes, stage_name, evidence_id, supplements, index = max(
        candidates,
        key=lambda value: (value[0], value[1], value[2], value[3], value[5]),
    )
    path = f"answer_brief.stages.{stage_name}.evidence.{evidence_id}.supplemental_excerpts"
    observed = audit.observed_count(path, len(supplements))
    supplements.pop(index)
    audit.mark_count(path, observed=observed, returned=len(supplements))
    return True


def _trim_answer_brief_meetings(brief: dict[str, Any], audit: _BudgetAudit, *, limit: int) -> None:
    stages = brief.get("stages")
    if not isinstance(stages, dict):
        return
    for stage_name, stage in stages.items():
        if not isinstance(stage, dict):
            continue
        meetings = stage.get("meetings")
        if not isinstance(meetings, list) or len(meetings) <= limit:
            continue
        observed = audit.observed_count(f"answer_brief.stages.{stage_name}.meetings", len(meetings))
        stage["meetings"] = meetings[:limit]
        audit.mark_count(
            f"answer_brief.stages.{stage_name}.meetings",
            observed=observed,
            returned=limit,
        )


def _trim_answer_brief_timeline(brief: dict[str, Any], audit: _BudgetAudit, *, limit: int) -> None:
    processing = brief.get("processing")
    if not isinstance(processing, dict):
        return
    timeline = processing.get("timeline")
    if not isinstance(timeline, list) or len(timeline) <= limit:
        return
    observed = audit.observed_count("answer_brief.processing.timeline", len(timeline))
    processing["timeline"] = timeline[:limit]
    audit.mark_count(
        "answer_brief.processing.timeline",
        observed=observed,
        returned=limit,
    )


def _remove_one_answer_evidence(
    brief: dict[str, Any],
    audit: _BudgetAudit,
    *,
    evidence_use: str,
    preserve_per_stage: int,
    preserve_cited: bool = False,
    include_omission_detail: bool = True,
) -> bool:
    stages = brief.get("stages")
    if not isinstance(stages, dict):
        return False
    candidates: list[tuple[int, str, dict[str, Any], list[Any], list[int]]] = []
    for stage_name, stage in stages.items():
        if not isinstance(stage, dict):
            continue
        evidence = stage.get("evidence")
        if not isinstance(evidence, list):
            continue
        indices = [
            index
            for index, item in enumerate(evidence)
            if isinstance(item, Mapping) and item.get("evidence_use") == evidence_use
        ]
        if len(indices) <= preserve_per_stage:
            continue
        if preserve_cited and preserve_per_stage:
            cited = [
                index
                for index in indices
                if isinstance(evidence[index], Mapping)
                and isinstance(evidence[index].get("citation"), Mapping)
                and evidence[index]["citation"].get("official_url")
                and evidence[index]["citation"].get("source_locator")
            ]
            protected = cited[0] if cited else indices[0]
            indices = [index for index in indices if index != protected]
        if indices:
            candidates.append((len(indices), str(stage_name), stage, evidence, indices))
    if not candidates:
        return False
    _count, stage_name, _stage, evidence, indices = max(
        candidates, key=lambda item: (item[0], item[1])
    )
    path = f"answer_brief.stages.{stage_name}.evidence"
    observed = audit.observed_count(path, len(evidence))
    removed = evidence.pop(indices[-1])
    if evidence_use == "direct_claim_evidence" and isinstance(removed, Mapping):
        _record_transport_omitted_evidence(
            brief,
            stage_name,
            removed,
            include_detail=include_omission_detail,
        )
    audit.mark_count(path, observed=observed, returned=len(evidence))
    return True


def _record_transport_omitted_evidence(
    brief: dict[str, Any],
    stage_name: str,
    evidence: Mapping[str, Any],
    *,
    include_detail: bool = True,
) -> None:
    evidence_id = str(evidence.get("evidence_id") or evidence.get("speech_id") or "").strip()
    if not evidence_id:
        return
    ledger = brief.get("evidence_ledger")
    if not isinstance(ledger, dict):
        return
    by_stage = ledger.get("by_stage")
    if not isinstance(by_stage, dict):
        return
    counts = by_stage.get(stage_name)
    if not isinstance(counts, dict):
        return
    ids_value = counts.get("transport_omitted_evidence_ids")
    omitted_ids = ids_value if isinstance(ids_value, list) else []
    if evidence_id not in omitted_ids:
        omitted_ids.append(evidence_id)
    counts["transport_omitted_evidence_ids"] = omitted_ids
    if not include_detail:
        return
    records_value = counts.get("transport_omitted_evidence")
    records = records_value if isinstance(records_value, list) else []
    if any(
        isinstance(record, Mapping) and str(record.get("evidence_id") or "") == evidence_id
        for record in records
    ):
        return
    citation_value = evidence.get("citation")
    citation = citation_value if isinstance(citation_value, Mapping) else {}
    records.append(
        {
            "evidence_id": evidence_id,
            "speaker": evidence.get("speaker"),
            "citation": {
                "official_url": citation.get("official_url"),
                "source_locator": citation.get("source_locator"),
            },
        }
    )
    counts["transport_omitted_evidence"] = records


def _compact_stage_coverage(payload: dict[str, Any], audit: _BudgetAudit) -> None:
    raw = payload.get("stage_coverage")
    if not isinstance(raw, Mapping):
        return
    raw_requested = raw.get("requested_stages")
    requested = (
        [str(value) for value in raw_requested]
        if isinstance(raw_requested, (list, tuple, set))
        else []
    )
    observed_requested = len(requested)
    requested = requested[:32]
    if len(requested) < observed_requested:
        audit.mark_count(
            "stage_coverage.requested_stages",
            observed=observed_requested,
            returned=len(requested),
        )
    raw_stages = raw.get("stages")
    stages = raw_stages if isinstance(raw_stages, Mapping) else {}
    stage_names = list(dict.fromkeys(requested))
    if not stage_names:
        stage_names = [str(value) for value in sorted(stages, key=str)[:16]]
    compact_stages: dict[str, Any] = {}
    for stage_name in stage_names:
        stage_value = stages.get(stage_name)
        if not isinstance(stage_value, Mapping):
            compact_stages[stage_name] = stage_value
            continue
        compact_stage: dict[str, Any] = {}
        for name in (
            "state",
            "candidate_count",
            "checked_count",
            "matched_discussion_count",
            "failed_count",
            "pending_count",
            "gap_reason",
        ):
            if name in stage_value:
                compact_stage[name] = stage_value[name]
        meetings = stage_value.get("meetings")
        if isinstance(meetings, list):
            returned = meetings[:3]
            compact_stage["meetings"] = [
                _identifier_projection(value, depth=0) for value in returned
            ]
            if len(returned) < len(meetings):
                audit.mark_count(
                    f"stage_coverage.stages.{stage_name}.meetings",
                    observed=len(meetings),
                    returned=len(returned),
                )
        compact_stages[stage_name] = compact_stage
    compact: dict[str, Any] = {
        "requested_stages": requested,
        "stages": compact_stages,
    }
    for name in ("complete", "exact_measure_check", "instruction"):
        if name in raw:
            compact[name] = raw[name]
    if len(stages) > len(compact_stages):
        audit.mark_count(
            "stage_coverage.stages",
            observed=len(stages),
            returned=len(compact_stages),
            kind="mapping",
        )
    payload["stage_coverage"] = compact


def _bound_root(payload: dict[str, Any], audit: _BudgetAudit) -> None:
    keys = list(payload)
    if len(keys) > 96:
        selected = _prioritized_keys(payload, _TOP_LEVEL_PRIORITY, 96)
        selected_set = set(selected)
        for key in keys:
            if key not in selected_set:
                audit.omitted_top_level.add(str(key))
        audit.mark_count("$", observed=len(keys), returned=len(selected), kind="mapping")
        bounded = {key: payload[key] for key in selected}
        payload.clear()
        payload.update(bounded)
    for key in list(payload):
        payload[key] = _bound_value(payload[key], str(key), audit, depth=0)


def _bound_value(value: Any, path: str, audit: _BudgetAudit, *, depth: int) -> Any:
    if isinstance(value, str):
        string_limit = (
            _ANSWER_DIRECT_EXCERPT_BYTES
            if path.startswith("answer_brief.")
            else _GENERIC_STRING_BYTES
        )
        compact = _truncate_utf8(value, string_limit)
        if compact != value:
            audit.mark_text(path, value, compact)
        return compact
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if depth >= _GENERIC_DEPTH:
        serialized = json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)
        compact = _truncate_utf8(serialized, _GENERIC_STRING_BYTES)
        audit.mark_text(path, serialized, compact)
        return compact
    if isinstance(value, list):
        observed = len(value)
        returned_values = value[:_GENERIC_LIST_ITEMS]
        if len(returned_values) < observed:
            audit.mark_count(path, observed=observed, returned=len(returned_values))
        return [
            _bound_value(item, f"{path}[{index}]", audit, depth=depth + 1)
            for index, item in enumerate(returned_values)
        ]
    if isinstance(value, tuple):
        return _bound_value(list(value), path, audit, depth=depth)
    if isinstance(value, Mapping):
        priority = _ANSWER_BRIEF_PRIORITY if path == "answer_brief" else _IDENTIFIER_FIELDS
        keys = _prioritized_keys(value, priority, _GENERIC_MAPPING_ITEMS)
        if len(keys) < len(value):
            audit.mark_count(path, observed=len(value), returned=len(keys), kind="mapping")
        return {
            str(key): _bound_value(value[key], f"{path}.{key}", audit, depth=depth + 1)
            for key in keys
        }
    rendered = str(value)
    compact = _truncate_utf8(rendered, _GENERIC_STRING_BYTES)
    if compact != rendered:
        audit.mark_text(path, rendered, compact)
    return compact


def _bound_record_strings(record: dict[str, Any], path: str, audit: _BudgetAudit) -> None:
    for name, value in list(record.items()):
        if not isinstance(value, str):
            continue
        compact = _truncate_utf8(value, _GENERIC_STRING_BYTES)
        if compact != value:
            record[name] = compact
            audit.mark_text(f"{path}.{name}", value, compact)


def _trim_candidate_inventory(payload: dict[str, Any], audit: _BudgetAudit, target: int) -> None:
    """Halve the internal candidate lists until the payload fits *target*."""

    scope_value = payload.get("scope_inventory")
    scope = scope_value if isinstance(scope_value, dict) else {}
    inventory_paths = (
        "links",
        "speech_candidates",
        "meeting_candidates",
        "bill_candidates",
    )
    while _size(payload) > target:
        changed = False
        for name in inventory_paths:
            section = scope.get(name)
            if not isinstance(section, dict):
                continue
            items = section.get("items")
            if not isinstance(items, list) or not items:
                continue
            keep = len(items) // 2
            observed = _inventory_observed_total(section, len(items), audit, name)
            section["items"] = items[:keep]
            _mark_inventory_page(section, observed=observed)
            audit.mark_count(f"scope_inventory.{name}", observed=observed, returned=keep)
            changed = True
            if _size(payload) <= target:
                break
        if not changed:
            break


def _reduce_known_sections(payload: dict[str, Any], audit: _BudgetAudit, target: int) -> None:
    _trim_candidate_inventory(payload, audit, target)
    for name, limit in (
        ("links", 50),
        ("discussion_threads", 8),
        ("speeches", 12),
        ("bills", 20),
    ):
        _trim_list(payload, name, limit, audit)

    # Speeches and threads repeat evidence that the brief cites. Bills do not, so
    # they are given up last.
    for group in (
        (("discussion_threads", 1), ("speeches", 1), ("links", 0), ("timeline", 0)),
        (("bills", 1),),
    ):
        while _size(payload) > target:
            changed = False
            for name, minimum in group:
                values = payload.get(name)
                if not isinstance(values, list) or len(values) <= minimum:
                    continue
                observed = audit.observed_count(name, len(values))
                values.pop()
                audit.mark_count(name, observed=observed, returned=len(values))
                changed = True
                if _size(payload) <= target:
                    break
            if not changed:
                break

    if _size(payload) <= target:
        return
    for name in ("discussion_threads", "speeches", "bills", "links", "timeline"):
        values = payload.get(name)
        if not isinstance(values, list):
            continue
        projected = [_identifier_projection(value, depth=0) for value in values]
        if projected != values:
            payload[name] = projected
            audit.mark_section(f"{name}[].fields")
        if _size(payload) <= target:
            return


def _drop_optional_top_level(payload: dict[str, Any], audit: _BudgetAudit, target: int) -> None:
    if _size(payload) <= target:
        return
    protected = set(_TOP_LEVEL_PRIORITY)
    optional = [name for name in payload if name not in protected]
    optional.sort(key=lambda name: (-_value_size(payload[name]), str(name)))
    for name in optional:
        payload.pop(name, None)
        audit.omitted_top_level.add(str(name))
        audit.mark_section(str(name))
        if _size(payload) <= target:
            return

    for name in ("timeline", "cache_database", "graph"):
        if name not in payload:
            continue
        payload.pop(name, None)
        audit.omitted_top_level.add(name)
        audit.mark_section(name)
        if _size(payload) <= target:
            return


def _replace_with_emergency_projection(payload: dict[str, Any], audit: _BudgetAudit) -> None:
    projection: dict[str, Any] = {}
    for name in _TOP_LEVEL_PRIORITY:
        if name not in payload:
            continue
        value = payload[name]
        if name in {"bills", "speeches", "discussion_threads", "links"}:
            if isinstance(value, list):
                observed = audit.observed_count(name, len(value))
                returned = value[:1]
                projection[name] = [_identifier_projection(item, depth=0) for item in returned]
                audit.mark_count(name, observed=observed, returned=len(returned))
            continue
        if name == "answer_brief":
            # This is already a compact, citation-bearing projection.  It is
            # more useful to an MCP client than the duplicated raw arrays.
            projection[name] = value
        elif name == "next_action":
            # The final-answer checklist is small relative to the cited brief
            # and must survive large-result emergency projection.
            projection[name] = value
        elif name == "stage_coverage":
            # Already reduced by _compact_stage_coverage; its requested-stage
            # states are quality inputs and must survive emergency projection.
            projection[name] = value
        elif name == "scope_inventory":
            projection[name] = _inventory_projection(value, audit)
        elif name == "query" and isinstance(value, str):
            compact = _truncate_utf8(value, 512)
            if compact != value:
                audit.mark_text(name, value, compact)
            projection[name] = compact
        else:
            projection[name] = _identifier_projection(value, depth=0)
    for name in payload:
        if name not in projection:
            audit.omitted_top_level.add(str(name))
            audit.mark_section(str(name))
    payload.clear()
    payload.update(projection)


def _inventory_projection(value: Any, audit: _BudgetAudit) -> Any:
    if not isinstance(value, Mapping):
        return _identifier_projection(value, depth=0)
    result: dict[str, Any] = {}
    for raw_name in sorted(value, key=str):
        name = str(raw_name)
        section = value[raw_name]
        if not isinstance(section, Mapping):
            if _is_critical_field(name):
                result[name] = _identifier_projection(section, depth=0)
            continue
        page: dict[str, Any] = {}
        for field_name in (
            "complete",
            "official_source_complete",
            "total",
            "observed_total",
            "returned_count",
            "truncated",
            "selection",
            "gap_reason",
        ):
            if field_name in section:
                page[field_name] = section[field_name]
        items = section.get("items")
        if isinstance(items, list):
            path = f"scope_inventory.{name}"
            observed = _inventory_observed_total(section, len(items), audit, name)
            returned = items[:1]
            page["items"] = [_identifier_projection(item, depth=0) for item in returned]
            _mark_inventory_page(page, observed=observed)
            audit.mark_count(path, observed=observed, returned=len(returned))
        result[name] = page
    return result


def _identifier_projection(value: Any, *, depth: int) -> Any:
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _truncate_utf8(value, 768)
    if depth >= 4:
        return _truncate_utf8(str(value), 256)
    if isinstance(value, list):
        return [_identifier_projection(item, depth=depth + 1) for item in value[:3]]
    if isinstance(value, tuple):
        return _identifier_projection(list(value), depth=depth)
    if isinstance(value, Mapping):
        selected = [name for name in _IDENTIFIER_FIELDS if name in value]
        if not selected:
            selected = [key for key in sorted(value, key=str) if _is_critical_field(str(key))][:24]
        return {
            str(key): _identifier_projection(value[key], depth=depth + 1) for key in selected[:24]
        }
    return _truncate_utf8(str(value), 256)


def _fit_final_envelope(
    payload: dict[str, Any],
    budget: dict[str, Any],
    audit: _BudgetAudit,
    *,
    max_bytes: int,
    quality_present: bool,
    quality_inputs_before: str,
    stage_inputs_before: str,
) -> None:
    # Metadata samples are useful, but content identity/gap records take precedence.
    for name in ("compacted_values", "omitted_top_level", "long_text_tools"):
        if _size(payload) <= max_bytes:
            break
        if name == "compacted_values" and isinstance(budget.get(name), dict):
            values = budget[name]
            query_value = values.get("query")
            if isinstance(query_value, dict):
                budget[name] = {"query": query_value}
                if _size(payload) <= max_bytes:
                    break
        budget.pop(name, None)
    sections = budget.get("truncated_sections")
    if _size(payload) > max_bytes and isinstance(sections, list) and len(sections) > 12:
        budget["truncated_sections"] = sections[:12]
        budget["truncated_section_sampled"] = True
    counts = budget.get("section_counts")
    if _size(payload) > max_bytes and isinstance(counts, dict) and len(counts) > 12:
        selected = sorted(counts)[:12]
        budget["section_counts"] = {name: counts[name] for name in selected}
        budget["section_count_sampled"] = True
    _settle_final_bytes(payload, budget)

    removable = (
        "timeline",
        "graph",
        "live_refresh",
        "scope_inventory",
        "links",
        "discussion_threads",
        "speeches",
        "bills",
        "evidence",
        "source_provenance",
        "provenance",
        "quality",
        "evidence_query",
        "data_mode",
        "live_checked_at",
    )
    for name in removable:
        if _size(payload) <= max_bytes:
            break
        if name not in payload:
            continue
        value = payload.pop(name)
        if isinstance(value, list):
            audit.mark_count(
                name,
                observed=audit.observed_count(name, len(value)),
                returned=0,
            )
        audit.omitted_top_level.add(name)
        audit.mark_section(name)
        _refresh_contract(
            payload,
            budget,
            quality_present=quality_present,
            quality_inputs_before=quality_inputs_before,
            stage_inputs_before=stage_inputs_before,
        )
        _settle_final_bytes(payload, budget)

    if _size(payload) > max_bytes and isinstance(payload.get("query"), str):
        query = payload["query"]
        assert isinstance(query, str)
        compact = _truncate_utf8(query, 128)
        if compact != query:
            payload["query"] = compact
            audit.mark_text("query", query, compact)
    if _size(payload) > max_bytes:
        budget.pop("section_counts", None)
        budget.pop("truncated_sections", None)
        budget.pop("instruction", None)
    _refresh_contract(
        payload,
        budget,
        quality_present=quality_present,
        quality_inputs_before=quality_inputs_before,
        stage_inputs_before=stage_inputs_before,
    )
    _settle_final_bytes(payload, budget)


def _absolute_fallback(payload: dict[str, Any], *, max_bytes: int, original_bytes: int) -> None:
    stage = payload.get("stage_coverage")
    pagination = payload.get("research_pagination")
    next_action = payload.get("next_action")
    minimal: dict[str, Any] = {}
    if stage is not None:
        minimal["stage_coverage"] = _identifier_projection(stage, depth=0)
    if pagination is not None:
        minimal["research_pagination"] = _identifier_projection(pagination, depth=0)
    if next_action is not None:
        minimal["next_action"] = _identifier_projection(next_action, depth=0)
    minimal_budget: dict[str, Any] = {
        "max_bytes": max_bytes,
        "original_bytes": original_bytes,
        "final_bytes": 0,
        "truncated": True,
        "payload_omitted": True,
        "quality_contract": {
            "quality_recompute_required": True,
            "stage_inputs_preserved": False,
        },
    }
    minimal["response_budget"] = minimal_budget
    payload.clear()
    payload.update(minimal)
    _settle_final_bytes(payload, minimal_budget)

    for name in ("next_action", "research_pagination", "stage_coverage"):
        if _size(payload) <= max_bytes:
            return
        payload.pop(name, None)
        _settle_final_bytes(payload, minimal_budget)
    if _size(payload) <= max_bytes:
        return

    minimal_budget.pop("quality_contract", None)
    minimal_budget.pop("original_bytes", None)
    minimal_budget.pop("payload_omitted", None)
    _settle_final_bytes(payload, minimal_budget)
    if _size(payload) <= max_bytes:
        return
    payload.clear()
    tiny_budget: dict[str, Any] = {"truncated": True, "final_bytes": 0}
    payload["response_budget"] = tiny_budget
    _settle_final_bytes(payload, tiny_budget)
    if _size(payload) > max_bytes:
        payload.clear()


def _budget_payload(
    *,
    max_bytes: int,
    original_bytes: int,
    audit: _BudgetAudit,
    quality_present: bool,
    quality_inputs_changed: bool,
    stage_inputs_preserved: bool,
) -> dict[str, Any]:
    truncated = bool(
        audit.truncated_sections or audit.truncated_section_overflow or audit.omitted_top_level
    )
    budget: dict[str, Any] = {
        "max_bytes": max_bytes,
        "original_bytes": original_bytes,
        "final_bytes": 0,
        "truncated": truncated,
        "truncated_sections": sorted(audit.truncated_sections),
        "truncated_section_count": (
            len(audit.truncated_sections) + audit.truncated_section_overflow
        ),
        "section_counts": {
            name: audit.section_counts[name] for name in sorted(audit.section_counts)
        },
        "quality_contract": {
            "quality_present": quality_present,
            "quality_inputs_changed": quality_inputs_changed,
            "quality_recompute_required": quality_present and quality_inputs_changed,
            "stage_inputs_preserved": stage_inputs_preserved,
            "instruction": (
                "quality_recompute_required가 true이면 현재 evidence 배열 기준으로 quality를 "
                "재계산해야 합니다."
            ),
        },
        "long_text_tools": ["get_speech", "get_speech_context", "get_bill_status"],
        "instruction": (
            "잘린 원문은 식별자별 전용 도구로 여세요. 후보 전체를 같은 응답에 다시 넣지 마세요."
        ),
    }
    if audit.compacted_values:
        budget["compacted_values"] = {
            name: audit.compacted_values[name] for name in sorted(audit.compacted_values)
        }
    if audit.omitted_top_level:
        budget["omitted_top_level"] = sorted(audit.omitted_top_level)
    if audit.section_count_overflow:
        budget["section_count_metadata_omitted"] = audit.section_count_overflow
    if audit.compacted_value_overflow:
        budget["compacted_value_metadata_omitted"] = audit.compacted_value_overflow
    return budget


def _refresh_contract(
    payload: dict[str, Any],
    budget: dict[str, Any],
    *,
    quality_present: bool,
    quality_inputs_before: str,
    stage_inputs_before: str,
) -> None:
    changed = quality_inputs_before != _quality_input_signature(payload)
    contract = budget.get("quality_contract")
    if not isinstance(contract, dict):
        contract = {}
        budget["quality_contract"] = contract
    contract.update(
        {
            "quality_present": quality_present,
            "quality_inputs_changed": changed,
            "quality_recompute_required": quality_present and changed,
            "stage_inputs_preserved": stage_inputs_before == _stage_input_signature(payload),
        }
    )


def _quality_input_signature(payload: Mapping[str, Any]) -> str:
    bills = payload.get("bills")
    speeches = payload.get("speeches")
    threads = payload.get("discussion_threads")
    speaker_counts: dict[str, int] = {}
    if isinstance(speeches, list):
        for speech in speeches:
            if not isinstance(speech, Mapping) or not speech.get("speaker"):
                continue
            speaker = str(speech["speaker"])
            speaker_counts[speaker] = speaker_counts.get(speaker, 0) + 1
    turn_count = 0
    cited_count = 0
    if isinstance(threads, list):
        for thread in threads:
            if not isinstance(thread, Mapping):
                continue
            turns = thread.get("turns")
            if not isinstance(turns, list):
                continue
            for turn in turns:
                turn_count += 1
                if isinstance(turn, Mapping) and all(
                    turn.get(field) for field in ("official_source", "source_locator")
                ):
                    cited_count += 1
    projection = {
        "bill_count": len(bills) if isinstance(bills, list) else 0,
        "speech_count": len(speeches) if isinstance(speeches, list) else 0,
        "thread_count": len(threads) if isinstance(threads, list) else 0,
        "turn_count": turn_count,
        "cited_count": cited_count,
        "speaker_counts": sorted(speaker_counts.items()),
        "stage": _quality_stage_projection(payload.get("stage_coverage")),
        "pagination": _quality_pagination_projection(payload.get("research_pagination")),
    }
    return hashlib.sha256(_canonical_bytes(projection)).hexdigest()


def _stage_input_signature(payload: Mapping[str, Any]) -> str:
    return hashlib.sha256(
        _canonical_bytes(_quality_stage_projection(payload.get("stage_coverage")))
    ).hexdigest()


def _quality_stage_projection(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    raw_requested = value.get("requested_stages")
    requested = (
        [str(stage).strip() for stage in raw_requested if str(stage).strip()]
        if isinstance(raw_requested, (list, tuple, set))
        else []
    )
    requested = list(dict.fromkeys(requested))
    raw_stages = value.get("stages")
    stages = raw_stages if isinstance(raw_stages, Mapping) else {}
    states: list[tuple[str, str | None]] = []
    for stage in requested:
        raw_stage = stages.get(stage)
        state = (
            str(raw_stage.get("state") or "").strip() if isinstance(raw_stage, Mapping) else None
        )
        states.append((stage, state))
    return {"requested_stages": requested, "states": states}


def _quality_pagination_projection(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, Mapping):
        return None
    return {
        "has_more": bool(
            value.get("has_more")
            or value.get("hasMore")
            or value.get("next_minutes_offset") is not None
        ),
        "complete": value.get("complete", value.get("overall_complete")),
    }


def _compact_text(item: dict[str, Any], name: str, limit: int) -> bool:
    value = item.get(name)
    if not isinstance(value, str) or len(value) <= limit:
        return False
    item[f"{name}_length"] = len(value)
    item[f"{name}_sha256"] = hashlib.sha256(value.encode("utf-8")).hexdigest()
    item[f"{name}_inline_complete"] = False
    item[name] = value[:limit].rstrip() + "…"
    return True


def _trim_list(
    payload: dict[str, Any],
    name: str,
    limit: int,
    audit: _BudgetAudit,
) -> None:
    values = payload.get(name)
    if not isinstance(values, list) or len(values) <= limit:
        return
    observed = audit.observed_count(name, len(values))
    payload[name] = values[:limit]
    audit.mark_count(name, observed=observed, returned=limit)


def _mark_inventory_page(section: dict[str, Any], *, observed: int) -> None:
    items = section.get("items")
    returned = len(items) if isinstance(items, list) else 0
    section.update(
        {
            "total": observed,
            "observed_total": observed,
            "returned_count": returned,
            "complete": returned == observed,
            "truncated": returned < observed,
            "selection": "ranked_prefix",
        }
    )


def _inventory_observed_total(
    section: Mapping[str, Any],
    fallback: int,
    audit: _BudgetAudit,
    name: str,
) -> int:
    raw_total = section.get("observed_total", section.get("total", fallback))
    reported = _non_negative_int(raw_total)
    return max(fallback, reported, audit.observed_count(f"scope_inventory.{name}", 0))


def _prioritized_keys(value: Mapping[Any, Any], priority: tuple[str, ...], limit: int) -> list[Any]:
    selected: list[Any] = []
    for name in priority:
        if name in value and name not in selected:
            selected.append(name)
    for key in sorted(value, key=str):
        if key not in selected:
            selected.append(key)
        if len(selected) >= limit:
            break
    return selected[:limit]


def _is_critical_field(name: str) -> bool:
    normalized = name.casefold()
    return any(fragment in normalized for fragment in _CRITICAL_FIELD_FRAGMENTS)


def _truncate_utf8(value: str, limit: int) -> str:
    encoded = value.encode("utf-8")
    if len(encoded) <= limit:
        return value
    if limit <= 3:
        return "" if limit == 0 else "." * limit
    return encoded[: limit - 3].decode("utf-8", errors="ignore").rstrip() + "…"


def _sync_synthesis_completion_check(payload: dict[str, Any]) -> None:
    """Reconcile the client checklist after transport has removed evidence."""

    action = payload.get("next_action")
    brief = payload.get("answer_brief")
    if (
        not isinstance(action, dict)
        or action.get("tool") is not None
        or not isinstance(brief, Mapping)
        or "synthesis_completion_check" not in action
    ):
        return
    action["synthesis_completion_check"] = build_synthesis_completion_check(brief)


def _settle_final_bytes(payload: dict[str, Any], budget: dict[str, Any]) -> int:
    for _ in range(12):
        size = _size(payload)
        if budget.get("final_bytes") == size:
            return size
        budget["final_bytes"] = size
    return _size(payload)


def _canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        default=str,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _value_size(value: Any) -> int:
    return len(_canonical_bytes(value))


def _size(payload: Mapping[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8"))


def _non_negative_int(value: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return 0


__all__ = ["MAX_BOUNDED_RESPONSE_BYTES", "enforce_bounded_response_budget"]
