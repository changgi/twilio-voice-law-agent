"""The guarded, self-closing test-recording window.

The demo package needs one recorded call, and the deployment's environment is
not editable from the dashboard's value field.  So the switch is a runtime
window: operator secret in, minutes out, and it closes itself — the service's
default remains "records nothing".
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import main
from app.main import app


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c
    main.RECORDING_WINDOW["until"] = 0.0


def _secret(monkeypatch, value="operator-secret"):
    monkeypatch.setattr(main, "operator_secret", lambda: value, raising=False)
    return {"X-Trigger-Password": value}


def test_window_needs_the_operator_secret(client, monkeypatch):
    _secret(monkeypatch)
    assert client.post("/api/recording", json={"minutes": 5}).status_code == 401
    assert client.post("/api/recording", json={"minutes": 5},
                       headers={"X-Trigger-Password": "nope"}).status_code == 401
    assert main.recording_on() is False


def test_no_operator_secret_means_the_switch_is_off(client, monkeypatch):
    monkeypatch.setattr(main, "operator_secret", lambda: "", raising=False)
    assert client.post("/api/recording", json={"minutes": 5}).status_code == 503


def test_open_window_records_the_next_call_and_closes_by_itself(client, monkeypatch):
    headers = _secret(monkeypatch)
    assert "<Start>" not in client.get("/twiml").text

    opened = client.post("/api/recording", json={"minutes": 5}, headers=headers)
    assert opened.status_code == 200
    assert opened.json()["recording"] is True

    twiml = client.get("/twiml").text
    assert "<Start><Recording" in twiml
    assert 'channels="dual"' in twiml
    assert twiml.index("<Start>") < twiml.index("<Connect>")
    # the greeting says it out loud, inside the recording
    assert "녹음" in twiml

    stats = client.get("/stats").json()["test_recording"]
    assert stats["enabled"] is True
    assert stats["env_flag"] is False
    assert stats["window_until"]

    # the window expires on its own
    main.RECORDING_WINDOW["until"] = 0.0
    assert main.recording_on() is False
    assert "<Start>" not in client.get("/twiml").text


def test_window_can_be_closed_early(client, monkeypatch):
    headers = _secret(monkeypatch)
    client.post("/api/recording", json={"minutes": 30}, headers=headers)
    closed = client.delete("/api/recording", headers=headers)
    assert closed.status_code == 200
    assert closed.json()["recording"] is False
    assert "<Start>" not in client.get("/twiml").text


def test_window_length_is_clamped(client, monkeypatch):
    headers = _secret(monkeypatch)
    client.post("/api/recording", json={"minutes": 100000}, headers=headers)
    import time as _time
    remaining = main.RECORDING_WINDOW["until"] - _time.time()
    assert 119 * 60 < remaining <= 120 * 60 + 5
