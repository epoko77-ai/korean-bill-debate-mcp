from __future__ import annotations

import json

from kasm.research.contracts import CoverageLedger, EvidenceCoverage, EvidenceType
from kasm.research.coverage_view import (
    MAX_GAP_EXAMPLE_CHARACTERS,
    MAX_GAP_KINDS,
    gap_kind,
    public_coverage,
)
from kasm.research.overview_transport import OverviewCoverageAxisSummary


def _other_agendas(count: int) -> tuple[str, ...]:
    return tuple(
        f"evidence_graph:missing_bill:agenda:kna:22:committee:2024-09-09:054082:agenda-{index:04d}"
        ":agenda bill number is absent from accepted bills"
        for index in range(count)
    )


def _ledger(*entries: tuple[EvidenceType, tuple[str, ...]]) -> CoverageLedger:
    return CoverageLedger(
        tuple(evidence_type for evidence_type, _reasons in entries),
        tuple(
            EvidenceCoverage(evidence_type, None, 10, 5, gap_reasons=reasons)
            for evidence_type, reasons in entries
        ),
    )


def test_gap_kind_keeps_the_shared_part_and_drops_the_record() -> None:
    assert gap_kind("bill_status_missing:2200330") == "bill_status_missing"
    assert gap_kind(_other_agendas(1)[0]) == "evidence_graph:missing_bill"
    assert (
        gap_kind("full_text_corpus:corpus_recall_provider_unconfigured")
        == "full_text_corpus:corpus_recall_provider_unconfigured"
    )
    assert gap_kind("document_failed:document_17a3:parse_error") == "document_failed"
    assert gap_kind("upstream timeout") == "upstream timeout"


def test_thousands_of_gaps_on_every_axis_become_one_accounted_line() -> None:
    noise = _other_agendas(3_000)
    ledger = _ledger(
        (EvidenceType.BILLS, noise),
        (EvidenceType.AGENDAS, noise),
        (EvidenceType.SPEECHES, (*noise, "document_failed:minutes_1:timeout")),
    )
    stored = ledger.to_dict()

    view = public_coverage(stored)

    assert len(json.dumps(stored, ensure_ascii=False)) > 1_000_000
    assert len(json.dumps(view, ensure_ascii=False)) < 3_000
    # A source that was not read comes before the links between read records.
    assert [item["kind"] for item in view["gap_summary"]] == [
        "document_failed",
        "evidence_graph:missing_bill",
    ]
    linked = view["gap_summary"][1]
    assert linked["records"] == 3_000
    assert linked["affects"] == ["bills", "agendas", "speeches"]
    assert linked["meaning_ko"]
    assert linked["example"] == noise[0]
    assert view["complete"] is False
    assert view["requested"] == stored["requested"]


def test_axis_counts_and_hashes_match_the_overview_of_the_same_ledger() -> None:
    ledger = _ledger((EvidenceType.BILLS, _other_agendas(3)), (EvidenceType.AGENDAS, ()))

    view = public_coverage(ledger.to_dict())

    for entry in ledger.entries:
        axis = view["evidence"][entry.evidence_type.value]
        overview = OverviewCoverageAxisSummary.from_coverage(entry)
        assert "gap_reasons" not in axis
        assert axis["gap_reason_count"] == overview.gap_reason_count
        assert axis["gap_reasons_hash"] == overview.gap_reasons_hash
        assert axis["complete"] is entry.complete


def test_a_counted_gap_reports_its_records_but_a_bill_number_is_not_a_count() -> None:
    ledger = _ledger(
        (
            EvidenceType.BILLS,
            (
                "bill_full_text_candidate_universe_not_scanned:22197",
                "bill_status_missing:2200330",
                "bill_status_missing:2200370",
            ),
        )
    )

    summary = {
        item["kind"]: item for item in public_coverage(ledger.to_dict())["gap_summary"]
    }

    assert summary["bill_full_text_candidate_universe_not_scanned"]["records"] == 22197
    assert summary["bill_status_missing"]["records"] == 2
    assert summary["bill_status_missing"]["example"] == "bill_status_missing:2200330"


def test_unknown_kinds_are_bounded_and_the_rest_is_counted() -> None:
    reasons = tuple(f"unforeseen problem {index} " + "x" * 500 for index in range(100))

    view = public_coverage(_ledger((EvidenceType.BILLS, reasons)).to_dict())

    assert len(view["gap_summary"]) == MAX_GAP_KINDS
    assert view["gap_kinds_not_shown"] == 100 - MAX_GAP_KINDS
    assert view["gap_records_not_shown"] == 100 - MAX_GAP_KINDS
    assert all(len(item["kind"]) <= MAX_GAP_EXAMPLE_CHARACTERS for item in view["gap_summary"])


def test_a_complete_ledger_has_an_empty_summary_and_the_input_is_untouched() -> None:
    ledger = CoverageLedger(
        (EvidenceType.BILLS,), (EvidenceCoverage(EvidenceType.BILLS, 1, 1, 1),)
    )
    stored = ledger.to_dict()

    view = public_coverage(stored)

    assert view["complete"] is True
    assert view["gap_summary"] == []
    assert stored == ledger.to_dict()


def test_a_pending_state_without_evidence_axes_is_passed_through() -> None:
    pending = {"state": "pending", "complete": False, "warning_codes": ["pending"]}
    assert public_coverage(pending) == pending
