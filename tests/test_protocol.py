import json

import pytest

from app import protocol


def test_text_message_defaults():
    msg = protocol.text("안녕하세요", last=True)
    assert msg == {"type": "text", "token": "안녕하세요", "last": True}
    assert protocol.validate_outbound(msg)


def test_text_rejects_unknown_field():
    msg = {"type": "text", "token": "x", "bogus": 1}
    with pytest.raises(protocol.ProtocolError):
        protocol.validate_outbound(msg)


def test_text_requires_string_token():
    with pytest.raises(protocol.ProtocolError):
        protocol.text(None)  # type: ignore[arg-type]


def test_play_requires_absolute_url():
    assert protocol.play("https://example.com/a.mp3")["source"].startswith("https://")
    with pytest.raises(protocol.ProtocolError):
        protocol.play("/a.mp3")


def test_send_digits_validation():
    assert protocol.send_digits("9www1")["digits"] == "9www1"
    for bad in ["", "12a", None]:
        with pytest.raises(protocol.ProtocolError):
            protocol.send_digits(bad)  # type: ignore[arg-type]


def test_language_needs_one_tag_and_hints_requires_transcription():
    assert protocol.language(tts_language="ko-KR")["ttsLanguage"] == "ko-KR"
    with pytest.raises(protocol.ProtocolError):
        protocol.language()
    with pytest.raises(protocol.ProtocolError):
        protocol.language(hints="STR")


def test_end_encodes_handoff_as_json_string():
    msg = protocol.end(handoff={"reason": "human_handoff"})
    assert json.loads(msg["handoffData"])["reason"] == "human_handoff"
    assert protocol.validate_outbound(msg)


def test_parse_setup_and_prompt():
    setup = protocol.parse_inbound(json.dumps({
        "type": "setup", "sessionId": "VX1", "callSid": "CA1",
        "customParameters": {"tenant": "bank-a"},
    }))
    assert setup["customParameters"]["tenant"] == "bank-a"

    prompt = protocol.parse_inbound(json.dumps({
        "type": "prompt", "voicePrompt": "현금 900만원", "last": True, "lang": "ko-KR",
    }))
    assert prompt["last"] is True


def test_parse_rejects_bad_payloads():
    with pytest.raises(protocol.ProtocolError):
        protocol.parse_inbound("not json")
    with pytest.raises(protocol.ProtocolError):
        protocol.parse_inbound(json.dumps({"type": "shout"}))
    with pytest.raises(protocol.ProtocolError):
        protocol.parse_inbound(json.dumps({"type": "prompt", "voicePrompt": 3, "last": True}))
    with pytest.raises(protocol.ProtocolError):
        protocol.parse_inbound(json.dumps({"type": "dtmf", "digit": "12"}))


def test_parse_accepts_string_boolean_last():
    msg = protocol.parse_inbound(json.dumps({"type": "prompt", "voicePrompt": "hi", "last": "true"}))
    assert msg["last"] is True


def test_dumps_is_valid_json():
    raw = protocol.dumps(protocol.text("가", last=False))
    assert json.loads(raw)["type"] == "text"
