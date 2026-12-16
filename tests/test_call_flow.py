import json
import re

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _consume(ws):
    """Collect tokens until the reply is finished."""
    tokens, other = [], []
    while True:
        msg = ws.receive_json()
        if msg.get("type") == "text":
            tokens.append(msg["token"])
            if msg.get("last"):
                break
        else:
            other.append(msg)
    return "".join(tokens).strip(), other


def test_health_and_stats(client):
    health = client.get("/health").json()
    assert health["ok"] is True
    assert health["ws_url"].endswith("/ws")
    stats = client.get("/stats").json()
    assert stats["knowledge"]["articles"] == 45
    assert stats["privacy"]["raw_chars_stored"] == 0


def test_twiml_endpoint(client):
    resp = client.get("/twiml")
    assert resp.status_code == 200
    assert "ConversationRelay" in resp.text
    assert resp.headers["content-type"].startswith("application/xml")
    assert re.search(r'language="ko-KR"', resp.text)


def test_twiml_endpoint_accepts_twilios_form_post(client):
    """Twilio posts application/x-www-form-urlencoded; Starlette needs python-multipart for it."""
    resp = client.post("/twiml", data={
        "From": "+16502522401", "To": "+16502522401", "CallSid": "CAform-post",
    })
    assert resp.status_code == 200
    assert "ConversationRelay" in resp.text


def test_form_parser_dependency_is_installed():
    """Guards the deployment: without the parser every inbound call would 500."""
    import multipart  # noqa: F401


def test_outbound_trigger_disabled_without_password(client):
    resp = client.post("/api/call", json={"to": "+821012345678"})
    assert resp.status_code in (401, 503)


def test_full_call_over_conversation_relay(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({
            "type": "setup", "sessionId": "VX1", "callSid": "CA-e2e-1",
            "customParameters": {"tenant": "bank-a"},
        }))
        ws.send_text(json.dumps({
            "type": "prompt", "last": True,
            "voicePrompt": "손님이 현금으로 구백만 원씩 세 번 나눠서 넣었는데 어떻게 해야 하나요?",
        }))
        answer, other = _consume(ws)
        assert "고액현금거래" in answer
        assert "특정금융정보법 제4조의2" in answer
        assert "1번" in answer  # DTMF menu
        assert all(m.get("type") in {"text"} for m in other) or other == []

        # A question about the basis must be answered from the same article.
        ws.send_text(json.dumps({"type": "prompt", "last": True,
                                 "voicePrompt": "근거 조문이 뭐예요?"}))
        answer2, _ = _consume(ws)
        assert "제4조의2" in answer2

        # DTMF 1 -> spoken summary
        ws.send_text(json.dumps({"type": "dtmf", "digit": "1"}))
        answer3, _ = _consume(ws)
        assert "요약" in answer3


def test_personal_data_never_reaches_the_speaker(client):
    account = "110-123-456789"
    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "sessionId": "VX2", "callSid": "CA-e2e-2"}))
        ws.send_text(json.dumps({
            "type": "prompt", "last": True,
            "voicePrompt": f"계좌번호 {account}로 현금 2,700만 원이 하루에 들어왔습니다",
        }))
        answer, _ = _consume(ws)
        assert "110-123" not in answer
        assert "456789" not in answer
        assert "가렸" in answer          # the agent tells the caller it masked
        assert "이천칠백만 원" in answer    # the amount is preserved, read as a Korean speaker says it
        assert not re.search(r"\d,\d{3}", answer)   # no digit groups for the TTS to misread


def test_human_handoff_ends_the_session(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "sessionId": "VX3", "callSid": "CA-e2e-3"}))
        ws.send_text(json.dumps({"type": "prompt", "last": True,
                                 "voicePrompt": "신규 계좌로 오천만 원이 들어왔다가 바로 빠져나갔어요"}))
        _consume(ws)
        ws.send_text(json.dumps({"type": "prompt", "last": True,
                                 "voicePrompt": "상담원 연결해 주세요"}))
        _consume(ws)
        end = ws.receive_json()
        assert end["type"] == "end"
        handoff = json.loads(end.get("handoffData") or "{}")
        assert handoff.get("reason") == "human_handoff"
        assert "오천" not in json.dumps(handoff, ensure_ascii=False)


