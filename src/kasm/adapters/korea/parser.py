"""Rule-based, source-preserving parser for Korean Assembly transcripts."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from kasm.core.relations import AGENCY_ROLES

from .joint_agenda import JointAgenda
from .normalizer import normalize_name, normalize_organization, normalize_role, normalize_text

# Increment whenever attribution-affecting parsing rules change.  Cache reuse
# is keyed by this value; keeping v5 after the role-layout fixes caused hosted
# requests to reuse stale speakers and miss otherwise recoverable turns.
PARSER_VERSION = "korea-rules-v11"

# Real transcripts most commonly use ○ or ◯, with optional spaces and a colon.
_BULLET_MARKER = re.compile(
    r"(?m)^[ \t]*[○◯●]\s*(?P<label>[^\n:：]{1,60}?)(?:\s*[:：]\s*|[ \t]{2,})(?P<inline>[^\n]*)"
)
_COLON_MARKER = re.compile(
    r"(?m)^[ \t]*(?P<label>[가-힣A-Za-z][^\n:：]{1,50}?)\s*[:：]\s*(?P<inline>[^\n]*)"
)
# "40.5%로" broken over two lines is a figure, not item 40.
_AGENDA = re.compile(r"^[ \t]*(?P<number>\d+)\.(?!\d)\s*(?P<title>.+)$", re.MULTILINE)
_AGENDA_TITLE_END = re.compile(
    r"(?:안|건|청원|질문|질의|보고|선거|선서|선출|연설|청문회|공청회|간담회|감사|조사|개회식)"
    r"(?:\s*[(（·…].*)?[\s·\d]*$"
)
_MAX_AGENDA_TITLE_LINES = 3
_TRAILING_BILL_AGENDA = re.compile(
    r"(?m)^[ \t]*\d+\.\s*[^\n]{2,180}?법률안[^\n]{0,120}?"
    r"(?:의안번호\s*\d{5,})"
)
_PROCEEDING = re.compile(
    r"^[（(](?P<kind>정회|속개|산회|박수|웃음|자료 제출|서면 답변|발언 취소|발언 정정)[^)）]*[)）]$"
)

# Attendance, voting rolls and reports are printed after the closing note. They stand below
# the last remark on the page, but nobody said them.
_ATTENDANCE_LIST = re.compile(
    r"(?m)^[ \t]*[○◯●][ \t]*출[ \t]*석[ \t]*(?:감사|조사)?[위의][ \t]*원[ \t]*(?:[（(]|$)"
)
# An audit does not adjourn: "(21시02분 감사종료)".
_CLOSING_NOTE = re.compile(
    r"(?m)^[ \t]*[（(][^()（）\n]{0,40}"
    r"(?:산[ \t]*회|폐[ \t]*회|(?:감사|조사)[ \t]*종료)[ \t]*[)）][ \t]*$"
)

# "◯출석 증인" is followed by "조규홍(보건복지부장관)", and "◯정부 측 및 기타 참석자" by an
# organization line and then "장관 정은경" lines.
_ATTENDANCE_HEADING = re.compile(r"(?m)^[ \t]*[○◯●][ \t]*(?P<heading>[^\n]{2,40})$")
_INVITED = frozenset({"증인", "참고인", "진술인", "공술인"})
# An official in the attendance list can have the same name as a member.
_MEMBER_ROLES = frozenset(
    {"위원", "의원", "위원장", "소위원장", "위원장대리", "간사", "의장", "부의장"}
)
_INVITED_PERSON = re.compile(r"^(?P<name>[가-힣]{2,4})\s*[（(](?P<office>[^()（）]{2,60})[)）]$")
_OFFICIAL_PERSON = re.compile(r"^(?P<post>\S(?:.{0,30}\S)?)\s+(?P<name>[가-힣]{2,4})$")
_ORGANIZATION_LINE = re.compile(r"^[가-힣A-Za-z0-9·]{2,30}$")

_ROLE_SUFFIXES = (
    "소위원장",
    "위원장대리",
    "위원장",
    "간사",
    "위원",
    "의원",
    "장관",
    "차관",
    "처장",
    "처장권한대행",
    "청장",
    "은행장",
    "원장",
    "실장",
    "국장",
    "의사국장",
    "사무처장",
    "과장",
    "수석전문위원",
    "전문위원",
    "의장",
    "부의장",
    "국무총리",
    "진술인",
    "증인",
    "참고인",
    "사무차장",
    "입법차장",
    "차장",
    "본부장",
    "단장",
    "정책관직무대리",
    "직무대리",
    "정책관",
    "기획관",
    "심의관",
)
_ROLE_PATTERN = "|".join(sorted(_ROLE_SUFFIXES, key=len, reverse=True))
# Public agencies, nominees and acting heads, always printed as "office name". These words
# are too common to be cut out of a label that has lost its space, as the roles above are.
_ACTING = "(?:직무대행|직무대리|권한대행)"
_AGENCY_PATTERN = "|".join(sorted(AGENCY_ROLES, key=len, reverse=True))
_OFFICE_ROLE = rf"(?:(?:{_AGENCY_PATTERN}){_ACTING}?|(?:{_ROLE_PATTERN}){_ACTING})"
_OFFICE_LABEL = re.compile(
    rf"^(?P<org>\S{{0,40}}?)(?P<role>{_OFFICE_ROLE})\s+(?P<name>[가-힣]{{2,4}})$"
)
_ROLE_FIRST = re.compile(rf"^(?P<role>{_ROLE_PATTERN})\s*(?P<name>[가-힣·]{{2,12}})$")
_NAME_FIRST = re.compile(rf"^(?P<name>[가-힣·]{{2,12}})\s*(?P<role>{_ROLE_PATTERN})$")
# A few members are recorded under their Chinese-character name (柳榮夏 위원).
_HANJA_NAME = r"[\u4e00-\u9fff\uf900-\ufaff]{2,4}"
_HANJA_NAME_FIRST = re.compile(rf"^(?P<name>{_HANJA_NAME})\s*(?P<role>위원|의원)$")
# Older minutes put one space, not two, between the speaker and the speech. The label
# must then be a complete "role name" or "name 위원" to be told apart from the speech.
_SINGLE_SPACE_MARKER = re.compile(
    rf"(?m)^[ \t]*[○◯●][ \t]*(?P<label>[^\s:：]{{0,40}}?(?:{_OFFICE_ROLE}|{_ROLE_PATTERN})[ \t]+"
    rf"(?P<named>[가-힣]{{2,4}})|(?P<member>[가-힣]{{2,4}}|{_HANJA_NAME})[ \t]+(?:위원|의원))"
    r"(?:[ \t]+|$)(?P<inline>[^\n]*)"
)
_ORG_ROLE_NAME = re.compile(
    rf"^(?P<org>.+?)\s+(?P<role>{_ROLE_PATTERN})\s+(?P<name>[가-힣·]{{2,12}})$"
)
_COMPACT_ORG_ROLE_NAME = re.compile(
    rf"^(?P<org>.+?)(?P<role>{_ROLE_PATTERN})\s*(?P<name>[가-힣·]{{2,4}})$"
)
_NOISY_NAME_ROLE = re.compile(
    rf"^(?P<name>[가-힣·]{{2,4}})(?P<role>{_ROLE_PATTERN})[가-힣?!]{{1,12}}$"
)
_NOISY_ROLE_NAME = re.compile(
    rf"^(?P<role>{_ROLE_PATTERN})(?P<name>[가-힣·]{{2,4}})[가-힣?!]{{1,12}}$"
)
_INLINE_REPEATED_ROLE_SPEAKER = re.compile(
    rf"^(?P<role>{_ROLE_PATTERN})\s*(?P<name>[가-힣·]{{2,4}})"
    rf"(?P<body>.*?(?:{_ROLE_PATTERN})\s*(?P=name)(?:\s|위원|의원|입니다).*)$",
    re.DOTALL,
)
_INLINE_LEADING_NAME = re.compile(
    r"^[ \t]*(?P<name>[가-힣·]{2,4})(?=[ \t]{2,})"
)
_INLINE_LEADING_TOKEN = re.compile(r"^[ \t]*(?P<token>[가-힣·]{2,12})(?:[ \t]+|$)")
_INLINE_LEADING_ROLE = re.compile(
    r"^[ \t]*(?P<role>위원|의원)(?=[ \t]+)"
)
_ORGANIZATION_ROLE_PREFIX = re.compile(
    r"(?:부|처|청|원|실|국|위원회|복지|재정|국방|법제|행정|안전|농림|국토|산업|"
    r"문화|교육|환경|노동|여성|가족|과학|기술|정보|외교|통일)$"
)
_INLINE_NON_NAMES = frozenset(
    {
        "정부",
        "위원",
        "의사",
        "자료",
        "오늘",
        "먼저",
        "그러면",
        "수고",
        "존경",
        "우리",
        "제가",
        "저는",
        "이상",
        "다음",
        "잠깐",
        "회의를",
        "질의를",
        "답변을",
        "말씀을",
        "설명을",
        "보고를",
        "의결을",
        "이것은",
        "이게",
        "정부측",
        "선임",
    }
)
_KOREAN_SURNAME_INITIALS = frozenset(
    "김이박최정강조윤장임한오서신권황안송전홍유고문양손배백허남심노하곽성차주우구민진지엄채원천방공현함변염여추도소석선설마길연위표명기반왕금옥육인맹제모탁국어은편용예봉사부가복태목형피두감동호빈범좌견인라갈"
    "나류승온화"
)
# Words that open a heading such as "전문 위원" or "출석 위원" where a name would stand.
_HEADING_WORDS = frozenset({"전문", "출석", "참석", "소속", "해당", "선임", "위원", "의원"})
_INLINE_ROLE_ADDRESS = re.compile(r"^(?:위원|의원)(?:님|들|\s+여러분)")

# Minutes PDFs sometimes render section headings with the same bullet glyph used
# for speaker turns.  These labels are document structure, not people.  Keep the
# list deliberately exact: a role-less Korean personal name (for example 조정식)
# must continue to parse, while a role-only marker is too ambiguous to attribute
# safely and is quarantined as a parse failure below.
_STRUCTURAL_LABELS = frozenset(
    {
        "소위",
        "소위원회",
        "의안",
        "안건",
        "보고",
        "심사경과",
        "심사경과보고",
    }
)


@dataclass(frozen=True, slots=True)
class ParsedSpeech:
    sequence: int
    speaker_name: str
    text: str
    speaker_role: str | None = None
    organization: str | None = None
    agenda: str | None = None
    source_locator: str | None = None
    source_start: int | None = None
    source_end: int | None = None
    speech_type: str = "speech"
    parser_version: str = PARSER_VERSION


@dataclass(frozen=True, slots=True)
class ParseFailure:
    reason: str
    source_locator: str
    excerpt: str


@dataclass(slots=True)
class ParseResult:
    speeches: list[ParsedSpeech] = field(default_factory=list)
    failures: list[ParseFailure] = field(default_factory=list)


def split_speaker_label(label: str) -> tuple[str, str | None, str | None]:
    """Extract (name, role, organization), conservatively and deterministically."""

    label = normalize_text(label)
    office = _OFFICE_LABEL.match(label)
    if office is not None and _is_personal_name(office["name"]):
        return (
            normalize_name(office["name"]),
            normalize_role(office["role"]),
            normalize_organization(office["org"]),
        )
    label = label.strip("()（）")
    compact_label = re.sub(r"\s+", "", label)
    if compact_label in _STRUCTURAL_LABELS or compact_label in _ROLE_SUFFIXES:
        return "", None, None
    # PDF extraction sometimes appends the beginning of the spoken text to a
    # compact role-first marker (위원장김정호맙...). Preserve ordinary 2–4
    # syllable names, but trim only unmistakable residue patterns.
    if not re.search(r"\s", label):
        for role in _ROLE_SUFFIXES:
            if not label.startswith(role):
                continue
            tail = label[len(role) :]
            if len(tail) > 4 or (len(tail) == 4 and tail[-1] in "맙녕갑압후럼"):
                return normalize_name(tail[:3]), role, None
    match = _ORG_ROLE_NAME.match(label)
    if match:
        return (
            normalize_name(match["name"]),
            normalize_role(match["role"]),
            normalize_organization(match["org"]),
        )
    match = _ROLE_FIRST.match(label)
    if match:
        return normalize_name(match["name"]), normalize_role(match["role"]), None
    match = _NAME_FIRST.match(label) or _HANJA_NAME_FIRST.match(label)
    if match:
        return normalize_name(match["name"]), normalize_role(match["role"]), None
    match = _COMPACT_ORG_ROLE_NAME.match(label)
    if match:
        return (
            normalize_name(match["name"]),
            normalize_role(match["role"]),
            normalize_organization(match["org"]),
        )
    match = _NOISY_NAME_ROLE.match(label)
    if match:
        return normalize_name(match["name"]), normalize_role(match["role"]), None
    match = _NOISY_ROLE_NAME.match(label)
    if match:
        return normalize_name(match["name"]), normalize_role(match["role"]), None
    # Some sources concatenate the role and name (e.g. 위원장홍길동).
    for role in _ROLE_SUFFIXES:
        if label.startswith(role) and re.fullmatch(r"[가-힣·]{2,12}", label[len(role) :]):
            return normalize_name(label[len(role) :]), role, None
        if label.endswith(role) and re.fullmatch(r"[가-힣·]{2,12}", label[: -len(role)]):
            return normalize_name(label[: -len(role)]), role, None
    compact = normalize_name(label)
    for role in _ROLE_SUFFIXES:
        if compact.startswith(role) and len(compact) > len(role) + 3:
            return compact[len(role) : len(role) + 3], role, None
        position = compact.find(role)
        if 2 <= position <= 4 and len(compact) > position + len(role):
            return compact[:position], role, None
    return compact, None, None


class KoreaTranscriptParser:
    """Parse speaker turns without discarding unparseable source regions."""

    def parse(
        self,
        source: str,
        *,
        locator_prefix: str = "offset",
        metadata: Mapping[str, object] | None = None,
    ) -> ParseResult:
        """Parse source; metadata may supply a stable ``source_locator`` prefix."""

        if metadata and locator_prefix == "offset":
            locator_prefix = str(
                metadata.get("source_locator")
                or metadata.get("source_url")
                or metadata.get("meeting_id")
                or locator_prefix
            )
        result = ParseResult()
        end_of_debate = _end_of_debate(source)
        invited, officials = _attendance_offices(source[end_of_debate:])
        source = source[:end_of_debate]
        matches = self._markers(source)
        if not matches:
            excerpt = normalize_text(source)[:160]
            if excerpt:
                result.failures.append(
                    ParseFailure(
                        "no speaker markers found", f"{locator_prefix}:0-{len(source)}", excerpt
                    )
                )
            return result

        if source[: matches[0].start()].strip():
            prefix = normalize_text(source[: matches[0].start()])
            # Headers and agenda blocks are expected. Retain only genuinely
            # speech-like text as a warning.
            if not _AGENDA.search(prefix) and len(prefix) > 80:
                result.failures.append(
                    ParseFailure(
                        "unassigned text before first speaker",
                        f"{locator_prefix}:0-{matches[0].start()}",
                        prefix[:160],
                    )
                )

        # Agenda tables are often repeated at the start of a PDF and many bills
        # may be considered together. Treating the last heading before every
        # speaker as their agenda creates false bill links. Advance agenda state
        # only across speaker boundaries and represent multi-item blocks honestly.
        current_agenda: str | None = None
        joint: JointAgenda | None = None
        previous_boundary = 0
        for index, marker in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(source)
            inline = marker.group("inline") or ""
            body_start = marker.start("inline")
            trailing = source[marker.end() : end]
            agenda_boundary = _TRAILING_BILL_AGENDA.search(trailing)
            body_end = (
                marker.end() + agenda_boundary.start()
                if agenda_boundary is not None
                else end
            )
            body = normalize_text(inline + source[marker.end() : body_end])
            raw_label = marker.group("label")
            name, role, organization = split_speaker_label(raw_label)
            if _is_wide_gap_structural_marker(raw_label, inline, parsed_name=name):
                name, role, organization = "", None, None
            recovered_prefix: str | None = None
            wide_gap = _recover_wide_gap_speaker(
                raw_label,
                inline,
                parsed_name=name,
                parsed_role=role,
                parsed_organization=organization,
            )
            if wide_gap is not None:
                name, role, organization, recovered_prefix = wide_gap
            elif name and role is None and _INLINE_ROLE_ADDRESS.match(inline) is None:
                inline_role = _INLINE_LEADING_ROLE.match(inline)
                if inline_role is not None:
                    role = normalize_role(inline_role["role"])
                    recovered_prefix = inline_role.group()
            if not name:
                recovered = _INLINE_REPEATED_ROLE_SPEAKER.match(normalize_text(inline))
                if recovered is not None:
                    name = normalize_name(recovered["name"])
                    role = normalize_role(recovered["role"])
            if recovered_prefix:
                body = re.sub(
                    rf"^{re.escape(recovered_prefix)}\s*",
                    "",
                    body,
                    count=1,
                )
            if organization is None and role is not None and role not in _MEMBER_ROLES:
                if role in _INVITED:
                    organization = invited.get(name)
                elif (office := officials.get(name)) is not None and role in office[1]:
                    organization = office[0]
            locator = f"{locator_prefix}:{marker.start()}-{end}"
            if not name:
                result.failures.append(
                    ParseFailure(
                        "non-speaker or ambiguous marker label",
                        locator,
                        normalize_text(source[marker.start() : end])[:160],
                    )
                )
                continue
            if not body:
                result.failures.append(
                    ParseFailure(
                        "empty speaker or speech text",
                        locator,
                        normalize_text(source[marker.start() : end])[:160],
                    )
                )
                continue
            agenda_matches = [
                match
                for match in _AGENDA.finditer(source, previous_boundary, marker.start())
                # Someone who reads out "1. 특별검사 2. 특별검사보" does not change the agenda.
                if joint is None or _is_agenda_item(source[match.start() : marker.start()])
            ]
            if agenda_matches:
                joint = JointAgenda(
                    ((int(item["number"]), _agenda_title(item)) for item in agenda_matches),
                    joint.titles if joint is not None else None,
                )
            if joint is not None:
                current_agenda = joint.agenda_of(role, body)
            proceeding = _PROCEEDING.match(body)
            result.speeches.append(
                ParsedSpeech(
                    sequence=len(result.speeches) + 1,
                    speaker_name=name,
                    speaker_role=role,
                    organization=organization,
                    text=body,
                    agenda=current_agenda,
                    source_locator=locator,
                    source_start=body_start,
                    source_end=body_end,
                    speech_type="proceeding" if proceeding else "speech",
                )
            )
            previous_boundary = marker.end()
        return result

    @staticmethod
    def _markers(source: str) -> list[re.Match[str]]:
        by_start = {match.start(): match for match in _BULLET_MARKER.finditer(source)}
        for match in _SINGLE_SPACE_MARKER.finditer(source):
            if not _is_personal_name(match["named"] or match["member"]):
                continue
            known = by_start.get(match.start())
            # A wide gap further along the line makes the first pattern read the
            # beginning of the speech as part of the label, so the shorter one wins.
            if known is None or len(match["label"]) < len(known["label"].rstrip()):
                by_start[match.start()] = match
        bullet = [by_start[start] for start in sorted(by_start)]
        # Colon markers are fallback-only: mixing them tends to mistake times
        # and headings for speakers.
        return bullet or list(_COLON_MARKER.finditer(source))


def _end_of_debate(source: str) -> int:
    """Return where the spoken record ends and the printed appendix begins."""

    attendance = max((match.start() for match in _ATTENDANCE_LIST.finditer(source)), default=None)
    if attendance is None:
        return len(source)
    closing = [match.end() for match in _CLOSING_NOTE.finditer(source, 0, attendance)]
    return closing[-1] if closing else attendance


def _attendance_offices(appendix: str) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """Read who the invited people and the officials are from the printed list.

    A minister who testifies is labelled 증인 in the debate itself. Only this list says
    which office they hold. A name that stands for two offices is left out.
    """

    invited: dict[str, set[str]] = {}
    officials: dict[str, set[tuple[str, str]]] = {}
    headings = list(_ATTENDANCE_HEADING.finditer(appendix))
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(appendix)
        title = re.sub(r"\s+", "", heading["heading"])
        lines = (normalize_text(line) for line in appendix[heading.end() : end].splitlines())
        if title.removeprefix("출석") in _INVITED:
            # A long office is broken over two lines inside its parentheses.
            text = re.sub(r"[（(][^()（）]*", lambda part: part[0].replace("\n", " "),
                          appendix[heading.end() : end])
            for line in text.splitlines():
                if (person := _INVITED_PERSON.match(normalize_text(line))) is not None:
                    invited.setdefault(person["name"], set()).add(person["office"])
        elif "참석자" in title or "정부위원" in title or "국무위원" in title:
            organization: str | None = None
            for line in lines:
                if (person := _OFFICIAL_PERSON.match(line)) is not None:
                    if organization is not None:
                        entry = (organization, person["post"])
                        officials.setdefault(person["name"], set()).add(entry)
                elif _ORGANIZATION_LINE.match(line):
                    organization = line
    return (
        {name: next(iter(found)) for name, found in invited.items() if len(found) == 1},
        {name: next(iter(found)) for name, found in officials.items() if len(found) == 1},
    )


def _is_personal_name(value: str) -> bool:
    if value in _INLINE_NON_NAMES or value in _HEADING_WORDS:
        return False
    return not "가" <= value[0] <= "힣" or value[0] in _KOREAN_SURNAME_INITIALS


def _recover_wide_gap_speaker(
    label: str,
    inline: str,
    *,
    parsed_name: str,
    parsed_role: str | None,
    parsed_organization: str | None,
) -> tuple[str, str | None, str | None, str] | None:
    """Recover production pypdf markers that split ``role  name`` widely.

    Recovery is deliberately limited to labels that are exactly a known role
    or clearly look like an organization followed by a known role.  Ordinary
    ``personal-name + role`` labels therefore keep their parsed identity.
    """

    name_match = _INLINE_LEADING_NAME.match(inline)
    if name_match is None:
        return None
    inline_name = normalize_name(name_match["name"])
    if (
        inline_name in _INLINE_NON_NAMES
        or not inline_name
        or inline_name[0] not in _KOREAN_SURNAME_INITIALS
    ):
        return None

    compact_label = re.sub(r"\s+", "", normalize_text(label).strip("()（）"))
    matched_role = next(
        (
            role
            for role in sorted(_ROLE_SUFFIXES, key=len, reverse=True)
            if compact_label.endswith(role)
        ),
        None,
    )
    if matched_role is None:
        return None
    prefix = compact_label[: -len(matched_role)]
    prefix_without_ordinal = re.sub(r"제\d+$", "", prefix)
    exact_role_label = not prefix
    organization_role_label = bool(
        prefix
        and (
            len(parsed_name) > 4
            or re.search(r"제\d+$", prefix)
            or _ORGANIZATION_ROLE_PREFIX.search(prefix_without_ordinal)
        )
    )
    if not exact_role_label and not organization_role_label:
        return None

    recovered_organization = parsed_organization
    if prefix_without_ordinal:
        recovered_organization = normalize_organization(prefix_without_ordinal)
    return (
        inline_name,
        normalize_role(matched_role),
        recovered_organization,
        name_match["name"],
    )


def _is_wide_gap_structural_marker(
    label: str,
    inline: str,
    *,
    parsed_name: str,
) -> bool:
    """Reject layout headings such as ``안건조정위원장  선임``.

    The ordinary label parser can split a long compact heading at the short
    ``원장`` suffix and manufacture a person.  Limit this guard to long or
    absent parsed names so a genuine ``김윤 위원  선임...`` turn is preserved.
    """

    if parsed_name and len(parsed_name) <= 4:
        return False
    token_match = _INLINE_LEADING_TOKEN.match(inline)
    if token_match is None or normalize_name(token_match["token"]) not in _INLINE_NON_NAMES:
        return False
    compact_label = re.sub(r"\s+", "", normalize_text(label).strip("()（）"))
    return any(compact_label.endswith(role) for role in _ROLE_SUFFIXES)


def parse_transcript(
    source: str,
    *,
    locator_prefix: str = "offset",
    metadata: Mapping[str, object] | None = None,
) -> ParseResult:
    return KoreaTranscriptParser().parse(source, locator_prefix=locator_prefix, metadata=metadata)


def _is_agenda_item(text: str) -> bool:
    """Return whether *text* opens with the title of an agenda item, which may be wrapped."""

    title = ""
    for index, line in enumerate(text.splitlines()[:_MAX_AGENDA_TITLE_LINES]):
        if index and _AGENDA.match(line):
            return False
        title += line.strip()
        if _AGENDA_TITLE_END.search(title):
            return True
    return False


def _agenda_title(match: re.Match[str]) -> str:
    title = normalize_text(match.group("title"))
    title = re.sub(r"\s*·{3,}\s*\d+\s*$", "", title)
    return title
