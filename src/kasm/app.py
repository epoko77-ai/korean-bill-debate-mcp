"""Default local application wiring and dependency-free sample dataset."""

from __future__ import annotations

import hashlib
import math
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import fields
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from kasm.core.models import Bill, Meeting, Speech, pending_bill_progress
from kasm.core.quality import issue_quality
from kasm.core.relations import infer_question_answer_relations
from kasm.core.remarks import RemarkKind, classify_remark
from kasm.indexing.embeddings import HashEmbeddingProvider, SentenceTransformersProvider
from kasm.indexing.vector import ExactVectorIndex, FaissVectorIndex
from kasm.mcp.tools import ServiceContext, extract_bill_numbers
from kasm.research.relevance import (
    BillDateBasis,
    RelevanceCriteria,
    RelevanceResult,
    evaluate_candidate,
    is_generic_term,
    is_policy_action,
)
from kasm.search.filters import SearchFilters
from kasm.search.hybrid import HybridSearch
from kasm.search.law_names import law_subject
from kasm.search.lexical import WORDS, LexicalSearch, fts_match_expression, query_terms
from kasm.search.semantic import SemanticSearch
from kasm.search.terminology import LEGAL_TERMINOLOGY, TermCategory, committee_names
from kasm.storage.database import Database
from kasm.storage.repositories import (
    BillDocumentRepository,
    BillRepository,
    MeetingRepository,
    SpeechRelationRepository,
    SpeechRepository,
)

_COMMITTEE_TOPIC_HINTS = (
    (
        "법제사법위원회",
        (
            "검찰",
            "수사권",
            "보완수사",
            "중수청",
            "공소청",
            "형사소송법",
            "법왜곡죄",
            "대법원장",
            "압수수색",
            "국선변호",
            "공소심의",
            "구속기간",
            "조건부 석방",
            "임금체불",
            "이상동기범죄",
            "불법 도박",
            "방화범",
            "명예훼손죄",
            "간이공판",
            "수용자",
            "주택임대차보호법",
        ),
    ),
    (
        "문화체육관광위원회",
        ("문체위", "대한축구협회", "축구협회", "문화체육", "문화예술", "K-컬처", "관광"),
    ),
    (
        "과학기술정보방송통신위원회",
        (
            "과방위",
            "인공지능 산업",
            "AI 산업",
            "AI 생태계",
            "AI 대전환",
            "AI 기본법",
            "디지털 포용법",
            "통신 정책",
            "방송 정책",
            "방송 개혁",
            "미디어 환경",
        ),
    ),
    (
        "재정경제기획위원회",
        (
            "재정정책",
            "세제",
            "국세청",
            "세무조사",
            "관세",
            "통상 환경",
            "수출입은행",
            "정책금융",
            "국가데이터처",
            "물가",
            "민생경제",
            "예산 집행",
            "재정 건전성",
        ),
    ),
    (
        "기후에너지환경노동위원회",
        ("기후위기", "에너지전환", "산업 전환", "비정규직", "노동자", "고용노동"),
    ),
    (
        "농림축산식품해양수산위원회",
        ("농업", "농림", "축산", "수산", "한우", "식량"),
    ),
    (
        "정무위원회",
        ("정무위", "홈플러스", "MBK", "금융 공공성", "공정거래", "국민권익", "보훈"),
    ),
)

# Committees recognised by name only; they have no unambiguous topic phrases above.
_NAMED_COMMITTEES = (
    "교육위원회",
    "국방위원회",
    "국토교통위원회",
    "기획재정위원회",
    "문화체육관광위원회",
    "보건복지위원회",
    "성평등가족위원회",
    "여성가족위원회",
    "예산결산특별위원회",
    "외교통일위원회",
    "재정경제기획위원회",
    "행정안전위원회",
    "환경노동위원회",
)
_COMMITTEE_NAMES = tuple(
    dict.fromkeys(
        (*(committee for committee, _hints in _COMMITTEE_TOPIC_HINTS), *_NAMED_COMMITTEES)
    )
)

_BILL_TITLE_HINTS = (
    (
        (
            "AI 기본법",
            "AI기본법",
            "인공지능 기본법",
            "인공지능 발전과 신뢰 기반 조성",
        ),
        "인공지능 기본법",
    ),
    (("보완수사", "수사권", "중수청", "공소청", "검사 직접수사"), "형사소송법"),
    (("주택임대차", "임대차보호"), "주택임대차보호법"),
)
# A reviewed neighbour concept supports a match but never equals the user's own word.
_TOPIC_KIND_WEIGHTS = {
    "statute": 1.0,
    "issue": 1.0,
    "related_statute": 0.4,
    "related_issue": 0.4,
}
_ACTION_WEIGHT = 0.2
_ASKS_OFFICIALS = re.compile(r"(?:정부|장관|차관|부처)(?:의|측)?\s*(?:답변|입장|의견|설명|해명)")
_ANSWERING_SPEAKER = re.compile(
    r"^\s*(?:증인|정부위원)|총리|장관|차관|처장|청장|실장|국장|과장|정책관|심의관|사장|회장|총재|후보자"
)
_LAW_NAME = re.compile(r"^.+?(?:법률|법)(?=\s|안|$)")
# "국가를 당사자로 하는" names one law; its first word alone names any of them.
_TITLE_OPENING_WORDS = 3
# An agenda label can outlast its bill when the minutes print no next heading.
_AGENDA_SPEECH_LIMIT = 40
_BRIEF_REMARK_CHARS = 40
_MIN_ARGUMENT_CHARS = 14
_REMARK_LIMIT = 16
_RANKED_LIMIT = 100
_RANKED_POOL = 5
_BILL_INVENTORY_LIMIT = 50
_SPEECH_INVENTORY_LIMIT = 50
_LINK_INVENTORY_LIMIT = 100


def is_committee_name(term: str) -> bool:
    """Return whether *term* names a standing committee, which scopes a topic but is not one."""

    return term in _COMMITTEE_NAMES


def infer_issue_committee(query: str) -> str | None:
    """Infer a committee only for high-signal institutional topic phrases."""
    folded = query.casefold()
    # "기후에너지환경노동위원회" contains "환경노동위원회": the longest name wins.
    named = [committee for committee in _COMMITTEE_NAMES if committee.casefold() in folded]
    if named:
        return max(named, key=len)
    for committee, hints in _COMMITTEE_TOPIC_HINTS:
        if any(hint.casefold() in folded for hint in hints):
            return committee
    return None


def infer_bill_title_query(query: str) -> str | None:
    """Map policy language to a statute title only when the relationship is unambiguous."""
    folded = query.casefold()
    for hints, title in _BILL_TITLE_HINTS:
        if any(hint.casefold() in folded for hint in hints):
            return title
    return None


def _iso_date_or_none(value: str | None) -> date | None:
    if value is None:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


