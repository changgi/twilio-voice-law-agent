"""Temporary test recording (ENABLE_TEST_RECORDING).

The switch exists only for the recorded test call that produces the demo
package: when it is off the TwiML must stay exactly as it was, and when it is
on the recording must be started *before* ConversationRelay, announce itself,
and report its status back to us.
"""

from __future__ import annotations

import dataclasses
import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from app import main as app_main
from app import twiml
from app.agent import ComplianceAgent
from app.config import settings
from app.session import CallState


def _parse(xml: str):
    return ET.fromstring(xml)


# --- TwiML builder -------------------------------------------------------


def test_recording_absent_by_default():
    xml = twiml.build_twiml(wss_url="wss://x/ws", welcome_greeting="안녕하세요")
    root = _parse(xml)
    assert root.find("./Start") is None
    assert root.find("./Connect/ConversationRelay") is not None


def test_recording_precedes_connect_and_is_dual_channel():
    xml = twiml.build_twiml(
        wss_url="wss://x/ws",
        welcome_greeting="안녕하세요",
        recording_status_callback="https://voice.example.com/recording-status",
    )
    root = _parse(xml)
    children = list(root)
    assert [child.tag for child in children] == ["Start", "Connect"]
    recording = root.find("./Start/Recording")
    assert recording is not None
    assert recording.get("channels") == "dual"
    assert recording.get("track") == "both"
    assert recording.get("trim") == "do-not-trim"
    assert recording.get("recordingStatusCallback") == "https://voice.example.com/recording-status"
    assert recording.get("recordingStatusCallbackMethod") == "POST"
    assert "in-progress" in recording.get("recordingStatusCallbackEvent")
    assert "completed" in recording.get("recordingStatusCallbackEvent")
    assert "absent" in recording.get("recordingStatusCallbackEvent")


def test_recording_rejects_relative_callback():
    with pytest.raises(ValueError):
        twiml.build_twiml(
            wss_url="wss://x/ws",
            welcome_greeting="hi",
            recording_status_callback="/recording-status",
        )


# --- Endpoint gating -----------------------------------------------------


@pytest.fixture()
def client():
    with TestClient(app_main.app) as c:
        yield c


@pytest.fixture()
def recording_on(monkeypatch):
    patched = dataclasses.replace(settings, test_recording_enabled=True)
    monkeypatch.setattr(app_main, "settings", patched)
    return patched


def test_twiml_endpoint_has_no_recording_when_off(client):
    resp = client.post("/twiml", data={"From": "+16502522401", "CallSid": "CAtest"})
    assert resp.status_code == 200
    assert "<Start>" not in resp.text
    assert "녹음됩니다" not in resp.text


def test_twiml_endpoint_starts_recording_when_on(client, recording_on):
    resp = client.post("/twiml", data={"From": "+16502522401", "CallSid": "CAtest"})
    assert resp.status_code == 200
    root = _parse(resp.text)
    assert [child.tag for child in root] == ["Start", "Connect"]
    assert root.find("./Start/Recording").get("recordingStatusCallback").endswith("/recording-status")
    greeting = root.find("./Connect/ConversationRelay").get("welcomeGreeting")
    assert greeting.startswith(recording_on.recording_notice)
    assert app_main.settings.welcome_greeting in greeting


def test_recording_status_callback_keeps_metadata_only(client):
    resp = client.post("/recording-status", data={
        "CallSid": "CAtest123",
        "RecordingSid": "REtest123",
        "RecordingStatus": "completed",
        "RecordingDuration": "42",
        "RecordingChannels": "2",
        "RecordingTrack": "both",
        "RecordingUrl": "https://api.twilio.com/2010-04-01/Accounts/ACx/Recordings/REtest123",
    })
    assert resp.status_code == 204
    block = client.get("/stats").json()["test_recording"]
    latest = block["events"][-1]
    assert latest["recording_sid"] == "REtest123"
    assert latest["status"] == "completed"
    assert latest["duration_s"] == "42"
    assert latest["channels"] == "2"
    # the media URL is deliberately not kept
    assert "RecordingUrl" not in latest
    assert "https://api.twilio.com" not in str(block)


# --- What the agent says about recording ---------------------------------


def _privacy_turn(settings_used, text="계좌번호가 ***-***-******이고 이거 남나요?", recording=False):
    agent = ComplianceAgent(settings_used)
    state = CallState(call_sid="CA-test", recording=recording)
    return agent.respond(state, text)


@pytest.mark.asyncio
async def test_privacy_answer_stays_product_line_when_off():
    turn = await _privacy_turn(settings)
    assert turn.intent == "privacy"
    assert "녹음하지 않습니다" in turn.text


@pytest.mark.asyncio
async def test_privacy_answer_tells_the_truth_when_on():
    turn = await _privacy_turn(settings, recording=True)
    assert turn.intent == "privacy"
    assert "녹음되고 있습니다" in turn.text
    assert "녹음하지 않습니다" not in turn.text
    assert "저장되지 않습니다" in turn.text
