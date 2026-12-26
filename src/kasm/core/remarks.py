"""Tell remarks that say something about the subject from remarks that run the meeting.

Length cannot decide this. "정부 측 의견 말씀해 주십시오." only gives the floor, while the
shorter "검토의견에 동의합니다." is the position of the government. A remark is therefore
split into sentences, and it is procedural only when every sentence is.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from enum import StrEnum
from typing import Final


class RemarkKind(StrEnum):
    """What a speech turn contributes on its own."""

    SUBSTANTIVE = "substantive"
    # A decision of the meeting: it records an outcome but argues nothing.
    VOTE = "vote"
    # "예, 그렇습니다." means something only next to the question that it answers.
    REPLY = "reply"
    # Interrupted before anything was said: "의대 증원을 하고……"
    FRAGMENT = "fragment"
    PROCEDURAL = "procedural"


_MAX_PROCEDURAL_CHARS: Final = 600
_MAX_FRAGMENT_CHARS: Final = 16
_MIN_STATEMENT_CHARS: Final = 6

# "20 제429회-보건복지소위제2차(2025년11월18일)" or "6 2025년도국감-보건복지(2025년10월14일)",
# printed into the speech at a page break.
PAGE_HEADER: Final = re.compile(
    r"(?:\d{1,3}\s*)?(?:제\d+회|\d{4}년도국[감조])-\S{2,40}?\(\d{4}년\d{1,2}월\d{1,2}일\)(?:\s*\d{1,3}(?=\s|$))?"
)
_NOISE: Final = re.compile(
    PAGE_HEADER.pattern +
    # The dotted line that ends an insertion.
    r"|…{4,}"
    r"|\([^()]*(?:있음|없음|들음|듦|보이며|전자투표|회의중지|계속개의|실음)[^()]*\)"
    # "20. 산업 디지털 전환 촉진법 전부개정법률안(장철민 의원 대표발의)(의안번호 2220176)"
    r"|\d{1,3}\.\s*[^.?!]{2,120}?(?:법률안|법안|결의안|동의안|의\s*건)"
    r"(?:\s*\([^()]*\))*"
)
# Line breaks come from the page layout and fall inside words: "상정합\n니다."
_SENTENCE_END: Final = re.compile(r"(?<=[.?!…])\s+")
_OATH: Final = re.compile(r"선서,?본인은")
_VOTE: Final = re.compile(
    r"[가부]결되었음을선포|이의(?:가)?없으[시십]|의결하고자|대안으로(?:채택|제안)하|투표를마치겠습니다"
)
_REPLY: Final = re.compile(
    r"(?:(?:예|네|아니요?|아,?예|아닙니다|맞습니다|그렇습니다|그렇지요|그렇지않습니다|물론입니다"
    r"|당연합니다|잘?알겠습니다|알고있습니다|있습니다|없습니다|그럼요|옳습니다)[,.]?)+"
)
_OFFICE: Final = (
    r"(?:위원|의원|위원장|장관|차관|처장|실장|국장|총장|단장|원장|전문위원)님?(?:들)?"
)
_REQUEST: Final = r"(?:십시오|세요|시지요|(?:시기)?바랍니다|(?:시기)?바라겠습니다|시면됩니다)"
_WITNESS: Final = r"(?:참고인|증인|진술인)(?:님|분|분들|들)?"

# Anyone may say these.
_COURTESIES: Final = (
    # Calling a person: "다음은 이종욱 위원님", "위원장님".
    rf"(?:예,?|그러면|그럼|다음은?|이어서|먼저|또|자,?){{0,3}}[가-힣]{{0,12}}{_OFFICE}",
    r"(?:예,?|네,?)?.{0,22}(?:수고|고생)(?:많이|많으)?(?:하)?셨습니다",
    r"(?:예,?|네,?)?.{0,20}(?:대단히|정말|진심으로)?감사(?:합니다|드립니다)",
    r"이상입니다|이상으로보고를마치겠습니다|잠깐만요?|잠시만요?|끝났어요",
    # "같은 말씀을 드려서 송구한데요."
    r".{0,10}(?:죄송|송구)(?:합니다|한데요|스럽습니다)",
    # "저도 첨언하겠습니다." announces a remark and is not one.
    r".{0,12}(?:첨언|(?:한|추가)말씀|한마디|(?:추가)?질의|(?:추가)?질문)(?:만|을|를|도)?(?:좀)?(?:더)?(?:드리|하)겠습니다",
    r"그러면|그리고|그러니까|그런데|다음|자|저|제가좀|저잠깐|뭐라고요",
    # A member who called a witness runs that part of the audit: "시간 멈춰 주시고요. 다음
    # 참고인, 앞으로 나와 주시기 바랍니다. 간단한 자기소개와 함께 말씀 부탁드립니다."
    r"(?:예,?|네,?)?.{0,10}(?:말씀|답변|의견)(?:을)?잘들었습니다",
    rf"(?:.{{0,6}}시간(?:을|은|좀)?)?(?:잠시|잠깐|좀)?멈춰주(?:시고요?|{_REQUEST})",
    # Not "증인이 나와서 사과해 주시기 바랍니다", which demands something.
    rf".{{0,30}}{_WITNESS}.{{0,8}}(?:(?:나와|들어가|앉아)주(?:시고요?|{_REQUEST})"
    rf"|(?:나오|들어가|앉으)(?:셨으면좋겠습니다|{_REQUEST})|모시(?:도록하)?겠습니다)",
    rf"{_WITNESS}.{{0,8}}자기소개.{{0,60}}(?:부탁드립니다|{_REQUEST})",
    # Speaking time, but not a fraction such as "3분의 2".
    r"(?:위원장님,?)?.{0,8}\d{1,2}분(?:만|씩|간)?(?:더|추가)?(?:주|드리|쓰|하|할)?.{0,8}",
)
# Only the person in the chair runs the meeting with these. From a member,
# "대책을 마련해서 보고해 주시기 바랍니다" is a demand on the government.
_CHAIRING: Final = (
    rf".{{0,60}}(?:말씀|보고|토론|발언|질의|질문|설명|의견|입장|답변)(?:을|를|도)?"
    rf"(?:짧게|간단히|간략히|먼저)?(?:해|하여|하|들|부탁)?(?:주)?{_REQUEST}",
    r".{0,30}(?:의견|보고|말씀|토론|설명|답변|입장)(?:을|를)?(?:듣(?:도록하)?겠습니다|부탁드립니다)",
    r".{0,24}(?:질의|토론|의견|발언|말씀|이의|내용)(?:이|을|를|하실|있으신|주실)?.{0,10}"
    r"(?:계십니까|계신가요|계시지요|계시면.{0,14}|있습니까|없습니까|있으십니까|없으십니까|있으신가요"
    r"|없으신가요|없으시지요|있으세요|없으세요|있으신분|없으시면.{0,14}|있으시면.{0,14})",
    r".{0,30}(?:의석을정돈|좌석을정돈|자리에앉|발언대로|마이크|이석하|조용히|일어서|착석).{0,30}",
    r".{0,200}(?:상정|개회|개의|정회|산회|속개|심사|선포)(?:를|을)?(?:하|하도록하|계속하|선포)?"
    r"(?:합니다|겠습니다)",
    r".{0,16}(?:다음|계속).{0,14}(?:가겠습니다|가시지요|하시지요|하겠습니다)",
    # "2차관님, 4번에서 6번까지 해 주세요."
    rf".{{0,40}}(?:다음|번|항|까지|부분)(?:을|를|도)?(?:마저|먼저)?해?주?{_REQUEST}",
    r".{0,50}위원님(?:들)?.{0,6}확인(?:다)?하셨(?:습니까|지요|나요)",
    # When a decision is taken, not which: "모두 심사한 후 의결하도록 하겠습니다."
    r".{0,120}(?:심사|심의|논의|토론|질의|검토)(?:한|를마친|을마친|마친|가끝난)(?:후|뒤|다음)에?.{0,16}"
    r"(?:의결|결정|처리|정리)(?:를|을)?(?:하|하도록하|하기로하)겠습니다",
    r".{0,24}넘어가(?:도록하)?(?:겠습니다|시지요|십시오)|.{0,30}넘어가도(?:되|될|괜찮).{0,12}|.{0,12}동의하(?:시나요|십니까|시지요|시는거지요)",
    r"(?:법률안|안건)?(?:심사|토론|질의|답변)(?:를|을)위해.{0,80}(?:출석|참석|나오|오)(?:하)?셨습니다"
    r"|.{0,60}(?:나오|오|출석하|참석하)셨습니다|어서오십시오",
    r"(?:위원님들,?|이건|이것은|그러면)?.{0,8}괜찮(?:겠지요|겠습니까|으십니까|으시지요|으신가요)|좋습니다",
    r"양해해주(?:셔서감사합니다|시기바랍니다|십시오)|성원이되었으므로.{0,80}|.{0,40}참고해주시기바랍니다",
)
_ANYONE: Final = re.compile("|".join(f"(?:{pattern})" for pattern in _COURTESIES))
_CHAIR: Final = re.compile("|".join(f"(?:{pattern})" for pattern in (*_COURTESIES, *_CHAIRING)))
_FRACTION: Final = re.compile(r"\d분의\d")
# Even a two-word remark can state a position or a fact.
_POSITION: Final = re.compile(
    r"동의(?!안|하시|하십)|반대|찬성|수용|이견|이의있|곤란|가능|불가|신중|철회|보류|합의|통과|폐기|삭제"
)
# Words that give a reason or take a side.
REASONING: Final = re.compile(
    r"때문|필요|우려|반대|찬성|동의|문제|위해|따라서|의견|입장|부담|침해|개선|대안|검토"
)


def classify_remark(text: str, role: str | None = None) -> RemarkKind:
    """Classify one speech turn by what remains after its procedural sentences."""

    compact = re.sub(r"\s+", "", text)
    if len(compact) > _MAX_PROCEDURAL_CHARS:
        return RemarkKind.SUBSTANTIVE
    if _OATH.search(compact):
        return RemarkKind.PROCEDURAL
    if _VOTE.search(compact):
        return RemarkKind.VOTE
    procedural = _CHAIR if re.search(r"위원장|의장", role or "") else _ANYONE
    body = _NOISE.sub(" ", text).strip()
    replied = run_meeting = False
    said = ""
    for raw in _SENTENCE_END.split(body):
        sentence = re.sub(r"\s+", "", raw).strip(".?!…·,“”\"'")
        if not sentence:
            continue
        if _REPLY.fullmatch(sentence):
            replied = True
        elif (
            procedural.fullmatch(sentence)
            and not _POSITION.search(sentence)
            and not _FRACTION.search(sentence)
        ):
            run_meeting = True
        else:
            said += sentence
    if _POSITION.search(said):
        return RemarkKind.SUBSTANTIVE
    if said and body.endswith(("…", "―", "—")) and len(said) <= _MAX_FRAGMENT_CHARS:
        return RemarkKind.FRAGMENT
    if len(said) >= _MIN_STATEMENT_CHARS:
        return RemarkKind.SUBSTANTIVE
    if replied or (said and not run_meeting):
        return RemarkKind.REPLY
    return RemarkKind.PROCEDURAL


def remark_weight(text: str, role: str | None, terms: Iterable[str]) -> float:
    """Estimate how much a remark says about the subject that *terms* name."""

    substantive = classify_remark(text, role) is RemarkKind.SUBSTANTIVE
    letters = re.sub(r"\s+", "", text)
    return (
        4 * substantive
        + min(3, len(set(REASONING.findall(text))))
        + min(5, sum(re.sub(r"\s+", "", term) in letters for term in terms))
        + min(len(text), 600) / 200
    )


__all__ = ["PAGE_HEADER", "REASONING", "RemarkKind", "classify_remark", "remark_weight"]
