"""The browser simulator speaks the same brain over its own small protocol."""

import json
import re

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_simulator_streams_greeting_tokens_and_turn_panel(client):
    with client.websocket_connect("/simulator/ws") as ws:
        hello = ws.receive_json()
        assert hello["kind"] == "greeting"
        assert "통화 감독관" in hello["text"]

        ws.send_json({"type": "user", "text": "계좌 110-123-456789로 현금 2,700만 원이 들어왔어요"})
        user_echo = ws.receive_json()
        assert user_echo["kind"] == "user"
        assert "110-123" not in user_echo["text"]
        assert user_echo["masked"][0]["kind"] == "account"

        turn_panel = ws.receive_json()
        assert turn_panel["kind"] == "turn"
        assert turn_panel["intent"] == "case"
        assert any(v["code"] == "CTR" for v in turn_panel["verdicts"])
        assert "특정금융정보법 제4조의2" in turn_panel["citations"]
        assert turn_panel["summary"]

        tokens = []
        while True:
            msg = ws.receive_json()
            assert msg["kind"] == "token"
            tokens.append(msg["token"])
            if msg["last"]:
                break
        spoken = "".join(tokens)
        assert "110-123" not in spoken
        assert "이천칠백만 원" in spoken
        assert not re.search(r"\d,\d{3}", spoken)


def test_simulator_dtmf_summary(client):
    with client.websocket_connect("/simulator/ws") as ws:
        ws.receive_json()  # greeting
        ws.send_json({"type": "user", "text": "신규 계좌로 오천만 원이 들어왔다가 바로 빠져나갔어요"})
        ws.receive_json()  # user echo
        ws.receive_json()  # turn panel
        while not ws.receive_json()["last"]:
            pass
        ws.send_json({"type": "dtmf", "digit": "1"})
        tokens = []
        while True:
            msg = ws.receive_json()
            if msg["kind"] != "token":
                continue
            tokens.append(msg["token"])
            if msg["last"]:
                break
        assert "요약" in "".join(tokens)
