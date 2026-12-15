import base64
import hashlib
import hmac
import xml.etree.ElementTree as ET

import pytest

from app import twiml


def _parse(xml: str):
    return ET.fromstring(xml)


def test_twiml_structure_and_attributes():
    xml = twiml.build_twiml(
        wss_url="wss://voice.example.com/ws",
        welcome_greeting="안녕하세요 <통화 감독관>입니다",
        language="ko-KR",
        tts_provider="Google",
        voice="ko-KR-Wavenet-A",
        transcription_provider="Deepgram",
        speech_model="nova-3-general",
        parameters={"tenant": "bank-a"},
    )
    root = _parse(xml)
    assert root.tag == "Response"
    cr = root.find("./Connect/ConversationRelay")
    assert cr is not None
    assert cr.get("url") == "wss://voice.example.com/ws"
    assert cr.get("language") == "ko-KR"
    assert cr.get("dtmfDetection") == "true"
    assert cr.get("interruptible") == "any"
    assert cr.get("applicationReconnect") == "true"
    assert cr.get("welcomeGreeting") == "안녕하세요 <통화 감독관>입니다"
    param = cr.find("./Parameter")
    assert param is not None and param.get("name") == "tenant"


def test_url_must_be_wss():
    with pytest.raises(ValueError):
        twiml.build_twiml(wss_url="https://x/ws", welcome_greeting="hi")


def test_xml_escaping_of_hostile_greeting():
    xml = twiml.build_twiml(
        wss_url="wss://x/ws",
        welcome_greeting='a"b\'c<d>&',
    )
    root = _parse(xml)
    cr = root.find("./Connect/ConversationRelay")
    assert cr.get("welcomeGreeting") == 'a"b\'c<d>&'


def test_signature_matches_twilio_algorithm():
    from app.signature import expected_signature, validate

    token = "12345"
    url = "https://voice.example.com/twiml"
    params = {"CallSid": "CA123", "From": "+821012345678"}
    data = url + "CallSidCA123" + "From+821012345678"
    manual = base64.b64encode(
        hmac.new(token.encode(), data.encode(), hashlib.sha1).digest()
    ).decode()
    assert expected_signature(token, url, params) == manual
    assert validate(token, url, params, manual)
    assert not validate(token, url, params, "wrong")
    assert not validate("", url, params, manual)
