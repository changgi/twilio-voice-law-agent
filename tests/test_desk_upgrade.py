"""The live judgement desk and the simulator panel: what a reviewer sees.

Pinned here:
* the masking before/after rows carry only the safe pattern, never raw digits;
* each verdict carries its article title, basis and action;
* the turn exposes first_token_ms and the hybrid/rule mode;
* /stats publishes the LLM layer (model, provider, streaming) without secrets.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agent import ComplianceAgent
from app.config import Settings
from app.live import LiveBus
from app.main import app
from app.session import CallSession, Stats


STATIC = Path(__file__).resolve().parent.parent / "app" / "static"


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _session(bus):
    settings = Settings(llm_enabled=False, vertical_speech=False)
    sent = []

    async def send(msg):
        sent.append(msg)

    session = CallSession("CAdesk2", send, ComplianceAgent(settings), settings, Stats())
    session.on_event = bus.publish
    return session, sent


def test_caller_event_shows_a_safe_mask_pattern_before_and_after():
    bus = LiveBus()
    session, _ = _session(bus)

    async def scenario():
        await session.on_setup({"sessionId": "CAdesk2", "customParameters": {}})
        await session.handle({
            "type": "prompt", "last": True,
            "voicePrompt": "계좌번호 110-123-456789, 연락처 010-1234-5678인데 현금 2,700만 원이 들어왔어요",
        })

    _run(scenario())
    snapshot = bus.snapshot()
    dumped = json.dumps(snapshot, ensure_ascii=False)
    assert "110-123-456789" not in dumped
    assert "010-1234-5678" not in dumped

    caller = next(e for e in snapshot["events"] if e["kind"] == "caller")
    patterns = caller["patterns"]
    kinds = {p["kind"] for p in patterns}
    assert {"account", "phone"} <= kinds
    account = next(p for p in patterns if p["kind"] == "account")
    assert account["pattern"] == "***-***-******"
    assert account["token"] == "[계좌번호]"
    assert account["label"] == "계좌번호"
    # the pattern contains no digit at all — it is the shape, not the value
    assert not any(ch.isdigit() for ch in account["pattern"])


def test_verdict_event_carries_the_article_title_basis_and_action():
    bus = LiveBus()
    session, _ = _session(bus)

    async def scenario():
        await session.on_setup({"sessionId": "CAdesk2", "customParameters": {}})
        await session.handle({"type": "prompt", "last": True,
                              "voicePrompt": "현금 구백만 원씩 세 번 나눠서 넣었어요"})

    _run(scenario())
    events = bus.snapshot()["events"]
    verdict = next(e for e in events if e["kind"] == "verdict")
    assert verdict["mode"] in ("rule", "hybrid")
    detail = verdict["citation_detail"]
    assert any(d["citation"] == "특정금융정보법 제4조의2" and "고액" in d["title"] for d in detail)
    ctr = next(v for v in verdict["verdicts"] if v["code"] == "CTR")
    assert ctr["basis"] and ctr["action"] and ctr["citations"]


def test_latency_and_speech_events_expose_first_token_ms():
    bus = LiveBus()
    session, _ = _session(bus)

    async def scenario():
        await session.on_setup({"sessionId": "CAdesk2", "customParameters": {}})
        await session.handle({"type": "prompt", "last": True,
                              "voicePrompt": "현금 구백만 원씩 세 번 나눠서 넣었어요"})

    _run(scenario())
    events = bus.snapshot()["events"]
    latency = next(e for e in events if e["kind"] == "latency")
    assert latency["first_token_ms"] is not None and latency["first_token_ms"] >= 0
    speech = next(e for e in events if e["kind"] == "speech")
    assert speech["mode"] == "rule" and speech["model_used"] is False
    assert session.last_delivery["first_token_ms"] == latency["first_token_ms"]


def test_stats_publishes_the_llm_layer_without_any_secret():
    with TestClient(app) as client:
        stats = client.get("/stats").json()
    assert "llm" in stats
    llm = stats["llm"]
    assert llm["streaming"] is True
    assert llm["provider"] in ("anthropic", "openai", "gemini")
    assert llm["model"]
    assert "api_key" not in json.dumps(llm).lower()
    assert "llm_enabled" in stats


def test_desk_page_has_the_hybrid_masking_and_latency_panels():
    html = (STATIC / "desk.html").read_text(encoding="utf-8")
    for needle in ("실시간 판정 데스크", "/api/live", "raw_chars_stored",
                   "실시간 마스킹 전/후", "first_token_ms", "llm_first_token_ms",
                   "LLM + Rule Hybrid", "speech_delta", "citation_detail",
                   "patterns", "llm_first_token_ms"):
        assert needle in html, needle


def test_simulator_page_has_english_scenarios_mask_patterns_and_delivery_panel():
    html = (STATIC / "simulator.html").read_text(encoding="utf-8")
    for needle in ("EN · Cash 12M × 3", "EN · CTR vs US", "EN · When is it due?",
                   "langToggle", "verdictDetail", "maskPatterns", "modeBadge",
                   "'delivery'", "firstToken", "llmFirstToken", "raw_chars_stored: 0"):
        assert needle in html, needle


def test_simulator_socket_sends_mask_patterns_turn_meta_and_delivery():
    with TestClient(app) as client:
        with client.websocket_connect("/simulator/ws") as ws:
            assert ws.receive_json()["kind"] == "greeting"
            ws.send_json({"type": "user", "text": "계좌 110-123-456789로 현금 2,700만 원이 들어왔어요"})
            echo = ws.receive_json()
            assert echo["kind"] == "user"
            assert "110-123" not in echo["text"]
            assert echo["patterns"] and echo["patterns"][0]["pattern"] == "***-***-******"
            assert "110-123" not in json.dumps(echo, ensure_ascii=False)

            turn = ws.receive_json()
            assert turn["kind"] == "turn"
            assert turn["mode"] in ("rule", "hybrid")
            assert turn["llm"]["streaming"] is True
            assert turn["language"] == "ko-KR"

            while True:
                msg = ws.receive_json()
                if msg["kind"] == "language":
                    continue
                assert msg["kind"] == "token", msg
                if msg["last"]:
                    break
            delivery = ws.receive_json()
            assert delivery["kind"] == "delivery"
            assert delivery["first_token_ms"] is not None
            assert delivery["mode"] in ("rule", "hybrid")
            assert delivery["intent"] == "case"
