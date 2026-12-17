"""의도적 마찰 (intentional friction) and spoken digit masking.

Two additions asked for after the fifth call:

* the agent stops a transaction the caller is unsure about and hands the final
  judgement to a person — the KakaoBank AI-Safety call-bot finding that an AI
  should be the first line (stop), not the last (persuade);
* a phone or account number read aloud arrives from the recognizer in Hangul
  syllables, and the masker now recognises it (the fifth call heard exactly
  that and masked nothing).
"""

from __future__ import annotations

import asyncio

import pytest

from app import privacy
from app.agent import CallState, ComplianceAgent
from app.config import Settings


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture()
def agent():
    return ComplianceAgent(Settings(llm_enabled=False))


def _case(agent):
    state = CallState(call_sid="CA-hold")
    _run(agent.respond(state, "어제 고객이 거래소에서 천이백만 원어치 코인을 현금화해서 해외 계좌로 보냈는데 보고 대상인가요?"))
    return state


def test_hesitation_after_a_reportable_case_declares_a_hold(agent):
    state = _case(agent)
    turn = _run(agent.respond(state, "잘 모르겠어요. 그냥 진행해도 되나요?"))
    assert turn.intent == "hold"
    text = " ".join(turn.segments)
    assert "진행하지 마세요" in text
    assert "보류" in text
    assert "준법감시" in text          # the human owns the final judgement
    assert turn.close is False          # the line stays open for the handoff


def test_the_hold_also_fires_when_the_case_and_the_doubt_arrive_together(agent):
    state = CallState(call_sid="CA-hold0")
    turn = _run(agent.respond(
        state, "어제 고객이 코인 천이백만 원을 현금화해서 해외 계좌로 보냈는데, 잘 모르겠어요. 그냥 진행해도 되나요?"))
    assert turn.intent == "hold"
    assert "진행하지 마세요" in " ".join(turn.segments)
    # the case is still on the table for the officer
    assert any(v.code == "STR" for v in state.verdicts)


def test_the_hold_leads_into_the_supervisor_handoff(agent):
    state = _case(agent)
    _run(agent.respond(state, "확신이 안 서네요."))
    turn = _run(agent.respond(state, "네, 담당자 연결해 주세요."))
    assert turn.intent == "handoff"
    assert turn.handoff


def test_no_hold_without_a_reportable_verdict(agent):
    state = CallState(call_sid="CA-hold2")
    turn = _run(agent.respond(state, "그냥 진행해도 되나요?"))
    assert turn.intent != "hold"


@pytest.mark.parametrize("spoken", [
    "공일공일이삼사오육칠팔",
    "공일공 일이삼사 오육칠팔",
    "0 1 0 1 2 3 4 5 6 7 8",
])
def test_spoken_digits_are_masked_as_a_phone_number(spoken):
    masked = privacy.mask(f"제 연락처는 {spoken}인데요")
    assert any(f.kind == "phone" for f in masked.findings), masked.findings
    assert "01012345678" not in masked.text


def test_spoken_account_number_is_masked():
    masked = privacy.mask("확인한 계좌는 일일공 일이삼 사오육칠팔구 입니다")
    assert any(f.kind == "account" for f in masked.findings)
    assert "110123456789" not in masked.text


@pytest.mark.parametrize("text", [
    "금액은 이천칠백만 원이고 제4조의2입니다",
    "현금으로 구백만 원씩 세 번 나눠 넣었어요",
    "1,200만 원을 해외 계좌로 보냈습니다",
    "내일 오전 열 시에 다시 전화드릴게요",
])
def test_ordinary_korean_is_not_turned_into_digits(text):
    masked = privacy.mask(text)
    assert masked.findings == [], masked.findings
    assert masked.text == text


def test_the_fifth_calls_number_is_now_masked_and_counted():
    utterance = ("제 연락처는 공일공일이삼사오육칠팔이고 확인한 계좌는 1 1 0 1 2 3 4 5 6 7 8 9 인데요. "
                 "이런 정보가 통화 기록에 남나요?")
    masked = privacy.mask(utterance)
    kinds = {f.kind for f in masked.findings}
    assert kinds == {"phone", "account"}
    assert "01012345678" not in masked.text
    assert "110123456789" not in masked.text
