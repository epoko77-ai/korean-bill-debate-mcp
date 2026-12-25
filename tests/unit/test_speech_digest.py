"""The default speech search is short, and off-subject remarks do not lead an answer."""

from __future__ import annotations

import json
from typing import Any

import pytest

from kasm.core.issue_digest import build_issue_digest, build_speech_digest
from kasm.core.remarks import RemarkKind, classify_remark

LONG = "교통 예산을 먼저 말씀드리겠습니다. " * 60
ROW: dict[str, Any] = {
    "speech_id": "s1",
    "speaker": "이주호",
    "speaker_role": "증인",
    "organization": "교육부장관",
    "date": "2024-08-16",
    "meeting": "교육위원회 제1차 (2024년 08월 16일)",
    "agenda": "3. 고등교육법 일부개정법률안(김윤 의원 대표발의)(의안번호 2205513)",
    "text": LONG + "의대 정원은 배정위원회의 자문을 거쳐 결정했습니다. " + LONG,
    "context_before": LONG,
    "context_after": LONG,
    "matched_terms": ["의대", "정원"],
    "official_source": "https://example.test/minutes.pdf",
    "lexical_score": -3.2,
}


def test_a_speech_search_quotes_the_part_on_the_subject() -> None:
    payload = {
        "query": "의대 정원",
        "results": [ROW],
        "live_refresh": {"minutes_failures": 1, "unselected_candidate_count": 7},
        "research_pagination": {"next_minutes_offset": 2},
    }

    digest = build_speech_digest(payload, terms=("의대", "정원"))

    (result,) = digest["results"]
    assert result["speaker"] == "이주호(증인·교육부장관)"
    assert result["agenda"] == "고등교육법 일부개정법률안(김윤 의원 대표발의)"
    assert "배정위원회의 자문" in result["said"] and len(result["said"]) <= 450
    assert result["official_source"] and result["speech_id"] == "s1"
    assert digest["more"]["unread_meetings"] == 7
    assert any("전체 목록이 아닙니다" in line for line in digest["limits"])
    assert any("1건은 내려받지 못했습니다" in line for line in digest["limits"])
    assert len(json.dumps(digest, ensure_ascii=False)) < 1_800


def _evidence(speech_id: str, speaker: str, text: str, agenda: str) -> dict[str, Any]:
    return {
        "speech_id": speech_id,
        "speaker": speaker,
        "role": "위원",
        "agenda": agenda,
        "date": "2025-11-20",
        "meeting_id": "m1",
        "evidence_use": "direct_claim_evidence",
        "excerpt_verbatim": text,
    }


def test_a_remark_on_another_bill_of_the_block_is_listed_but_not_quoted() -> None:
    joint = "복수 의사일정 제14항~제18항 일괄 심사"
    payload = {
        "query": "닥터나우 방지법",
        "target_resolution": {"bill_numbers": ["2205513"]},
        "answer_brief": {
            "stages": {
                "standing_committee": {
                    "evidence": [
                        _evidence("on", "박희승", "플랫폼의 도매상 운영을 막아야 합니다.", joint),
                        _evidence(
                            "off",
                            "한지아",
                            "소아 응급의료 체계의 문제를 해결하기 위해 조직 개편이 필요합니다.",
                            joint,
                        ),
                        # Alone on the table, the bill needs no mention of its name.
                        _evidence(
                            "alone",
                            "백혜련",
                            "산업협의회는 이 법안에 찬성할 리가 없다고 보입니다.",
                            "10. 약사법 일부개정법률안(김윤 의원 대표발의)",
                        ),
                    ]
                }
            }
        },
    }

    digest = build_issue_digest(payload, detail="standard", terms=("도매상", "약사법"))

    quoted = [row["speech_id"] for row in digest["discussions"][0]["remarks"]]
    assert sorted(quoted) == ["alone", "on"]
    assert [row["speech_id"] for row in digest["more"]["remarks"]] == ["off"]
    assert any("발언 1건은 여러 안건을 함께" in line for line in digest["limits"])


@pytest.mark.parametrize(
    ("text", "kind"),
    (
        (
            "위원님들 다 확인하셨습니까? 의사일정 제10항은 약사법 일부개정법률안을 모두 심사한 후 "
            "의결하도록 하겠습니다. 수석전문위원 보고해 주시기 바랍니다.",
            RemarkKind.PROCEDURAL,
        ),
        ("4번에서 6번까지 해 주세요. 넘어가도 되겠습니까?", RemarkKind.PROCEDURAL),
        # A decision and a question of fact are not housekeeping.
        ("그러면 시행일은 1년으로 정리하도록 하겠습니다.", RemarkKind.SUBSTANTIVE),
        ("차관님, 지금 속기록을 확인하셨습니까?", RemarkKind.SUBSTANTIVE),
    ),
)
def test_a_chair_who_runs_the_meeting(text: str, kind: RemarkKind) -> None:
    assert classify_remark(text, "소위원장") is kind
