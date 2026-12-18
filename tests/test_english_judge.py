"""English-speaking judge support.

A FinCEN-literate reviewer should get: the same grounded verdicts in English,
the Korean rule set beside the U.S. threshold they already know (CTR vs
FinCEN CTR, STR vs SAR), plain-term answers, and a line that switches language
with the caller in both directions.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from app.agent import ComplianceAgent, US_COMPARE_BRIEF, CallState
from app.config import Settings
from app.main import app
from app.session import CallSession, Stats


def _agent():
    return ComplianceAgent(Settings(llm_enabled=False, vertical_speech=False))


def _state():
    return CallState(call_sid="CAen")


@pytest.mark.asyncio
async def test_english_case_answers_in_english_with_us_ctr_comparison():
    agent = _agent()
    turn = await agent.respond(
        _state(), "A customer deposited 12 million won in cash in three deposits today. What do I need to file?")
    assert turn.intent == "case"
    assert "Cash Transaction Report (CTR)" in turn.text
    assert "Article 4-2" in turn.text
    assert "30 days" in turn.text
    # what the judge can compare with FinCEN
    assert "FinCEN" in turn.text and "10,000 dollars" in turn.text


@pytest.mark.asyncio
async def test_english_threshold_question_lists_the_us_comparison_brief():
    agent = _agent()
    turn = await agent.respond(_state(), "What is the CTR threshold in Korea?")
    assert turn.intent == "reference"
    assert US_COMPARE_BRIEF in turn.text
    assert "SAR" in turn.text and "KYC" in turn.text


@pytest.mark.asyncio
async def test_english_glossary_explains_ctr_and_sar():
    agent = _agent()
    turn = await agent.respond(_state(), "What is a CTR?")
    assert turn.intent == "glossary"
    assert "Cash Transaction Report" in turn.text
    assert "FinCEN" in turn.text

    sar = await agent.respond(_state(), "Can you tell me about SAR?")
    assert sar.intent == "glossary"
    assert "STR" in sar.text and "SAR" in sar.text


@pytest.mark.asyncio
async def test_english_follow_up_stays_in_the_case_context():
    agent = _agent()
    state = _state()
    first = await agent.respond(state, "A customer deposited 12 million won in cash today. What do I file?")
    assert first.intent == "case"
    due = await agent.respond(state, "When is it due?")
    assert due.intent == "followup"
    assert "30 days" in due.text and "Article 4-2" in due.text
    where = await agent.respond(state, "Where do I report it?")
    assert where.intent == "followup"
    assert "FIU" in where.text


@pytest.mark.asyncio
async def test_english_hold_friction_and_switching_back_to_korean():
    agent = _agent()
    state = _state()
    await agent.respond(state, "A customer deposited 12 million won in cash today.")
    hold = await agent.respond(state, "Should I just proceed?")
    assert hold.intent == "hold"
    assert "stop" in hold.text.lower()

    # Korean back in switches the line back.
    back = await agent.respond(state, "현금 천만 원 넣었어요")
    assert back.language == "ko-KR"
    assert state.language == "ko-KR"
    assert "고액현금거래" in back.text


@pytest.mark.asyncio
async def test_statement_in_english_sets_turn_language_for_the_phone():
    agent = _agent()
    state = _state()
    turn = await agent.respond(state, "Can you tell me the CTR reporting deadline?")
    assert turn.language == "en-US"
    assert "Article 4-2" in turn.text


def _run_session(agent, prompt):
    sent = []

    async def send(msg):
        sent.append(msg)

    session = CallSession("SIMen", send, agent, Settings(
        llm_enabled=False, vertical_speech=False, tts_provider="Google"), Stats())

    async def run():
        await session.on_setup({"sessionId": "SIMen", "customParameters": {}})
        await session.handle({"type": "prompt", "voicePrompt": prompt, "last": True})

    asyncio.run(run())
    return sent


def test_language_switch_is_sent_to_conversation_relay_before_the_answer():
    agent = _agent()
    sent = _run_session(agent, "A customer deposited 12 million won in cash today. What do I file?")
    lang = [m for m in sent if m.get("type") == "language"]
    assert lang and lang[0]["ttsLanguage"] == "en-US"
    first_text_index = next(i for i, m in enumerate(sent) if m.get("type") == "text")
    assert sent.index(lang[0]) < first_text_index
    spoken = "".join(m.get("token", "") for m in sent if m.get("type") == "text")
    assert "Cash Transaction Report" in spoken


def test_simulator_english_scenario_flows_end_to_end():
    with TestClient(app) as client:
        with client.websocket_connect("/simulator/ws") as ws:
            assert ws.receive_json()["kind"] == "greeting"
            ws.send_json({"type": "user",
                          "text": "A customer deposited 12 million won in cash in three deposits today. What do I need to file?"})
            echo = ws.receive_json()
            assert echo["kind"] == "user"
            assert echo["text"].startswith("A customer deposited") or "A customer" in echo["text"]
            turn = ws.receive_json()
            assert turn["kind"] == "turn" and turn["intent"] == "case"
            seen_language = False
            tokens = []
            while True:
                msg = ws.receive_json()
                if msg["kind"] == "language":
                    seen_language = msg["tts"] == "en-US"
                    continue
                assert msg["kind"] == "token", msg
                tokens.append(msg["token"])
                if msg["last"]:
                    break
            spoken = "".join(tokens)
            assert "Cash Transaction Report" in spoken
            assert "FinCEN" in spoken
            assert seen_language
            # The per-turn delivery panel message arrives after the last token.
            delivery = ws.receive_json()
            assert delivery["kind"] == "delivery"
