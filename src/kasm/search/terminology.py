"""Versioned legal terminology used by query expansion and relevance scoring.

The registry distinguishes two relationships that must not be conflated:

``equivalent``
    A spelling, abbreviation, or translation that denotes the same concept.
``related``
    A concept worth checking alongside the requested one, but not evidence that
    the requested concept itself matched.

The data is intentionally small and reviewed.  Unknown expressions are never
guessed, every expansion explains why it was produced, and all output ordering
is derived from the immutable registry order.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

TERMINOLOGY_VERSION: Final = "2026.12.4"
MAX_TERMINOLOGY_INPUT_CHARS: Final = 1_000
MAX_TERMINOLOGY_EXPANSIONS: Final = 64


class TermCategory(StrEnum):
    """Kinds of concepts that downstream scoring treats differently."""

    ISSUE = "issue"
    STATUTE = "statute"
    COMMITTEE = "committee"


class TermRelation(StrEnum):
    """Strength of the relationship between input and expanded term."""

    EQUIVALENT = "equivalent"
    RELATED = "related"


@dataclass(frozen=True, slots=True)
class TerminologyConcept:
    """One canonical concept and its reviewed surface forms."""

    concept_id: str
    canonical: str
    category: TermCategory
    equivalents: tuple[str, ...] = ()
    related: tuple[str, ...] = ()
    # Words of this concept that mean something else on their own: 정원 is a quota in
    # "의대 정원" but a garden in "수목원·정원의 조성 및 진흥에 관한 법률".
    bound_words: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class TermExpansion:
    """An auditable term emitted from one detected source concept."""

    source_text: str
    source_concept_id: str
    target_concept_id: str
    term: str
    category: TermCategory
    relation: TermRelation
    reason: str


@dataclass(frozen=True, slots=True)
class TerminologyExpansion:
    """Deterministic registry output for one input string."""

    registry_version: str
    expansions: tuple[TermExpansion, ...]

    @property
    def equivalent_terms(self) -> tuple[str, ...]:
        return _distinct(
            expansion.term
            for expansion in self.expansions
            if expansion.relation is TermRelation.EQUIVALENT
        )

    @property
    def related_terms(self) -> tuple[str, ...]:
        return _distinct(
            expansion.term
            for expansion in self.expansions
            if expansion.relation is TermRelation.RELATED
        )

    @property
    def reasons(self) -> tuple[str, ...]:
        return tuple(expansion.reason for expansion in self.expansions)


@dataclass(frozen=True, slots=True)
class _DetectedConcept:
    concept: TerminologyConcept
    source_text: str
    start: int
    end: int


class TerminologyRegistry:
    """Validated immutable concept registry."""

    def __init__(self, version: str, concepts: Sequence[TerminologyConcept]) -> None:
        if not version.strip():
            raise ValueError("terminology version must not be empty")
        if not concepts:
            raise ValueError("terminology registry must contain concepts")
        ids = tuple(concept.concept_id for concept in concepts)
        if len(ids) != len(set(ids)) or any(not value.strip() for value in ids):
            raise ValueError("terminology concept ids must be non-empty and unique")
        known_ids = set(ids)
        surfaces: dict[str, str] = {}
        for concept in concepts:
            if not concept.canonical.strip():
                raise ValueError("terminology canonical terms must not be empty")
            if concept.concept_id in concept.related:
                raise ValueError("a terminology concept cannot relate to itself")
            if unknown := set(concept.related) - known_ids:
                raise ValueError(f"unknown related terminology concepts: {sorted(unknown)}")
            for surface in (concept.canonical, *concept.equivalents):
                key = _surface_key(surface)
                if not key:
                    raise ValueError("terminology surfaces must not be empty")
                owner = surfaces.setdefault(key, concept.concept_id)
                if owner != concept.concept_id:
                    raise ValueError(f"ambiguous terminology surface: {surface}")
        self.version = version
        self.concepts = tuple(concepts)
        self._by_id = {concept.concept_id: concept for concept in self.concepts}
        self._surface_owner = surfaces
        self._order = {concept.concept_id: at for at, concept in enumerate(self.concepts)}
        # Exhaustive research runs every official title through the registry, so a
        # surface is only searched for when its longest word is in the text at all.
        self._matchers = tuple(
            (concept, max(words, key=len).casefold(), _surface_pattern(surface))
            for concept in self.concepts
            for surface in (concept.canonical, *concept.equivalents)
            if (words := _SURFACE_WORD.findall(surface))
        )

    def expand(
        self,
        text: str,
        *,
        include_related: bool = True,
        max_input_chars: int = MAX_TERMINOLOGY_INPUT_CHARS,
        max_expansions: int = MAX_TERMINOLOGY_EXPANSIONS,
    ) -> TerminologyExpansion:
        """Resolve reviewed concepts in ``text`` without guessing unknown terms."""

        if max_input_chars < 1 or max_expansions < 1:
            raise ValueError("terminology limits must be positive")
        if len(text) > max_input_chars:
            raise ValueError(
                f"terminology input must not exceed {max_input_chars} characters"
            )
        detected = self._detect(text)
        expansions: list[TermExpansion] = []
        emitted: set[tuple[str, TermRelation]] = set()
        for match in detected:
            concept = match.concept
            equivalent = TermExpansion(
                source_text=match.source_text,
                source_concept_id=concept.concept_id,
                target_concept_id=concept.concept_id,
                term=concept.canonical,
                category=concept.category,
                relation=TermRelation.EQUIVALENT,
                reason=(
                    f"canonical_match:{concept.concept_id}"
                    if _surface_key(match.source_text) == _surface_key(concept.canonical)
                    else f"equivalent_alias:{match.source_text}→{concept.canonical}"
                ),
            )
            key = (equivalent.target_concept_id, equivalent.relation)
            if key not in emitted:
                emitted.add(key)
                expansions.append(equivalent)
            if not include_related:
                continue
            for target_id in concept.related:
                target = self._by_id[target_id]
                related = TermExpansion(
                    source_text=match.source_text,
                    source_concept_id=concept.concept_id,
                    target_concept_id=target.concept_id,
                    term=target.canonical,
                    category=target.category,
                    relation=TermRelation.RELATED,
                    reason=f"related_concept:{concept.canonical}→{target.canonical}",
                )
                key = (related.target_concept_id, related.relation)
                if key not in emitted:
                    emitted.add(key)
                    expansions.append(related)
        # If a concept occurred directly, its equivalent relationship is
        # stronger than a related edge emitted by another matched concept.
        exact_ids = {
            expansion.target_concept_id
            for expansion in expansions
            if expansion.relation is TermRelation.EQUIVALENT
        }
        expansions = [
            expansion
            for expansion in expansions
            if not (
                expansion.relation is TermRelation.RELATED
                and expansion.target_concept_id in exact_ids
            )
        ]
        if len(expansions) > max_expansions:
            raise ValueError(
                f"terminology expansion exceeds {max_expansions} reviewed terms"
            )
        return TerminologyExpansion(self.version, tuple(expansions))

    def canonicalize(self, value: str, *, category: TermCategory | None = None) -> str:
        """Canonicalize a complete equivalent surface; leave unknown text unchanged."""

        concept_id = self._surface_owner.get(_surface_key(value))
        if concept_id is None:
            return value
        concept = self._by_id[concept_id]
        if category is not None and concept.category is not category:
            return value
        return concept.canonical

    def surfaces(self, term: str) -> tuple[str, ...]:
        """Return *term* and the reviewed Korean surfaces of the same concept."""

        concept = self._by_id.get(self._surface_owner.get(_surface_key(term), ""))
        if concept is None:
            return (term,)
        korean = (
            surface
            for surface in (concept.canonical, *concept.equivalents)
            if re.search(r"[가-힣]", surface)
        )
        return _distinct((term, *korean))

    def bound_words(self, text: str) -> frozenset[str]:
        """Return words of *text* that must not be searched apart from their concept."""

        return frozenset(
            word for match in self._detect(text) for word in match.concept.bound_words
        )

    def canonicalize_committee(self, value: str | None) -> str | None:
        """Return a full committee name only for a reviewed equivalent alias."""

        if value is None:
            return None
        return self.canonicalize(value, category=TermCategory.COMMITTEE)

    def normalize_equivalents(
        self, text: str, *, max_input_chars: int = 100_000
    ) -> str:
        """Replace equivalent surfaces while preserving all related distinctions."""

        if len(text) > max_input_chars:
            raise ValueError(
                f"terminology normalization input must not exceed {max_input_chars} characters"
            )
        detected = sorted(self._detect(text), key=lambda item: item.start)
        if not detected:
            return " ".join(text.casefold().split())
        parts: list[str] = []
        cursor = 0
        for match in detected:
            parts.append(text[cursor : match.start].casefold())
            parts.append(match.concept.canonical)
            cursor = match.end
        parts.append(text[cursor:].casefold())
        return " ".join("".join(parts).split())

    def _detect(self, text: str) -> tuple[_DetectedConcept, ...]:
        possible: list[_DetectedConcept] = []
        folded = text.casefold()
        for concept, word, pattern in self._matchers:
            if word not in folded:
                continue
            for match in pattern.finditer(text):
                possible.append(
                    _DetectedConcept(
                        concept=concept,
                        source_text=match.group(),
                        start=match.start(),
                        end=match.end(),
                    )
                )
        if not possible:
            return ()
        possible.sort(
            key=lambda item: (
                -(item.end - item.start),
                item.start,
                self._concept_index(item.concept),
            )
        )
        selected: list[_DetectedConcept] = []
        occupied: list[tuple[int, int]] = []
        for item in possible:
            if any(item.start < end and item.end > start for start, end in occupied):
                continue
            selected.append(item)
            occupied.append((item.start, item.end))
        selected.sort(key=lambda item: (self._concept_index(item.concept), item.start))
        return tuple(selected)

    def _concept_index(self, concept: TerminologyConcept) -> int:
        return self._order[concept.concept_id]


_SURFACE_WORD: Final = re.compile(r"[0-9A-Za-z가-힣]+")


def _surface_pattern(surface: str) -> re.Pattern[str]:
    parts = _SURFACE_WORD.findall(surface)
    body = r"[\s._·()/\-]*".join(re.escape(part) for part in parts)
    if parts[0][0].isascii():
        prefix = r"(?<![a-z0-9])"
    elif len(parts) == 1 and len(parts[0]) <= 3:
        # A short alias also occurs inside longer words: 의대 in 협의대상, and
        # 노조법 in 교원노조법, which is a different statute.
        prefix = r"(?<![가-힣])"
    else:
        prefix = ""
    suffix = r"(?![a-z0-9])" if parts[-1][-1].isascii() else ""
    return re.compile(prefix + body + suffix, re.IGNORECASE)


def _surface_key(value: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]", "", value.casefold())


def _distinct(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(value for value in values if value))


_CONCEPTS: Final = (
    TerminologyConcept(
        "committee_legislation_judiciary",
        "법제사법위원회",
        TermCategory.COMMITTEE,
        ("법사위", "Legislation and Judiciary Committee"),
    ),
    TerminologyConcept(
        "committee_science_ict",
        "과학기술정보방송통신위원회",
        TermCategory.COMMITTEE,
        (
            "과방위",
            "Science ICT Broadcasting and Communications Committee",
            "Science, ICT, Broadcasting and Communications Committee",
        ),
    ),
    TerminologyConcept(
        "committee_culture",
        "문화체육관광위원회",
        TermCategory.COMMITTEE,
        ("문체위", "Culture Sports and Tourism Committee"),
    ),
    TerminologyConcept(
        "committee_national_policy",
        "정무위원회",
        TermCategory.COMMITTEE,
        ("정무위", "National Policy Committee"),
    ),
    TerminologyConcept(
        "committee_environment_labor",
        "기후에너지환경노동위원회",
        TermCategory.COMMITTEE,
        (
            "환노위",
            "Climate Energy Environment and Labor Committee",
            "Climate Energy Environment and Labour Committee",
        ),
    ),
    TerminologyConcept(
        "committee_agriculture_oceans",
        "농림축산식품해양수산위원회",
        TermCategory.COMMITTEE,
        (
            "농해수위",
            "Agriculture Food Rural Affairs Oceans and Fisheries Committee",
        ),
    ),
    TerminologyConcept(
        "committee_finance_planning",
        "재정경제기획위원회",
        TermCategory.COMMITTEE,
        ("재경위", "Finance and Economy Planning Committee"),
    ),
    TerminologyConcept(
        "committee_public_administration",
        "행정안전위원회",
        TermCategory.COMMITTEE,
        ("행안위",),
    ),
    TerminologyConcept(
        "committee_health_welfare",
        "보건복지위원회",
        TermCategory.COMMITTEE,
        ("복지위",),
    ),
    TerminologyConcept(
        "committee_industry_smes",
        "산업통상자원중소벤처기업위원회",
        TermCategory.COMMITTEE,
        ("산자위",),
    ),
    TerminologyConcept(
        "committee_land_transport",
        "국토교통위원회",
        TermCategory.COMMITTEE,
        ("국토위",),
    ),
    TerminologyConcept(
        "criminal_procedure_act",
        "형사소송법",
        TermCategory.STATUTE,
        ("Criminal Procedure Act",),
    ),
    TerminologyConcept(
        "housing_lease_protection_act",
        "주택임대차보호법",
        TermCategory.STATUTE,
        ("Housing Lease Protection Act",),
    ),
    TerminologyConcept(
        "ai_basic_act",
        "인공지능 기본법",
        TermCategory.STATUTE,
        (
            "AI기본법",
            "AI 기본법",
            "AI Basic Act",
            "Artificial Intelligence Basic Act",
        ),
        ("artificial_intelligence",),
    ),
    TerminologyConcept(
        "ai_data_center",
        "인공지능 데이터센터",
        TermCategory.ISSUE,
        (
            "AI 데이터센터",
            "AI data center",
            "AI data centre",
            "artificial intelligence data center",
        ),
        ("artificial_intelligence",),
    ),
    TerminologyConcept(
        "sovereign_ai",
        "소버린 AI",
        TermCategory.ISSUE,
        ("sovereign AI", "domestic foundation model", "domestic foundation models"),
        ("artificial_intelligence",),
    ),
    TerminologyConcept(
        "artificial_intelligence",
        "인공지능",
        TermCategory.ISSUE,
        ("AI", "artificial intelligence"),
        ("ai_basic_act",),
    ),
    TerminologyConcept(
        "supplementary_investigation_authority",
        "보완수사권",
        TermCategory.ISSUE,
        (
            "supplementary investigation authority",
            "supplementary investigation power",
            "supplementary investigation right",
            "supplementary investigation rights",
        ),
        (
            "supplementary_investigation_request_authority",
            "criminal_procedure_act",
        ),
    ),
    TerminologyConcept(
        "supplementary_investigation_request_authority",
        "보완수사요구권",
        TermCategory.ISSUE,
        (
            "supplementary investigation request authority",
            "supplementary investigation request power",
        ),
        (
            "supplementary_investigation_authority",
            "criminal_procedure_act",
        ),
    ),
    TerminologyConcept(
        "supplementary_investigation",
        "보완수사",
        TermCategory.ISSUE,
        ("supplementary investigation",),
        (
            "supplementary_investigation_authority",
            "supplementary_investigation_request_authority",
            "criminal_procedure_act",
        ),
    ),
    TerminologyConcept(
        "prosecution_investigation_separation",
        "검수완박",
        TermCategory.ISSUE,
        ("검찰 수사권 완전 박탈",),
        ("prosecution_investigation_adjustment",),
    ),
    TerminologyConcept(
        "prosecution_investigation_adjustment",
        "검찰 수사권 조정",
        TermCategory.ISSUE,
        ("검경 수사권 조정", "prosecutorial investigation reform"),
        ("prosecution_investigation_separation",),
    ),
    TerminologyConcept(
        "serious_crimes_investigation_agency",
        "중대범죄수사청",
        TermCategory.ISSUE,
        ("중수청", "Serious Crimes Investigation Agency"),
    ),
    TerminologyConcept(
        "platform_labor",
        "플랫폼 노동",
        TermCategory.ISSUE,
        ("platform labor", "platform labour"),
        ("platform_worker",),
    ),
    TerminologyConcept(
        "platform_worker",
        "플랫폼 종사자",
        TermCategory.ISSUE,
        ("플랫폼 노동자", "platform worker", "platform workers"),
        ("platform_labor",),
    ),
    # Everyday abbreviations. Official bill titles use only the canonical form, so
    # searching the abbreviation alone finds no bill at all.
    TerminologyConcept(
        "medical_school",
        "의과대학",
        TermCategory.ISSUE,
        ("의대",),
    ),
    TerminologyConcept(
        "medical_school_quota",
        "의대 정원",
        TermCategory.ISSUE,
        ("의과대학 정원", "의대 입학정원", "의대 증원"),
        ("medical_school",),
        ("정원", "입학정원"),
    ),
    TerminologyConcept(
        "comprehensive_real_estate_tax",
        "종합부동산세",
        TermCategory.ISSUE,
        ("종부세",),
    ),
    TerminologyConcept(
        "corruption_investigation_office",
        "고위공직자범죄수사처",
        TermCategory.ISSUE,
        ("공수처",),
    ),
    TerminologyConcept(
        "corruption_investigation_office_act",
        "고위공직자범죄수사처 설치 및 운영에 관한 법률",
        TermCategory.STATUTE,
        ("공수처법",),
        ("corruption_investigation_office",),
    ),
    TerminologyConcept(
        "communications_commission",
        "방송통신위원회",
        TermCategory.ISSUE,
        ("방통위",),
    ),
    TerminologyConcept(
        "communications_commission_act",
        "방송통신위원회의 설치 및 운영에 관한 법률",
        TermCategory.STATUTE,
        ("방통위법", "방통위 설치법", "방송통신위원회법"),
        ("communications_commission",),
    ),
    TerminologyConcept(
        "national_intelligence_service",
        "국가정보원",
        TermCategory.ISSUE,
        ("국정원",),
    ),
    TerminologyConcept(
        "improper_solicitation_act",
        "부정청탁 및 금품등 수수의 금지에 관한 법률",
        TermCategory.STATUTE,
        ("김영란법", "청탁금지법", "부정청탁금지법"),
    ),
    TerminologyConcept(
        "serious_accidents_act",
        "중대재해 처벌 등에 관한 법률",
        TermCategory.STATUTE,
        ("중대재해처벌법", "중대재해법"),
    ),
    TerminologyConcept(
        "trade_union_act",
        "노동조합 및 노동관계조정법",
        TermCategory.STATUTE,
        ("노란봉투법", "노조법", "노동조합법"),
    ),
    TerminologyConcept(
        "handset_distribution_act",
        "이동통신단말장치 유통구조 개선에 관한 법률",
        TermCategory.STATUTE,
        ("단통법", "단말기유통법"),
    ),
    # Everyday names of statutes. Each canonical title was checked against the official
    # bill list of the 22nd Assembly, where none of the short names finds a bill.
    TerminologyConcept(
        "stalking_prevention_act",
        "스토킹방지 및 피해자보호 등에 관한 법률",
        TermCategory.STATUTE,
        ("스토킹방지법",),
    ),
    TerminologyConcept(
        "stalking_punishment_act",
        "스토킹범죄의 처벌 등에 관한 법률",
        TermCategory.STATUTE,
        ("스토킹처벌법",),
    ),
    TerminologyConcept(
        "domestic_violence_prevention_act",
        "가정폭력방지 및 피해자보호 등에 관한 법률",
        TermCategory.STATUTE,
        ("가정폭력방지법",),
    ),
    TerminologyConcept(
        "domestic_violence_punishment_act",
        "가정폭력범죄의 처벌 등에 관한 특례법",
        TermCategory.STATUTE,
        ("가정폭력처벌법",),
    ),
    TerminologyConcept(
        "sexual_violence_prevention_act",
        "성폭력방지 및 피해자보호 등에 관한 법률",
        TermCategory.STATUTE,
        ("성폭력방지법",),
    ),
    TerminologyConcept(
        "sexual_violence_punishment_act",
        "성폭력범죄의 처벌 등에 관한 특례법",
        TermCategory.STATUTE,
        ("성폭력처벌법", "성폭력특례법"),
    ),
    TerminologyConcept(
        "child_abuse_punishment_act",
        "아동학대범죄의 처벌 등에 관한 특례법",
        TermCategory.STATUTE,
        ("아동학대처벌법",),
    ),
    TerminologyConcept(
        "youth_sex_protection_act",
        "아동·청소년의 성보호에 관한 법률",
        TermCategory.STATUTE,
        ("아청법", "청소년성보호법"),
    ),
    TerminologyConcept(
        "school_violence_act",
        "학교폭력예방 및 대책에 관한 법률",
        TermCategory.STATUTE,
        ("학교폭력예방법", "학폭예방법", "학폭법"),
    ),
    TerminologyConcept(
        "jeonse_fraud_act",
        "전세사기피해자 지원 및 주거안정에 관한 특별법",
        TermCategory.STATUTE,
        ("전세사기특별법", "전세사기피해자법"),
    ),
    TerminologyConcept(
        "urban_renewal_act",
        "도시 및 주거환경정비법",
        TermCategory.STATUTE,
        ("도시정비법", "도정법"),
    ),
    TerminologyConcept(
        "fair_trade_act",
        "독점규제 및 공정거래에 관한 법률",
        TermCategory.STATUTE,
        ("공정거래법",),
    ),
    TerminologyConcept(
        "fair_labeling_act",
        "표시·광고의 공정화에 관한 법률",
        TermCategory.STATUTE,
        ("표시광고법",),
    ),
    TerminologyConcept(
        "win_win_cooperation_act",
        "대·중소기업 상생협력 촉진에 관한 법률",
        TermCategory.STATUTE,
        ("상생협력법",),
    ),
    TerminologyConcept(
        "small_merchant_support_act",
        "소상공인 보호 및 지원에 관한 법률",
        TermCategory.STATUTE,
        ("소상공인지원법", "소상공인보호법"),
    ),
    TerminologyConcept(
        "capital_markets_act",
        "자본시장과 금융투자업에 관한 법률",
        TermCategory.STATUTE,
        ("자본시장법",),
    ),
    TerminologyConcept(
        "credit_information_act",
        "신용정보의 이용 및 보호에 관한 법률",
        TermCategory.STATUTE,
        ("신용정보법",),
    ),
    TerminologyConcept(
        "financial_consumer_act",
        "금융소비자 보호에 관한 법률",
        TermCategory.STATUTE,
        ("금융소비자보호법", "금소법"),
    ),
    TerminologyConcept(
        "credit_finance_business_act",
        "여신전문금융업법",
        TermCategory.STATUTE,
        ("여전법",),
    ),
    TerminologyConcept(
        "electronic_finance_act",
        "전자금융거래법",
        TermCategory.STATUTE,
        ("전금법",),
    ),
    TerminologyConcept(
        "personal_information_act",
        "개인정보 보호법",
        TermCategory.STATUTE,
        ("개인정보법",),
    ),
    TerminologyConcept(
        "information_network_act",
        "정보통신망 이용촉진 및 정보보호 등에 관한 법률",
        TermCategory.STATUTE,
        ("정보통신망법", "정통망법"),
    ),
    TerminologyConcept(
        "semiconductor_act",
        "반도체산업 경쟁력 강화 및 지원에 관한 특별법",
        TermCategory.STATUTE,
        ("반도체특별법", "반도체지원법"),
    ),
    TerminologyConcept(
        "high_level_waste_act",
        "고준위 방사성폐기물 관리에 관한 특별법",
        TermCategory.STATUTE,
        ("고준위방폐물법", "고준위방폐장법", "고준위특별법", "고준위법"),
    ),
    TerminologyConcept(
        "carbon_neutrality_act",
        "기후위기 대응을 위한 탄소중립ㆍ녹색성장 기본법",
        TermCategory.STATUTE,
        ("탄소중립기본법", "탄소중립법"),
    ),
    TerminologyConcept(
        "labor_standards_act",
        "근로기준법",
        TermCategory.STATUTE,
        ("근기법",),
    ),
    TerminologyConcept(
        "occupational_safety_act",
        "산업안전보건법",
        TermCategory.STATUTE,
        ("산업안전법", "산안법"),
    ),
    TerminologyConcept(
        "temporary_agency_act",
        "파견근로자 보호 등에 관한 법률",
        TermCategory.STATUTE,
        ("근로자파견법", "파견법"),
    ),
    TerminologyConcept(
        "fixed_term_act",
        "기간제 및 단시간근로자 보호 등에 관한 법률",
        TermCategory.STATUTE,
        ("기간제법",),
    ),
    TerminologyConcept(
        "specific_crimes_act",
        "특정범죄 가중처벌 등에 관한 법률",
        TermCategory.STATUTE,
        ("특정범죄가중처벌법", "특가법"),
    ),
    TerminologyConcept(
        "specific_economic_crimes_act",
        "특정경제범죄 가중처벌 등에 관한 법률",
        TermCategory.STATUTE,
        ("특정경제범죄가중처벌법", "특경가법", "특경법"),
    ),
    TerminologyConcept(
        "assembly_demonstration_act",
        "집회 및 시위에 관한 법률",
        TermCategory.STATUTE,
        ("집회시위법", "집시법"),
    ),
    TerminologyConcept(
        "state_contract_act",
        "국가를 당사자로 하는 계약에 관한 법률",
        TermCategory.STATUTE,
        ("국가계약법",),
    ),
    TerminologyConcept(
        "local_contract_act",
        "지방자치단체를 당사자로 하는 계약에 관한 법률",
        TermCategory.STATUTE,
        ("지방계약법",),
    ),
    TerminologyConcept(
        "health_insurance_act",
        "국민건강보험법",
        TermCategory.STATUTE,
        ("건보법",),
    ),
    TerminologyConcept(
        "medical_dispute_act",
        "의료사고 피해구제 및 의료분쟁 조정 등에 관한 법률",
        TermCategory.STATUTE,
        ("의료분쟁조정법", "의료사고피해구제법"),
    ),
    TerminologyConcept(
        "narcotics_control_act",
        "마약류 관리에 관한 법률",
        TermCategory.STATUTE,
        ("마약류관리법", "마약관리법"),
    ),
    TerminologyConcept(
        "farm_products_market_act",
        "농수산물 유통 및 가격안정에 관한 법률",
        TermCategory.STATUTE,
        ("농안법",),
    ),
    TerminologyConcept(
        "grain_management_act",
        "양곡관리법",
        TermCategory.STATUTE,
        ("양곡법",),
    ),
    TerminologyConcept(
        "telecom_financial_fraud",
        "전기통신금융사기",
        TermCategory.ISSUE,
        ("보이스피싱",),
    ),
    TerminologyConcept(
        "self_service_kiosk",
        "무인정보단말기",
        TermCategory.ISSUE,
        ("키오스크",),
    ),
    TerminologyConcept(
        "personal_mobility_device",
        "개인형 이동장치",
        TermCategory.ISSUE,
        ("전동킥보드",),
    ),
    # Members debate how to regulate what the liquid is made of, and rarely name the device.
    TerminologyConcept(
        "electronic_cigarette",
        "전자담배",
        TermCategory.ISSUE,
        ("합성니코틴",),
    ),
)

LEGAL_TERMINOLOGY: Final = TerminologyRegistry(TERMINOLOGY_VERSION, _CONCEPTS)

__all__ = [
    "LEGAL_TERMINOLOGY",
    "MAX_TERMINOLOGY_EXPANSIONS",
    "MAX_TERMINOLOGY_INPUT_CHARS",
    "TERMINOLOGY_VERSION",
    "TermCategory",
    "TermExpansion",
    "TermRelation",
    "TerminologyConcept",
    "TerminologyExpansion",
    "TerminologyRegistry",
]

# Committees renamed during the 22nd Assembly. The official minutes keep the name a
# committee had on the day it met, so either name alone finds half of the meetings.
_RENAMED_COMMITTEES: Final = (
    ("환경노동위원회", "기후에너지환경노동위원회"),
    ("기획재정위원회", "재정경제기획위원회"),
    ("여성가족위원회", "성평등가족위원회"),
)


def committee_names(name: str) -> tuple[str, ...]:
    """Return every official name of the committee called *name*, starting with *name*."""

    for names in _RENAMED_COMMITTEES:
        if name in names:
            return (name, *(other for other in names if other != name))
    return (name,)
