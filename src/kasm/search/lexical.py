"""SQLite FTS5 lexical candidate retrieval with shared structured filters."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from typing import Any

from .filters import SearchFilters
from .terminology import committee_names

WORDS = re.compile(r"[\w가-힣]+", re.UNICODE)
_HANGUL_WORD = re.compile(r"[가-힣]{2,}")
_PARTICLES = (
    "으로",
    "에서",
    "에게",
    "까지",
    "부터",
    "처럼",
    "은",
    "는",
    "이",
    "가",
    "을",
    "를",
    "에",
    "의",
    "와",
    "과",
    "로",
)


def query_terms(query: str) -> list[str]:
    """Tokenize a Korean query and add conservative particle-stripped forms."""
    terms: list[str] = []
    for raw in WORDS.findall(query):
        terms.append(raw)
        for particle in _PARTICLES:
            if len(raw) >= len(particle) + 2 and raw.endswith(particle):
                stripped = raw[: -len(particle)]
                if stripped not in terms:
                    terms.append(stripped)
                break
    return terms


def fts_match_expression(terms: Iterable[str]) -> str:
    """Build an FTS5 expression that also finds a Korean word with its endings attached.

    FTS5 splits Korean on spaces only, so "노동" alone misses "노동을" and "노동자".
    Hangul terms of two or more syllables therefore match as token prefixes.
    """

    return " OR ".join(
        f'"{term}"*' if _HANGUL_WORD.fullmatch(term) else f'"{term}"' for term in terms
    )


class LexicalSearch:
    def __init__(self, connection: sqlite3.Connection | Any) -> None:
        self.connection = getattr(connection, "connection", connection)

    def search(
        self,
        query: str,
        filters: SearchFilters | None = None,
        *,
        candidate_limit: int = 50,
    ) -> list[dict[str, Any]]:
        terms = query_terms(query)
        if not terms:
            return []
        if candidate_limit < 1:
            raise ValueError("candidate_limit must be positive")
        filter_clauses, filter_parameters = _filter_clauses(filters or SearchFilters())
        rows = self.connection.execute(
            f"""SELECT s.*, m.title AS meeting, m.committee_name_ko AS committee,
                       m.meeting_type, m.date, m.source_url AS official_source,
                       -bm25(speeches_fts) AS lexical_score
                FROM speeches_fts
                JOIN speeches s ON s.rowid = speeches_fts.rowid
                JOIN meetings m ON m.id = s.meeting_id
                WHERE {" AND ".join(("speeches_fts MATCH ?", *filter_clauses))}
                ORDER BY bm25(speeches_fts), s.id LIMIT ?""",
            [fts_match_expression(terms), *filter_parameters, candidate_limit],
        ).fetchall()
        return [dict(row) for row in rows]

    def single_bill_agendas(self, filters: SearchFilters | None = None) -> list[tuple[str, str]]:
        """Return each ``(meeting_id, agenda)`` that covers one bill, or bills on one law.

        "복수 의사일정" labels a block of different laws, which cannot be told apart.
        """

        clauses, parameters = _filter_clauses(filters or SearchFilters())
        rows = self.connection.execute(
            f"""SELECT DISTINCT s.meeting_id, s.agenda
                FROM speeches s JOIN meetings m ON m.id = s.meeting_id
                WHERE {" AND ".join((
                    "(s.agenda GLOB '[0-9]*' OR s.agenda LIKE '의사일정 제%')",
                    "(s.agenda LIKE '%법률안%' OR s.agenda LIKE '%법안%')",
                    *clauses,
                ))}
                ORDER BY m.date DESC, s.meeting_id, s.agenda""",
            parameters,
        ).fetchall()
        return [(str(row[0]), str(row[1])) for row in rows]

    def under_agenda(self, meeting_id: str, agenda: str, *, limit: int) -> list[dict[str, Any]]:
        """Return the first *limit* speeches made under one agenda item, in order."""

        rows = self.connection.execute(
            """SELECT s.*, m.title AS meeting, m.committee_name_ko AS committee,
                      m.meeting_type, m.date, m.source_url AS official_source,
                      0.0 AS lexical_score
               FROM speeches s JOIN meetings m ON m.id = s.meeting_id
               WHERE s.meeting_id = ? AND s.agenda = ? ORDER BY s.sequence LIMIT ?""",
            (meeting_id, agenda, limit),
        ).fetchall()
        return [dict(row) for row in rows]


def _filter_clauses(filters: SearchFilters) -> tuple[list[str], list[Any]]:
    clauses: list[str] = []
    parameters: list[Any] = []
    mapping = {
        "assembly_term": "m.assembly_term = ?",
        "speaker_role": "s.speaker_role = ?",
        "organization": "s.organization = ?",
        "meeting_type": "m.meeting_type = ?",
        "date_from": "m.date >= ?",
        "date_to": "m.date <= ?",
    }
    values = filters.as_dict()
    for key, clause in mapping.items():
        if key in values:
            clauses.append(clause)
            parameters.append(values[key])
    if filters.committee is not None:
        names = committee_names(filters.committee)
        clauses.append(f"(m.committee_id = ?{' OR m.committee_name_ko LIKE ?' * len(names)})")
        parameters.extend([filters.committee, *(f"%{name}%" for name in names)])
    if filters.speaker is not None:
        clauses.append("s.speaker_name LIKE ?")
        parameters.append(f"%{filters.speaker}%")
    return clauses, parameters