class LocalServices:
    def __init__(self, database: Database, hybrid: HybridSearch | None = None) -> None:
        self.database = database
        self.meetings = MeetingRepository(database)
        self.speeches = SpeechRepository(database)
        self.bills = BillRepository(database)
        self.bill_documents = BillDocumentRepository(database)
        self.lexical = LexicalSearch(database)
        self.hybrid = hybrid

    def search(self, query: str, **filters: Any) -> list[dict[str, Any]]:
        terms = query_terms(query)
        # Public tools validate their own small response limit.  Internal
        # inventory builders deliberately pass the complete cache row count so
        # the core selection can be accompanied by a lossless candidate map.
        limit = max(1, int(filters.get("limit", 10)))
        # The index also covers the agenda, so "예, 맞습니다." under a matching title is a hit.
        # Read further down the list and put the speeches that say something first.
        wanted, limit = limit, limit * _RANKED_POOL if limit <= _RANKED_LIMIT else limit
        search_filters = _search_filters(filters)
        rows = (
            self.hybrid.search(
                query,
                search_filters,
                limit=limit,
                candidate_limit=limit,
            )
            if self.hybrid is not None
            else self.lexical.search(query, search_filters, candidate_limit=limit)
        )
        if limit > wanted:
            said = [term.casefold() for term in terms]
            rows = sorted(
                rows,
                key=lambda row: not (
                    _argues_something(row) and any(term in row["text"].casefold() for term in said)
                ),
            )[:wanted]
        include_context = filters.get("include_context", True)
        return self._speech_items(rows, terms, include_context=include_context)

    def _speech_items(
        self, rows: Iterable[dict[str, Any]], terms: list[str], *, include_context: bool
    ) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for rank, row in enumerate(rows, 1):
            item = dict(row)
            item["speech_id"] = item.pop("id")
            item["speaker"] = item.pop("speaker_name")
            item.setdefault("lexical_rank", rank)
            item.setdefault("semantic_rank", None)
            item.setdefault("hybrid_score", 1.0 / (60 + rank))
            item["matched_terms"] = [
                term for term in terms if term.casefold() in row["text"].casefold()
            ]
            if include_context:
                context = self.speeches.context(item["speech_id"], before=1, after=1)
                before = [speech.text for speech in context if speech.sequence < row["sequence"]]
                after = [speech.text for speech in context if speech.sequence > row["sequence"]]
                item["context_before"] = before[-1] if before else None
                item["context_after"] = after[0] if after else None
            item["citation"] = {
                "official_url": item.get("official_source"),
                "source_locator": item.get("source_locator"),
                "meeting": item.get("meeting"),
                "date": item.get("date"),
                "speaker": item.get("speaker"),
            }
            results.append(item)
        return results

    def get(self, speech_id: str) -> dict[str, Any] | None:
        row = self.database.connection.execute(
            """SELECT s.*, m.title AS meeting, m.committee_name_ko AS committee,
                      m.date, m.source_url AS official_source,
                      m.source_hash AS meeting_source_hash, m.retrieved_at
               FROM speeches s JOIN meetings m ON m.id = s.meeting_id
               WHERE s.id = ?""",
            (speech_id,),
        ).fetchone()
        return dict(row) if row is not None else None

    def context(self, speech_id: str, before: int = 2, after: int = 2) -> dict[str, Any]:
        speeches = self.speeches.context(speech_id, before, after)
        relations = self.database.connection.execute(
            """SELECT * FROM speech_relations
               WHERE source_speech_id = ? OR target_speech_id = ?
               ORDER BY source_speech_id, target_speech_id, relation_type""",
            (speech_id, speech_id),
        ).fetchall()
        return {
            "speech_id": speech_id,
            "speeches": speeches,
            "relations": [dict(row) for row in relations],
        }

    def list_committees(
        self, assembly_term: int | None = None, query: str | None = None
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if assembly_term is not None:
            clauses.append("assembly_term = ?")
            parameters.append(assembly_term)
        if query:
            clauses.append("(committee_name_ko LIKE ? OR committee_name_en LIKE ?)")
            parameters.extend([f"%{query}%", f"%{query}%"])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.database.connection.execute(
            f"""SELECT committee_id, committee_name_ko, committee_name_en,
                       MIN(date) AS date_from, MAX(date) AS date_to
                FROM meetings {where}
                GROUP BY committee_id, committee_name_ko, committee_name_en
                ORDER BY committee_name_ko""",
            parameters,
        ).fetchall()
        return [dict(row) for row in rows]

    def list_meetings(self, **filters: Any) -> list[dict[str, Any]]:
        clauses: list[str] = []
        parameters: list[Any] = []
        if filters.get("committee") is not None:
            names = committee_names(filters["committee"])
            clauses.append(f"committee_name_ko IN ({', '.join('?' * len(names))})")
            parameters.extend(names)
        for key, column in (
            ("date_from", "date"),
            ("date_to", "date"),
            ("meeting_type", "meeting_type"),
        ):
            if filters.get(key) is not None:
                operator = ">=" if key == "date_from" else "<=" if key == "date_to" else "="
                clauses.append(f"{column} {operator} ?")
                parameters.append(filters[key])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.database.connection.execute(
            f"SELECT * FROM meetings {where} ORDER BY date DESC, id", parameters
        ).fetchall()
        return [dict(row) for row in rows]

    def search_bills(self, query: str, **filters: Any) -> list[dict[str, Any]]:
        include_documents = bool(filters.get("include_documents", True))
        normalized_query = query.strip()
        if normalized_query.isdigit():
            row = self.database.connection.execute(
                "SELECT * FROM bills WHERE bill_no = ?", (normalized_query,)
            ).fetchone()
            return (
                [
                    self._bill_payload(
                        dict(row),
                        query=query,
                        include_documents=include_documents,
                    )
                ]
                if row
                else []
            )
        exact_rows = self._bills_by_number(extract_bill_numbers(normalized_query))
        bound = LEGAL_TERMINOLOGY.bound_words(query)
        terms = [term for term in query_terms(query) if term not in bound] or query_terms(query)
        title_terms = [*terms, *reviewed_terms(query)]
        clauses = ["bills_fts MATCH ?"]
        parameters: list[Any] = [fts_match_expression(terms)]
        if filters.get("assembly_term") is not None:
            clauses.append("b.assembly_term = ?")
            parameters.append(filters["assembly_term"])
        if filters.get("committee"):
            names = committee_names(filters["committee"])
            clauses.append(f"({' OR '.join(['b.committee LIKE ?'] * len(names))})")
            parameters.extend(f"%{name}%" for name in names)
        status = filters.get("status")
        if status == "pending":
            clauses.append("COALESCE(TRIM(b.process_result), '') = ''")
        elif status == "processed":
            clauses.append("COALESCE(TRIM(b.process_result), '') <> ''")
        parameters.append(max(1, int(filters.get("limit", 10))))
        rows = self.database.connection.execute(
            f"""SELECT b.* FROM bills_fts JOIN bills b ON b.rowid = bills_fts.rowid
                WHERE {" AND ".join(clauses)} ORDER BY bm25(bills_fts), b.proposed_at DESC
                LIMIT ?""",
            parameters,
        ).fetchall()
        # A bill number written inside a sentence is an identity, not a keyword:
        # it outranks lexical hits and any committee inferred from the wording.
        # Compound titles ("배달플랫폼") follow, because no token starts with the term.
        results = list(
            {
                row["id"]: row
                for row in (
                    *exact_rows,
                    *(dict(row) for row in rows),
                    *self._bills_by_title_part(title_terms, clauses[1:], parameters[1:]),
                )
            }.values()
        )
        document_clauses = ["bill_documents_fts MATCH ?"]
        document_parameters: list[Any] = [fts_match_expression(terms)]
        if filters.get("assembly_term") is not None:
            document_clauses.append("b.assembly_term = ?")
            document_parameters.append(filters["assembly_term"])
        if filters.get("committee"):
            names = committee_names(filters["committee"])
            document_clauses.append(f"({' OR '.join(['b.committee LIKE ?'] * len(names))})")
            document_parameters.extend(f"%{name}%" for name in names)
        if status == "pending":
            document_clauses.append("COALESCE(TRIM(b.process_result), '') = ''")
        elif status == "processed":
            document_clauses.append("COALESCE(TRIM(b.process_result), '') <> ''")
        document_parameters.append(max(1, int(filters.get("limit", 10))))
        document_rows = self.database.connection.execute(
            f"""SELECT DISTINCT b.* FROM bill_documents_fts
                JOIN bill_documents d ON d.rowid = bill_documents_fts.rowid
                JOIN bills b ON b.id = d.bill_id
                WHERE {" AND ".join(document_clauses)}
                ORDER BY b.proposed_at DESC LIMIT ?""",
            document_parameters,
        ).fetchall()
        seen = {row["id"] for row in results}
        for row in document_rows:
            if row["id"] not in seen:
                results.append(dict(row))
                seen.add(row["id"])
        limit = max(1, int(filters.get("limit", 10)))
        return [
            self._bill_payload(
                row,
                query=query,
                include_documents=include_documents,
            )
            for row in results[:limit]
        ]

    def _bills_by_number(self, bill_numbers: list[str]) -> list[dict[str, Any]]:
        rows = (
            self.database.connection.execute(
                "SELECT * FROM bills WHERE bill_no = ?", (bill_no,)
            ).fetchone()
            for bill_no in bill_numbers
        )
        return [dict(row) for row in rows if row is not None]

    def bills_by_number(self, bill_numbers: Iterable[str]) -> list[dict[str, Any]]:
        """Return stored bills in the given order, without their documents."""

        return [
            self._bill_payload(row, include_documents=False)
            for row in self._bills_by_number(list(bill_numbers))
        ]

    def _bills_by_title_part(
        self, terms: list[str], clauses: list[str], parameters: list[Any]
    ) -> list[dict[str, Any]]:
        """Return bills whose title contains a topic term, under the caller's filters and limit."""

        parts = [term for term in terms if len(term) > 1 and not is_generic_term(term.casefold())]
        if not parts:
            return []
        title = " OR ".join("instr(b.name, ?) > 0" for _part in parts)
        rows = self.database.connection.execute(
            f"""SELECT b.* FROM bills b WHERE {" AND ".join((f"({title})", *clauses))}
                ORDER BY b.proposed_at DESC, b.bill_no LIMIT ?""",
            [*parts, *parameters],
        ).fetchall()
        return [dict(row) for row in rows]

    def _title_frequency(self, terms: Iterable[str]) -> dict[str, int]:
        """Count cached bill titles per term, ignoring the spacing of either side."""

        count = "SELECT count(*) FROM bills WHERE instr(replace(name, ' ', ''), ?) > 0"
        return {
            term: int(self.database.connection.execute(count, (term,)).fetchone()[0])
            for term in terms
        }

    def get_bill_status(self, bill_id_or_no: str) -> dict[str, Any] | None:
        row = self.database.connection.execute(
            "SELECT * FROM bills WHERE id = ? OR bill_no = ?", (bill_id_or_no, bill_id_or_no)
        ).fetchone()
        if not row:
            return None
        result = self._bill_payload(dict(row))
        related = self.database.connection.execute(
            """SELECT s.id AS speech_id, s.speaker_name AS speaker, s.text,
                      m.title AS meeting, m.committee_name_ko AS committee, m.meeting_type,
                      l.relation_type, l.confidence, l.evidence
               FROM speech_bill_links l JOIN speeches s ON s.id = l.speech_id
               JOIN meetings m ON m.id = s.meeting_id WHERE l.bill_id = ?
               ORDER BY l.confidence DESC, m.date DESC, s.id""",
            (result["id"],),
        ).fetchall()
        result["related_speeches"] = [dict(item) for item in related]
        result["related_speeches_count"] = len(related)
        result["related_speeches_complete"] = True
        return result

    def explore_issue(
        self,
        query: str,
        limit: int = 20,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        assembly_term: int | None = None,
        committee: str | None = None,
        remarks: int = _REMARK_LIMIT,
        meeting_type: str | None = None,
    ) -> dict[str, Any]:
        """Return the bills (at most *limit*) and the remarks on an issue.

        "법안 3개" says nothing about how many remarks are worth reading, so remarks that
        argue something are returned up to *remarks* even when *limit* is smaller.
        """

        limit = max(1, int(limit))
        inferred_committee = committee or infer_issue_committee(query)
        speech_cache_total = self._table_count("speeches")
        subject_terms = _subject_terms(
            query, self._bills_by_number(extract_bill_numbers(query))
        )
        spoken_terms = _spoken_terms(subject_terms)
        speech_options: dict[str, Any] = {
            "limit": max(1, speech_cache_total),
            "include_context": False,
            "committee": inferred_committee,
            **({"date_from": date_from} if date_from else {}),
            **({"date_to": date_to} if date_to else {}),
            **({"assembly_term": assembly_term} if assembly_term is not None else {}),
            **({"meeting_type": meeting_type} if meeting_type else {}),
        }
        all_speeches = self.search(
            " ".join(spoken_terms) if spoken_terms and self.hybrid is None else query,
            **speech_options,
        )
        if self.hybrid is None:
            all_speeches = self._with_title_citations(all_speeches, subject_terms, speech_options)
            all_speeches = self._with_agenda_speeches(all_speeches, subject_terms, speech_options)
        ranked_speeches = list(all_speeches)
        if self.hybrid is None:
            content_terms = set(query_terms(" ".join(spoken_terms)))
            # "전자담배 규제" is about one subject: "규제" ranks a remark, it is not required.
            required = min(
                2,
                len(
                    _concepts(
                        (term for term in content_terms if not is_policy_action(term)),
                        spoken_terms,
                    )
                ),
            )
            focused = [
                item
                for item in ranked_speeches
                if len(
                    _concepts(content_terms.intersection(item["matched_terms"]), spoken_terms)
                )
                >= required
            ]
            if focused:
                ranked_speeches = focused
            # A speech that shares only "강화" or "반대" is no evidence on the subject.
            bound = LEGAL_TERMINOLOGY.bound_words(query)
            subjects = {
                term
                for term in content_terms
                if not is_policy_action(term) and term not in bound
            }
            if subjects:
                ranked_speeches = [
                    item for item in ranked_speeches if subjects.intersection(item["matched_terms"])
                ]
            asks_officials = _ASKS_OFFICIALS.search(query) is not None
            ranked_speeches.sort(
                key=lambda item: (
                    asks_officials and not _is_answering_official(item),
                    not _argues_something(item),
                    # A debate held on the law itself comes before a passing mention of it.
                    not item.get("on_asked_law_agenda", False),
                    len(str(item.get("text") or "")) < _BRIEF_REMARK_CHARS
                    and bool(item.get("on_asked_law_agenda")),
                )
            )
        chosen = ranked_speeches[:limit] + [
            item for item in ranked_speeches[limit:remarks] if _argues_something(item)
        ]
        speeches = [self._with_adjacent_context(item) for item in chosen]
        # A cached speech that shares only "개정" with the question is not omitted evidence.
        speech_inventory = [self._speech_inventory_item(item) for item in ranked_speeches]

        bill_cache_total = self._table_count("bills")
        all_bills = self.search_bills(
            query,
            limit=max(1, bill_cache_total),
            committee=inferred_committee,
            include_documents=False,
            **({"assembly_term": assembly_term} if assembly_term is not None else {}),
        )
        inferred_bill_query = infer_bill_title_query(query)
        if inferred_bill_query:
            inferred_bills = self.search_bills(
                inferred_bill_query,
                limit=max(1, bill_cache_total),
                committee=inferred_committee,
                include_documents=False,
                **({"assembly_term": assembly_term} if assembly_term is not None else {}),
            )
            seen = {str(bill["id"]) for bill in all_bills}
            all_bills.extend(bill for bill in inferred_bills if str(bill["id"]) not in seen)

        linked_bill_rows = self._linked_bills_for_speeches(
            [item["speech_id"] for item in all_speeches]
        )
        seen_bill_ids = {str(bill["id"]) for bill in all_bills}
        for row in linked_bill_rows:
            if str(row["id"]) in seen_bill_ids:
                continue
            all_bills.append(self._bill_payload(dict(row), include_documents=False))
            seen_bill_ids.add(str(row["id"]))
        links = self._links_for_bills([str(bill["id"]) for bill in all_bills])
        bills = self._select_relevant_bills(
            query,
            all_bills,
            all_speeches,
            links,
            limit=limit,
            committee=inferred_committee,
            date_from=date_from,
            date_to=date_to,
            statute_title=inferred_bill_query,
        )
        selected_bill_ids = {str(bill.get("id") or "") for bill in bills}
        selected_speech_ids = {str(speech.get("speech_id") or "") for speech in speeches}
        selected_links = [
            link
            for link in links
            if str(link.get("bill_id") or "") in selected_bill_ids
            and str(link.get("speech_id") or "") in selected_speech_ids
        ][:_LINK_INVENTORY_LIMIT]
        eligible_bill_count = sum(
            bool((bill.get("selection_relevance") or {}).get("eligible_for_synthesis"))
            for bill in all_bills
        )
        threads = self._discussion_threads(speeches)
        payload = {
            "query": query,
            "inferred_committee": inferred_committee,
            "inferred_bill_query": inferred_bill_query,
            "bills": bills,
            "speeches": speeches,
            "discussion_threads": threads,
            "timeline": self._issue_timeline(bills, threads),
            "links": selected_links,
            "scope_inventory": {
                "cache_scope": {
                    "complete": True,
                    "official_source_complete": False,
                    "note": (
                        "현재 로컬 캐시에 저장된 자료에 대한 전건 지도입니다. "
                        "열린국회 전체 범위의 완전성을 뜻하지 않습니다."
                    ),
                },
                "bill_candidates": _bounded_inventory(
                    [self._bill_inventory_item(item) for item in all_bills],
                    limit=_BILL_INVENTORY_LIMIT,
                ),
                "speech_candidates": _bounded_inventory(
                    speech_inventory,
                    limit=_SPEECH_INVENTORY_LIMIT,
                ),
                "links": _bounded_inventory(
                    links,
                    limit=_LINK_INVENTORY_LIMIT,
                ),
                "selected_for_synthesis": {
                    "selection_limit": limit,
                    "bill_count": len(bills),
                    "eligible_bill_count": eligible_bill_count,
                    "speech_count": len(speeches),
                    "discussion_thread_count": len(threads),
                    "bill_selection_complete": len(bills) == eligible_bill_count,
                    "speech_selection_complete": len(speeches) == len(speech_inventory),
                    "note": (
                        "bills·speeches·discussion_threads는 빠른 핵심 확인용입니다. "
                        "전체 후보와 관계는 bill_candidates·speech_candidates·links에 "
                        "있으며, 선택한 원문은 get_bill_status·get_speech로 여세요."
                    ),
                },
            },
            "graph": {
                "node_types": [
                    "bill",
                    "bill_document",
                    "committee",
                    "meeting",
                    "person",
                    "speech",
                ],
                "edge_types": [
                    "HAS_REVIEW_REPORT",
                    "REFERRED_TO",
                    "HELD",
                    "SPOKE_IN",
                    "MENTIONS",
                    "REPLIES_TO",
                ],
            },
        }
        payload["quality"] = issue_quality(payload)
        return payload

    def _with_title_citations(
        self,
        speeches: list[dict[str, Any]],
        subject_terms: Iterable[str],
        options: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Add speeches that cite the full title of a law asked for by its everyday name.

        In committee, 스토킹방지법 is read out as "스토킹방지 및 피해자보호 등에 관한 법률".
        """

        found = {str(item["speech_id"]): item for item in speeches}
        for term in subject_terms:
            title = _statute_title(term)
            words = title.split()
            if title == term or len(words) < 2:
                continue
            opening = _letters(" ".join(words[:_TITLE_OPENING_WORDS]))
            for item in self.search(words[0], **options):
                if opening not in _letters(str(item.get("text") or "")):
                    continue
                known = found.setdefault(str(item["speech_id"]), item)
                known["matched_terms"] = list(
                    dict.fromkeys((*known["matched_terms"], term, *_spoken_terms((term,))))
                )
        return list(found.values())

    def _with_agenda_speeches(
        self,
        speeches: list[dict[str, Any]],
        subject_terms: Iterable[str],
        options: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Add what was said while a bill on the subject was the only one on the table.

        Members then argue about "과태료" or "형벌" without repeating the name of the bill.
        """

        subjects = {
            term: _letters(" ".join(_statute_title(term).split()[:_TITLE_OPENING_WORDS]))
            for term in subject_terms
            if not is_policy_action(term)
        }
        filters = _search_filters(options)
        found = {str(item["speech_id"]): item for item in speeches}
        for meeting_id, agenda in self.lexical.single_bill_agendas(filters):
            title = _letters(agenda)
            named = [term for term, opening in subjects.items() if opening and opening in title]
            if not named:
                continue
            rows = self.lexical.under_agenda(meeting_id, agenda, limit=_AGENDA_SPEECH_LIMIT)
            for item in self._speech_items(rows, list(subjects), include_context=False):
                known = found.setdefault(str(item["speech_id"]), item)
                known["matched_terms"] = list(
                    dict.fromkeys(
                        (*known["matched_terms"], *named, *_spoken_terms(named))
                    )
                )
                known["on_asked_law_agenda"] = any(term.endswith("법") for term in named)
        return list(found.values())

    def _table_count(self, table: str) -> int:
        if table not in {"bills", "speeches"}:
            raise ValueError("unsupported inventory table")
        return int(self.database.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0])

    def _linked_bills_for_speeches(self, speech_ids: list[str]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for chunk in _chunks(speech_ids):
            placeholders = ",".join("?" for _ in chunk)
            fetched = self.database.connection.execute(
                f"""SELECT b.*, l.relation_type AS linked_by,
                           l.confidence AS link_confidence, l.evidence AS link_evidence
                    FROM speech_bill_links l JOIN bills b ON b.id = l.bill_id
                    WHERE l.speech_id IN ({placeholders})
                    ORDER BY l.confidence DESC, b.proposed_at DESC, b.id""",
                chunk,
            ).fetchall()
            rows.extend(dict(row) for row in fetched)
        unique: dict[str, dict[str, Any]] = {}
        for row in sorted(
            rows,
            key=lambda item: (
                -float(item.get("link_confidence") or 0.0),
                str(item.get("proposed_at") or ""),
                str(item["id"]),
            ),
        ):
            unique.setdefault(str(row["id"]), row)
        return list(unique.values())

    def _links_for_bills(self, bill_ids: list[str]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for chunk in _chunks(bill_ids):
            placeholders = ",".join("?" for _ in chunk)
            fetched = self.database.connection.execute(
                f"""SELECT * FROM speech_bill_links WHERE bill_id IN ({placeholders})
                    ORDER BY confidence DESC, bill_id, speech_id, relation_type""",
                chunk,
            ).fetchall()
            rows.extend(dict(row) for row in fetched)
        return sorted(
            rows,
            key=lambda item: (
                -float(item.get("confidence") or 0.0),
                str(item.get("bill_id") or ""),
                str(item.get("speech_id") or ""),
                str(item.get("relation_type") or ""),
            ),
        )

    def _select_relevant_bills(
        self,
        query: str,
        candidates: list[dict[str, Any]],
        speeches: list[dict[str, Any]],
        links: list[dict[str, Any]],
        *,
        limit: int,
        committee: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        statute_title: str | None = None,
    ) -> list[dict[str, Any]]:
        """Choose the strict core while retaining every candidate in the map."""

        criteria = RelevanceCriteria.from_query(
            query,
            statute_terms=((statute_title,) if statute_title else ()),
            committees=((committee,) if committee else ()),
            date_from=_iso_date_or_none(date_from),
            date_to=_iso_date_or_none(date_to),
            bill_date_basis=BillDateBasis.ANY,
        )
        speech_text = {
            str(speech.get("speech_id") or ""): str(speech.get("text") or "") for speech in speeches
        }
        links_by_bill: dict[str, list[dict[str, Any]]] = {}
        for link in links:
            links_by_bill.setdefault(str(link.get("bill_id") or ""), []).append(link)
        document_texts = self._bill_document_texts(
            [str(candidate.get("id") or "") for candidate in candidates]
        )

        evaluated: list[tuple[dict[str, Any], RelevanceResult]] = []
        for candidate in candidates:
            bill_id = str(candidate.get("id") or "")
            supporting_text = [document_texts.get(bill_id, "")]
            for link in links_by_bill.get(bill_id, []):
                supporting_text.extend(
                    (
                        str(link.get("evidence") or ""),
                        speech_text.get(str(link.get("speech_id") or ""), ""),
                    )
                )
            scored_candidate = {
                **candidate,
                "description": "\n".join(text for text in supporting_text if text.strip()),
            }
            result = evaluate_candidate(scored_candidate, criteria)
            evaluated.append((candidate, result))

        accepted = [(candidate, result) for candidate, result in evaluated if result.relevant]
        canonical_terms = {
            *criteria.statute_terms,
            *criteria.issue_terms,
        }
        if accepted and canonical_terms:
            best_tier = min(
                _bill_relevance_tier(result, canonical_terms, criteria)
                for _candidate, result in accepted
            )
            accepted = [
                (candidate, result)
                for candidate, result in accepted
                if _bill_relevance_tier(result, canonical_terms, criteria) == best_tier
            ]

        title_matches = _title_matches([result for _candidate, result in accepted])
        # Once a bill names the subject, sharing only "강화" or "처벌" is no match.
        on_subject = {
            candidate_id
            for candidate_id, found in title_matches.items()
            if any(not is_policy_action(term) for _kind, term in found)
        }
        if on_subject:
            accepted = [item for item in accepted if item[1].candidate_id in on_subject]
        specificity = _topic_specificity(
            title_matches,
            self._title_frequency({term for found in title_matches.values() for _, term in found}),
            total=self._table_count("bills"),
        )
        accepted.sort(
            key=lambda item: (
                _bill_relevance_tier(item[1], canonical_terms, criteria),
                -specificity[item[1].candidate_id],
                -item[1].score,
                -_bill_proposed_ordinal(item[0].get("proposed_at")),
                str(item[0].get("bill_no") or ""),
                str(item[0].get("id") or ""),
            )
        )
        selected = accepted[:limit]
        eligible_ids = {str(candidate.get("id") or "") for candidate, _result in accepted}
        selected_ids = {str(candidate.get("id") or "") for candidate, _result in selected}
        for candidate, result in evaluated:
            candidate["selection_relevance"] = {
                "accepted": result.relevant,
                "eligible_for_synthesis": (str(candidate.get("id") or "") in eligible_ids),
                "selected_for_synthesis": (str(candidate.get("id") or "") in selected_ids),
                "score": result.score,
                "match_reasons": list(result.match_reasons),
                "rejection_reasons": list(result.rejection_reasons),
                "selection_tier": (
                    _bill_relevance_tier(result, canonical_terms, criteria)
                    if result.relevant and canonical_terms
                    else None
                ),
            }
        return [candidate for candidate, _result in selected]

    def _bill_document_texts(self, bill_ids: list[str]) -> dict[str, str]:
        grouped: dict[str, list[str]] = {}
        for chunk in _chunks([bill_id for bill_id in bill_ids if bill_id]):
            placeholders = ",".join("?" for _ in chunk)
            rows = self.database.connection.execute(
                f"""SELECT bill_id, text FROM bill_documents
                    WHERE bill_id IN ({placeholders}) ORDER BY bill_id, id""",
                chunk,
            ).fetchall()
            for row in rows:
                grouped.setdefault(str(row["bill_id"]), []).append(str(row["text"]))
        return {bill_id: "\n".join(texts) for bill_id, texts in grouped.items()}

    def _with_adjacent_context(self, item: dict[str, Any]) -> dict[str, Any]:
        enriched = dict(item)
        context = self.speeches.context(str(item["speech_id"]), before=1, after=1)
        sequence = int(item["sequence"])
        before = [speech.text for speech in context if speech.sequence < sequence]
        after = [speech.text for speech in context if speech.sequence > sequence]
        enriched["context_before"] = before[-1] if before else None
        enriched["context_after"] = after[0] if after else None
        return enriched

    @staticmethod
    def _speech_inventory_item(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "speech_id": item.get("speech_id"),
            "speaker": item.get("speaker"),
            "meeting_id": item.get("meeting_id"),
            "meeting": item.get("meeting"),
            "committee": item.get("committee"),
            "date": item.get("date"),
            "source_locator": item.get("source_locator"),
            "official_url": item.get("official_source"),
            "text_length": len(str(item.get("text") or "")),
            "matched_terms": item.get("matched_terms") or [],
        }

    @staticmethod
    def _bill_inventory_item(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "bill_id": item.get("id"),
            "bill_no": item.get("bill_no"),
            "name": item.get("name"),
            "committee": item.get("committee"),
            "proposed_at": item.get("proposed_at"),
            "processed_at": item.get("processed_at"),
            "process_result": item.get("process_result"),
            "status": item.get("status"),
            **({"progress": item["progress"]} if item.get("progress") else {}),
            "official_url": item.get("official_url"),
            "document_count": item.get("document_count", 0),
            "linked_by": item.get("linked_by"),
            "link_confidence": item.get("link_confidence"),
            "link_evidence": item.get("link_evidence"),
            "selection_relevance": item.get("selection_relevance"),
        }

    @staticmethod
    def _issue_timeline(
        bills: list[dict[str, Any]], threads: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """Merge proposal, processing, and debate events into one dated evidence trail."""
        events: list[dict[str, Any]] = []
        for bill in bills:
            if bill.get("proposed_at"):
                events.append(
                    {
                        "date": bill["proposed_at"],
                        "event_type": "bill_proposed",
                        "bill_no": bill["bill_no"],
                        "title": bill["name"],
                        "detail": f"{bill.get('proposer') or '제안자 미상'} 발의",
                        "official_url": bill["official_url"],
                    }
                )
            for step, stage in (("committee", "상임위"), ("judiciary", "법사위")):
                if bill.get(f"{step}_processed_at") and bill.get(f"{step}_result"):
                    events.append(
                        {
                            "date": bill[f"{step}_processed_at"],
                            "event_type": f"bill_{step}_processed",
                            "bill_no": bill["bill_no"],
                            "title": bill["name"],
                            "detail": f"{stage} {bill[f'{step}_result']}",
                            "official_url": bill["official_url"],
                        }
                    )
            if bill.get("processed_at"):
                events.append(
                    {
                        "date": bill["processed_at"],
                        "event_type": "bill_processed",
                        "bill_no": bill["bill_no"],
                        "title": bill["name"],
                        "detail": bill.get("process_result") or "처리",
                        "official_url": bill["official_url"],
                    }
                )
        for thread in threads:
            events.append(
                {
                    "date": thread["date"],
                    "event_type": "debate",
                    "meeting_id": thread["meeting_id"],
                    "title": thread["meeting"],
                    "detail": f"{thread['committee']} · {len(thread['turns'])}개 발언",
                    "participants": thread["participants"],
                    "official_url": thread["turns"][0]["official_source"],
                }
            )
        return sorted(events, key=lambda event: (event["date"], event["event_type"]))

    def _discussion_threads(self, matches: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Expand nearby matches into ordered, source-verifiable conversational threads."""
        groups: list[list[dict[str, Any]]] = []
        for match in sorted(matches, key=lambda item: (item["meeting_id"], item["sequence"])):
            if (
                not groups
                or groups[-1][-1]["meeting_id"] != match["meeting_id"]
                or match["sequence"] - groups[-1][-1]["sequence"] > 8
            ):
                groups.append([match])
            else:
                groups[-1].append(match)
        threads: list[dict[str, Any]] = []
        for group in groups:
            first, last = group[0], group[-1]
            rows = self.database.connection.execute(
                """SELECT s.id AS speech_id, s.sequence, s.speaker_name AS speaker,
                          s.speaker_role, s.organization, s.text, s.agenda, s.source_locator,
                          m.title AS meeting, m.committee_name_ko AS committee, m.date,
                          m.meeting_type, m.source_url AS official_source
                   FROM speeches s JOIN meetings m ON m.id = s.meeting_id
                   WHERE s.meeting_id = ? AND s.sequence BETWEEN ? AND ?
                   ORDER BY s.sequence""",
                (first["meeting_id"], max(0, first["sequence"] - 2), last["sequence"] + 2),
            ).fetchall()
            turns = [dict(row) for row in rows]
            for turn in turns:
                turn["citation"] = {
                    "official_url": turn["official_source"],
                    "source_locator": turn["source_locator"],
                    "meeting": turn["meeting"],
                    "date": turn["date"],
                    "speaker": turn["speaker"],
                }
            threads.append(
                {
                    "meeting_id": first["meeting_id"],
                    "meeting": first["meeting"],
                    "committee": first["committee"],
                    "meeting_type": turns[0].get("meeting_type") if turns else None,
                    "date": first["date"],
                    "matched_speech_ids": [item["speech_id"] for item in group],
                    "participants": list(dict.fromkeys(turn["speaker"] for turn in turns)),
                    "turns": turns,
                }
            )
        return threads

    def _bill_payload(
        self,
        row: dict[str, Any],
        *,
        query: str | None = None,
        include_documents: bool = True,
    ) -> dict[str, Any]:
        row["status"] = row.get("process_result") or "계류"
        row["is_pending"] = not bool(row.get("process_result"))
        if progress := pending_bill_progress(row):
            row["progress"] = progress
        documents = self.database.connection.execute(
            """SELECT id, document_type, title, file_format, official_url, text,
                      source_hash, retrieved_at
               FROM bill_documents WHERE bill_id = ? ORDER BY title, official_url""",
            (row["id"],),
        ).fetchall()
        row["document_count"] = len(documents)
        row["documents_included"] = include_documents
        row["documents_complete"] = include_documents
        row["documents"] = (
            [
                {
                    "document_id": document["id"],
                    "document_type": document["document_type"],
                    "title": document["title"],
                    "file_format": document["file_format"],
                    "official_url": document["official_url"],
                    "text": document["text"],
                    "text_length": len(document["text"]),
                    "text_sha256": hashlib.sha256(document["text"].encode("utf-8")).hexdigest(),
                    "text_inline_complete": True,
                    "source_hash": document["source_hash"],
                    "retrieved_at": document["retrieved_at"],
                    "citation": {
                        "official_url": document["official_url"],
                        "source_locator": "전문위원 검토보고서 PDF",
                    },
                }
                for document in documents
            ]
            if include_documents
            else []
        )
        return row


def _subject_terms(query: str, exact_bills: list[dict[str, Any]]) -> list[str]:
    """Return what the question is about, without dates or request wording.

    Speeches cite a law by name, so a bill number stands for the title of its bill.
    """

    if exact_bills:
        names = [str(bill["name"]) for bill in exact_bills]
        laws = [match.group() if (match := _LAW_NAME.match(name)) else name for name in names]
        return list(dict.fromkeys((*laws, *(str(bill["bill_no"]) for bill in exact_bills))))
    subjects: list[str] = []
    for word in WORDS.findall(query):
        forms = query_terms(word)
        if (
            word[0].isdigit()
            or is_committee_name(forms[-1])
            or any(is_generic_term(form.casefold()) for form in forms)
        ):
            continue
        subjects.append(forms[-1])
    return list(dict.fromkeys(subjects))


def subject_words(query: str) -> tuple[str, ...]:
    """Return the words that a speaker would use for what *query* is about."""

    return tuple(
        word for word in _spoken_terms(_subject_terms(query, [])) if not is_policy_action(word)
    )


def reviewed_terms(query: str) -> list[str]:
    """Return the official wording of every reviewed concept named in *query*."""

    try:
        expansions = LEGAL_TERMINOLOGY.expand(query).expansions
    except ValueError:
        return []
    return [expansion.term for expansion in expansions]


def _is_answering_official(speech: dict[str, Any]) -> bool:
    """Return whether the speaker was there to answer: an official or a sworn witness."""

    speaker = f"{speech.get('speaker_role') or ''} {speech.get('speaker') or ''}"
    return _ANSWERING_SPEAKER.search(speaker) is not None


def _argues_something(speech: dict[str, Any]) -> bool:
    """Return whether a speech can support a claim; the others are listed after it."""

    text = str(speech.get("text") or "")
    return (
        len(_letters(text)) >= _MIN_ARGUMENT_CHARS
        and classify_remark(text, speech.get("speaker_role")) is RemarkKind.SUBSTANTIVE
    )


def _search_filters(options: dict[str, Any]) -> SearchFilters:
    names = (field.name for field in fields(SearchFilters))
    return SearchFilters(
        **{name: options[name] for name in names if options.get(name) is not None}
    )


def _statute_title(term: str) -> str:
    """Return the official title of a law known by an everyday name, or the term itself."""

    return LEGAL_TERMINOLOGY.canonicalize(term, category=TermCategory.STATUTE)


def _letters(text: str) -> str:
    """Drop spaces, line breaks and middle dots, which differ between titles and minutes."""

    return re.sub(r"[^0-9A-Za-z가-힣]", "", text)


def _spoken_terms(subject_terms: Iterable[str]) -> dict[str, str]:
    """Add the reviewed one-word names of a subject, because speakers rarely use its title.

    A search for "전세사기" also finds 전세사기특별법, but not the other way round. Each form
    maps to its subject, so that two names of one law never count as two subjects.
    """

    return {
        law_subject(form) or form: LEGAL_TERMINOLOGY.canonicalize(term)
        for term in subject_terms
        for form in LEGAL_TERMINOLOGY.surfaces(term)
        if form == term or " " not in form
    }


def _concepts(terms: Iterable[str], spoken: Mapping[str, str]) -> set[str]:
    """Count 의대 and 의과대학 as one subject, not as two independent matches."""

    return {spoken.get(term) or LEGAL_TERMINOLOGY.canonicalize(term) for term in terms}


def _title_matches(results: list[RelevanceResult]) -> dict[str, list[tuple[str, str]]]:
    """Return the ``(kind, term)`` pairs that each bill matched in its own title."""

    return {
        result.candidate_id: [
            (kind, term)
            for reason in result.match_reasons
            if reason.endswith(("@title", "@agenda"))
            for kind, _separator, term in (reason.rpartition("@")[0].partition(":"),)
            if kind in _TOPIC_KIND_WEIGHTS
        ]
        for result in results
    }


def _topic_specificity(
    matches: dict[str, list[tuple[str, str]]],
    frequency: dict[str, int],
    *,
    total: int,
) -> dict[str, float]:
    """Weigh each title match by how few bill titles carry the matched word.

    Counting matches alone ties "규제+기업" with "플랫폼+규제" for a platform question.
    """

    return {
        candidate_id: round(
            sum(
                _TOPIC_KIND_WEIGHTS[kind]
                * (_ACTION_WEIGHT if is_policy_action(term) else 1.0)
                * math.log(1 + total / max(1, frequency.get(term, 0)))
                for kind, term in found
            ),
            6,
        )
        for candidate_id, found in matches.items()
    }


def _bill_relevance_tier(
    result: RelevanceResult,
    canonical_terms: set[str],
    criteria: RelevanceCriteria,
) -> int:
    """Prefer explicit bill identity before supporting-body keyword spillover."""

    reasons = set(result.match_reasons)
    statute_terms = set(criteria.statute_terms)
    issue_terms = set(criteria.issue_terms)
    related_terms = {
        *criteria.related_statute_terms,
        *criteria.related_issue_terms,
    }

    def matches(terms: set[str], sources: tuple[str, ...]) -> bool:
        return any(
            reason.endswith(f"@{source}")
            and any(
                reason.startswith(f"{kind}:{term}@")
                for kind in ("statute", "issue", "related_statute", "related_issue")
            )
            for reason in reasons
            for source in sources
            for term in terms
        )

    if any(reason.startswith("bill_no_exact:") for reason in reasons):
        return 0
    if matches(statute_terms, ("title", "agenda")):
        return 1
    if matches(issue_terms, ("title", "agenda")):
        return 2
    if matches(related_terms, ("title", "agenda")):
        return 3
    if matches(statute_terms, ("body",)):
        return 4
    if matches(issue_terms, ("body",)):
        return 5
    if matches(related_terms, ("body",)):
        return 6
    if any(reason.endswith(("@title", "@agenda")) for reason in reasons):
        return 7
    if any(reason.endswith("@body") for reason in reasons):
        return 8
    return 9


def _bill_proposed_ordinal(value: Any) -> int:
    if isinstance(value, datetime):
        return value.date().toordinal()
    if isinstance(value, date):
        return value.toordinal()
    try:
        return date.fromisoformat(str(value or "")[:10]).toordinal()
    except ValueError:
        return 0


def _chunks(values: list[str], size: int = 400) -> list[list[str]]:
    return [values[start : start + size] for start in range(0, len(values), size)]


def _bounded_inventory(items: list[dict[str, Any]], *, limit: int) -> dict[str, Any]:
    total = len(items)
    returned = items[:limit]
    return {
        "complete": total <= limit,
        "total": total,
        "observed_total": total,
        "returned_count": len(returned),
        "truncated": total > limit,
        "selection": "ranked_prefix",
        "items": returned,
    }


def create_services() -> ServiceContext:
    """Create an isolated, immediately searchable sample application."""
    database = Database()
    database.initialize()
    local = LocalServices(database)
    _load_sample(local)
    return ServiceContext(search=local, repository=local, catalog=local)


def create_deployed_services(
    database_path: str | None = None, vector_path: str | None = None
) -> ServiceContext:
    """Open an explicit existing cache/index for offline or private deployments."""
    database_path = database_path or os.getenv("KASM_DATABASE")
    if not database_path:
        raise RuntimeError("KASM_DATABASE is required for deployed services")
    if not Path(database_path).is_file():
        raise RuntimeError(f"prepared database does not exist: {database_path}")
    database = Database(database_path)
    database.initialize()
    counts = {
        table: database.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        for table in ("meetings", "speeches", "bills")
    }
    empty = [table for table, count in counts.items() if count == 0]
    if empty and os.getenv("KASM_ALLOW_EMPTY_DATABASE") != "1":
        database.close()
        raise RuntimeError("prepared database is incomplete; empty tables: " + ", ".join(empty))
    local = LocalServices(database)
    vector_path = vector_path or os.getenv("KASM_VECTOR_INDEX")
    if vector_path:
        path = Path(vector_path)
        if not path.is_file():
            raise RuntimeError(f"prepared vector index does not exist: {path}")
        index = (
            FaissVectorIndex.load(path) if path.suffix == ".faiss" else ExactVectorIndex.load(path)
        )
        provider = (
            HashEmbeddingProvider(index.metadata.dimensions)
            if index.metadata.model_name == HashEmbeddingProvider.model_name
            else SentenceTransformersProvider(index.metadata.model_name)
        )

        def hydrate(speech_id: str) -> dict[str, Any] | None:
            row = database.connection.execute(
                """SELECT s.*, m.title AS meeting, m.committee_name_ko AS committee,
                          m.assembly_term, m.meeting_type, m.date,
                          m.source_url AS official_source
                   FROM speeches s JOIN meetings m ON m.id = s.meeting_id
                   WHERE s.id = ?""",
                (speech_id,),
            ).fetchone()
            return dict(row) if row is not None else None

        local.hybrid = HybridSearch(local.lexical, SemanticSearch(provider, index, hydrate))
    return ServiceContext(search=local, repository=local, catalog=local)


def create_auto_services() -> ServiceContext:
    """Use the caller's Open Assembly key and a private local cache by default."""
    database = os.getenv("KBD_DATABASE") or os.getenv("KASM_DATABASE")
    vector = os.getenv("KBD_VECTOR_INDEX") or os.getenv("KASM_VECTOR_INDEX")
    if database:
        return create_deployed_services(database, vector)
    if os.getenv("KBD_OFFLINE_DEMO") == "1":
        return create_services()
    from kasm.live import create_live_services

    return create_live_services()


def _load_sample(local: LocalServices) -> None:
    retrieved = datetime(2026, 7, 11, tzinfo=UTC)
    meeting = Meeting(
        id="kna:22:committee:2025-03-18:sample-001",
        assembly_term=22,
        committee_id="science-ict",
        committee_name_ko="과학기술정보방송통신위원회",
        committee_name_en="Science, ICT, Broadcasting and Communications Committee",
        title="KASM 합성 데모 회의록",
        meeting_type="committee",
        meeting_number="sample-001",
        date=date(2025, 3, 18),
        source_url="https://example.invalid/kasm/synthetic-sample",
        source_hash="synthetic-demo-v1",
        retrieved_at=retrieved,
    )
    local.meetings.save(meeting)
    texts = [
        (
            "김미래",
            "국회의원",
            "해외 기반 인공지능 모델에만 의존하면 국가의 AI 협상력이 약해지지 않겠습니까?",
        ),
        (
            "박정책",
            "장관",
            "국산 인공지능(AI) 모델 역량을 확보해 전략적 자율성과 선택권을 높이겠습니다.",
        ),
        (
            "김미래",
            "국회의원",
            "공공 데이터와 연산 자원을 국내 인공지능 생태계에 연결하는 방안도 필요합니다.",
        ),
    ]
    speeches = []
    for sequence, (speaker, role, text) in enumerate(texts, 1):
        speech_id = f"{meeting.id}:speech-{sequence:04d}"
        speeches.append(
            Speech(
                id=speech_id,
                meeting_id=meeting.id,
                sequence=sequence,
                speaker_id=None,
                speaker_name=speaker,
                speaker_role=role,
                organization=None,
                text=text,
                agenda="소버린 AI / sovereign AI / domestic foundation models",
                previous_speech_id=f"{meeting.id}:speech-{sequence - 1:04d}"
                if sequence > 1
                else None,
                next_speech_id=f"{meeting.id}:speech-{sequence + 1:04d}"
                if sequence < len(texts)
                else None,
                source_locator=f"synthetic:line-{sequence}",
                source_hash="synthetic-demo-v1",
                parser_version="demo-1",
            )
        )
    local.speeches.save_many(speeches)
    relation_repository = SpeechRelationRepository(local.database)
    for relation in infer_question_answer_relations(speeches):
        relation_repository.save(relation)
    local.bills.save(
        Bill(
            id="synthetic-bill-ai-001",
            bill_no="2200001",
            name="인공지능 생태계 경쟁력 강화에 관한 법률안",
            assembly_term=22,
            proposer="김미래의원 등 10인",
            committee="과학기술정보방송통신위원회",
            proposed_at=date(2025, 3, 4),
            process_result=None,
            processed_at=None,
            official_url="https://example.invalid/kasm/synthetic-bill",
            source_hash="synthetic-demo-v1",
            retrieved_at=retrieved,
        )
    )
    local.database.connection.execute(
        """INSERT INTO speech_bill_links
           (speech_id, bill_id, relation_type, confidence, evidence)
           VALUES (?, ?, 'AGENDA_MATCH', 0.95, ?)""",
        (speeches[0].id, "synthetic-bill-ai-001", "인공지능 생태계 정책 의제"),
    )
    local.database.connection.commit()
