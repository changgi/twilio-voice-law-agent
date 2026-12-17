"""The four defects the fourth live call exposed.

`CAc9edd2…` (2026-12-18 01:00 KST) is the evidence; the desk's event log kept
every turn.  Each test here is one of them, written so it cannot come back.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app import recording
from app.agent import CallState, ComplianceAgent
from app.config import Settings
from app.session import CallSession, Stats


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture()
def settings():
    return Settings(llm_enabled=False, language="ko-KR")


@pytest.fixture()
def agent(settings):
    return ComplianceAgent(settings)


# --- 1. "그럼 1000만 원 기" must not double the case amount -----------------
def test_cut_off_threshold_fragment_is_a_question_not_a_second_payment(agent):
    state = CallState(call_sid="CA4")
    _run(agent.respond(state, "어제 한 고객이 거래소에서 천이백만 원어치 코인을 현금화해서 계좌로 보냈는데 보고 대상인가요?"))
    assert state.facts.effective_total == 12_000_000

    turn = _run(agent.respond(state, "그럼 1000만 원 기"))
    assert turn.intent == "reference"
    assert state.facts.effective_total == 12_000_000
    text = " ".join(turn.segments)
    assert "이천이백" not in text
    assert "제4조의2" in text


def test_a_real_cash_deposit_of_exactly_the_threshold_is_still_a_case(agent):
    state = CallState(call_sid="CA4b")
    turn = _run(agent.respond(state, "현금 1,000만 원 들어왔는데 보고해야 하나요?"))
    assert turn.intent == "case"
    assert state.facts.cash is True
    assert any(v.code == "CTR" for v in state.verdicts)


def test_a_longer_sentence_that_mentions_a_threshold_keeps_its_transaction(agent):
    state = CallState(call_sid="CA4c")
    turn = _run(agent.respond(state, "어제 고객이 현금 천만 원을 넣었는데 기준은 어떻게 되나요?"))
    assert turn.intent == "case"
    assert state.facts.effective_total == 10_000_000


# --- 2. the privacy answer must agree with the greeting --------------------
def test_privacy_answer_follows_the_recording_window(settings, agent):
    recording.open_window(5)
    try:
        state = CallState(call_sid="CA4d", recording=recording.active(False))
        assert state.recording is True
        turn = _run(agent.respond(state, "제 연락처는 010-1234-5678인데요, 이런 정보가 통화 기록에 남나요?"))
        assert turn.intent == "privacy"
        assert "녹음되고 있습니다" in turn.text
        assert "녹음하지 않습니다" not in turn.text
    finally:
        recording.close_window()


def test_session_takes_the_recording_state_from_the_same_switch(settings, agent):
    async def send(_msg):
        return None

    recording.open_window(5)
    try:
        session = CallSession("CA4e", send, agent, settings, Stats())
        _run(session.on_setup({"sessionId": "CA4e", "customParameters": {}}))
        assert session.state.recording is True
    finally:
        recording.close_window()
    session = CallSession("CA4f", send, agent, settings, Stats())
    _run(session.on_setup({"sessionId": "CA4f", "customParameters": {}}))
    assert session.state.recording is False


# --- 3. the call ends when the caller says goodbye -------------------------
@pytest.mark.parametrize("goodbye", [
    "이제 끊겠습니다. 안녕히 계세요.",
    "그럼 끊을게요, 수고하셨어요.",
    "이만 종료하겠습니다.",
])
def test_goodbye_closes_the_call(agent, goodbye):
    state = CallState(call_sid="CA4g")
    turn = _run(agent.respond(state, goodbye))
    assert turn.intent == "end"
    assert turn.close is True


# --- 4. silence stops nagging ---------------------------------------------
def test_silence_prompts_twice_then_ends_the_call(settings, agent):
    sent = []

    async def send(msg):
        sent.append(msg)

    session = CallSession("CA4h", send, agent, settings, Stats())
    session.settings = settings.__class__(**{**settings.__dict__, "silence_timeout_s": 0.01})
    _run(session.on_setup({"sessionId": "CA4h", "customParameters": {}}))

    async def run_silences():
        for _ in range(3):
            await session._silence_watch()

    _run(run_silences())
    prompts = [m for m in sent if m.get("type") == "text"]
    assert len(prompts) >= 3
    assert session.closed is True
    assert sent[-1]["type"] == "end"
    # two "계속 계시나요?" then a goodbye, not a third prompt
    spoken = "".join(m.get("token", "") for m in prompts)
    assert spoken.count("계속 계시나요") == 2


def test_the_desk_sees_the_recording_flag(settings, agent):
    from app.live import LiveBus

    bus = LiveBus()
    sent = []

    async def send(msg):
        sent.append(msg)

    session = CallSession("CA4i", send, agent, settings, Stats())
    session.on_event = bus.publish
    recording.open_window(5)
    try:
        _run(session.on_setup({"sessionId": "CA4i", "customParameters": {}}))
    finally:
        recording.close_window()
    started = bus.snapshot()["events"][0]
    assert started["kind"] == "call_started"
    assert started["recording"] is True
    assert "CA4i" in json.dumps(bus.snapshot(), ensure_ascii=False)
