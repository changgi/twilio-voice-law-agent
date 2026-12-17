"""The live judgement desk: event flow, masking, and the HTTP surface.

The desk is what a reviewer looks at while the phone answers, so two things are
tested here: the events carry exactly the same judgement the caller hears, and
nothing that reaches the desk is un-masked text.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app import speech as speech_module
from app.agent import ComplianceAgent
from app.config import Settings
from app.live import MAX_EVENTS, LiveBus
from app.main import app
from app.session import CallSession, Stats


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


@pytest.fixture()
def settings():
    return Settings(llm_enabled=False, language="ko-KR")


@pytest.fixture()
def bus():
    return LiveBus()


def _session(settings, bus, sid="CAdesk"):
    sent = []

    async def send(msg):
        sent.append(msg)

    session = CallSession(sid, send, ComplianceAgent(settings), settings, Stats())
    session.on_event = bus.publish
    return session, sent


def test_call_started_replaces_the_previous_transcript(bus):
    _run(bus.publish({"kind": "call_started", "call_sid": "CA1", "channel": "pstn"}))
    _run(bus.publish({"kind": "caller", "text": "첫 통화"}))
    _run(bus.publish({"kind": "call_started", "call_sid": "CA2", "channel": "pstn"}))
    snap = bus.snapshot()
    assert snap["call"]["call_sid"] == "CA2"
    assert [e["kind"] for e in snap["events"]] == ["call_started"]


def test_events_are_bounded(bus):
    for i in range(MAX_EVENTS + 60):
        _run(bus.publish({"kind": "caller", "text": f"줄 {i}"}))
    assert len(bus.snapshot()["events"]) == MAX_EVENTS
    assert bus.snapshot()["events"][-1]["text"] == f"줄 {MAX_EVENTS + 59}"


def test_a_slow_dashboard_does_not_break_publishing(bus):
    queue = bus.subscribe()
    for i in range(300):          # far past the queue's capacity
        _run(bus.publish({"kind": "speech", "segments": [f"문장 {i}"]}))
    assert queue.full()
    assert bus.snapshot()["events"][-1]["segments"] == ["문장 299"]
    bus.unsubscribe(queue)
    assert bus.snapshot()["subscribers"] == 0


def test_session_emits_the_turn_the_caller_hears(settings, bus):
    session, _ = _session(settings, bus)

    async def scenario():
        await session.on_setup({"sessionId": "CAdesk", "customParameters": {"tenant": "fiudemo"}})
        await session.handle({"type": "prompt", "voicePrompt": "현금으로 구백만 원씩 세 번 나눠서 넣었는데 어떻게 해야 하나요?",
                              "last": True})

    _run(scenario())
    kinds = [e["kind"] for e in bus.snapshot()["events"]]
    assert kinds[0] == "call_started"
    assert "caller" in kinds and "verdict" in kinds and "speech" in kinds

    caller = next(e for e in bus.snapshot()["events"] if e["kind"] == "caller")
    assert caller["text"].startswith("현금으로 구백만 원씩")

    verdict = next(e for e in bus.snapshot()["events"] if e["kind"] == "verdict")
    assert verdict["intent"]
    assert verdict["verdicts"], "the desk must show the same verdicts the caller is read"
    assert any("제4조의2" in c for c in verdict["citations"])
    assert verdict["facts"]["count"] == 3

    speech = next(e for e in bus.snapshot()["events"] if e["kind"] == "speech")
    # The desk shows the sentence, not the pause tags the phone line gets.
    assert speech["segments"] == [speech_module.strip_breaks(s) for s in session._last_spoken]
    assert speech["segments"][-1].endswith(".")


def test_desk_events_never_carry_unmasked_personal_data(settings, bus):
    session, _ = _session(settings, bus)

    async def scenario():
        await session.on_setup({"sessionId": "CAdesk", "customParameters": {}})
        await session.handle({"type": "prompt", "voicePrompt": "계좌번호 110-123-456789, 연락처 010-1234-5678인데 이거 남나요?",
                              "last": True})

    _run(scenario())
    dumped = json.dumps(bus.snapshot(), ensure_ascii=False)
    assert "110-123-456789" not in dumped
    assert "010-1234-5678" not in dumped
    caller = next(e for e in bus.snapshot()["events"] if e["kind"] == "caller")
    assert set(caller["masked"]) >= {"account", "phone"}


def test_dtmf_and_end_are_shown(settings, bus):
    session, sent = _session(settings, bus)

    async def scenario():
        await session.on_setup({"sessionId": "CAdesk", "customParameters": {}})
        await session.handle({"type": "dtmf", "digit": "3"})

    _run(scenario())
    kinds = [e["kind"] for e in bus.snapshot()["events"]]
    assert "dtmf" in kinds
    assert kinds[-1] == "ended"


def test_desk_page_and_state_endpoint():
    with TestClient(app) as client:
        page = client.get("/desk")
        assert page.status_code == 200
        assert "실시간 판정 데스크" in page.text
        assert "/api/live" in page.text

        state = client.get("/api/live/state").json()
        assert "events" in state and "call" in state


def test_live_stream_starts_with_a_snapshot():
    with TestClient(app) as client:
        with client.stream("GET", "/api/live") as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            for line in response.iter_lines():
                if line.startswith("data: "):
                    event = json.loads(line[6:])
                    assert event["kind"] == "snapshot"
                    break
                raise AssertionError("stream must open with a snapshot frame")