def test_interrupt_stops_the_agent_and_keeps_state(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "sessionId": "VX4", "callSid": "CA-e2e-4"}))
        ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "현금",
                                 "durationUntilInterruptMs": 320}))
        ws.send_text(json.dumps({"type": "prompt", "last": True,
                                 "voicePrompt": "가상자산 거래소에서 금 2억원이 빠져나갔습니다"}))
        answer, _ = _consume(ws)
        assert "가상자산이용자보호법 제12조" in answer
        assert "이억" in answer


def test_reconnect_resumes_the_case(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "sessionId": "VX5", "callSid": "CA-e2e-5"}))
        ws.send_text(json.dumps({"type": "prompt", "last": True,
                                 "voicePrompt": "현금 구백만 원씩 넣었어요"}))
        _consume(ws)   # slot question: how many?
    # the call dropped here; Twilio reconnects with the same callSid
    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "sessionId": "VX5", "callSid": "CA-e2e-5",
                                 "connectionType": "reconnect", "reconnectAttempt": 1}))
        ws.send_text(json.dumps({"type": "prompt", "last": True, "voicePrompt": "세 번이요"}))
        answer, _ = _consume(ws)
        assert "고액현금거래" in answer


def test_simulator_endpoint_serves_html(client):
    resp = client.get("/simulator")
    assert resp.status_code == 200
    assert "통화 감독관" in resp.text
    assert "speechSynthesis" in resp.text


# --- second live call, end to end over ConversationRelay frames -------------

def test_virtual_asset_remittance_call_answers_and_keeps_one_amount(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "sessionId": "VX6", "callSid": "CA-e2e-6"}))
        ws.send_text(json.dumps({
            "type": "prompt", "last": True,
            "voicePrompt": "어제 가상자산 거래소에서 천이백만 원어치 코인을 현금화해서 "
                           "해외 계좌로 보냈는데, 이것도 특금법 보고 대상인가요?",
        }))
        answer, _ = _consume(ws)
        assert "의심거래보고" in answer
        assert "특정금융정보법 제4조" in answer
        assert "제5조의3" in answer
        assert "이천칠백만" not in answer
        assert not re.search(r"\d,\d{3}", answer)

        ws.send_text(json.dumps({"type": "prompt", "last": True,
                                 "voicePrompt": "그럼 천만 원 기준은 어떻게 되나요?"}))
        answer2, _ = _consume(ws)
        assert "천이백만 원" in answer2
        assert "이천이백" not in answer2 and "2,200" not in answer2
        assert "제4조의2" in answer2 and "30일" in answer2
        assert not re.search(r"\d,\d{3}", answer2)


def test_cut_off_threshold_fragment_stays_off_the_case_amount(client):
    """demo-call-3 reproduced: the fragment "그럼 천만 원 기준은" became 2,200만 원."""
    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "sessionId": "VX7", "callSid": "CA-e2e-7"}))
        ws.send_text(json.dumps({
            "type": "prompt", "last": True,
            "voicePrompt": "어제 거래소에서 천이백만 원어치 코인을 현금화해",
        }))
        answer, _ = _consume(ws)
        assert "천이백만 원" in answer

        ws.send_text(json.dumps({"type": "prompt", "last": True,
                                 "voicePrompt": "그럼 천만 원 기준은"}))
        answer2, _ = _consume(ws)
        assert "이천이백" not in answer2 and "2,200" not in answer2
        assert "천이백만 원" in answer2
        assert "제4조의2" in answer2 and "제5조의3" in answer2 and "제5조의2" in answer2
        assert not re.search(r"\d,\d{3}", answer2)


def test_tts_frames_follow_sentences_not_fragments():
    from app.session import _chunks
    # short answer stays one frame: no artificial pause in the middle
    assert _chunks("금액은 천만 원입니다. 기준은 30일입니다.") == ["금액은 천만 원입니다. 기준은 30일입니다."]
    # long answer splits only between sentences
    long = "가" * 100 + ". " + "나" * 100 + "."
    assert _chunks(long) == ["가" * 100 + ".", "나" * 100 + "."]
