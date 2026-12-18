"""The browser simulator speaks the same brain over its own small protocol."""

import json
import os
from pathlib import Path
import re

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def settings():
    from app.config import Settings
    return Settings(llm_enabled=False, language="ko-KR", vertical_speech=False)


@pytest.fixture()
def agent(settings):
    from app.agent import ComplianceAgent
    return ComplianceAgent(settings)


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


# ---------------------------------------------------------------------------
# Continuous voice turns: after the first spoken turn, the next one must work
# ---------------------------------------------------------------------------

def test_simulator_three_turns_in_a_row_all_answer(client):
    """One socket, three caller prompts — every turn gets its own streamed answer."""
    with client.websocket_connect("/simulator/ws") as ws:
        assert ws.receive_json()["kind"] == "greeting"
        prompts = [
            "현금 구백만 원씩 세 번 나눠서 넣었어요",
            "그럼 보고는 언제까지 해야 하나요?",
            "가상자산 거래소 이상거래는 어디에 보고하나요?",
        ]
        for i, text in enumerate(prompts, 1):
            ws.send_json({"type": "user", "text": text})
            echo = ws.receive_json()
            assert echo["kind"] == "user"
            panel = ws.receive_json()
            assert panel["kind"] == "turn", f"turn {i}: panel missing"
            assert panel["intent"], f"turn {i}: intent missing"
            tokens = []
            while True:
                msg = ws.receive_json()
                assert msg["kind"] == "token", f"turn {i}: unexpected {msg['kind']}"
                tokens.append(msg["token"])
                if msg["last"]:
                    break
            assert "".join(tokens).strip(), f"turn {i}: empty answer"
            # the per-turn delivery stats follow the last token
            delivery = ws.receive_json()
            assert delivery["kind"] == "delivery", f"turn {i}: unexpected {delivery['kind']}"
            assert delivery["first_token_ms"] is not None
            # Frames keep their separating space (strip_breaks used to eat it and
            # two sentences arrived glued as "…대상입니다.현금 등…").
            joined = "".join(tokens)
            assert joined == " ".join(t.strip() for t in tokens) + (" " if joined.endswith(" ") else "")
            assert not re.search(r"[.!?][가-힣]", joined), f"turn {i}: frames glued: {joined[:120]!r}"
            # Every answer is streamed in one or more frames and closed by exactly one last=True


def test_simulator_ping_is_acknowledged(client):
    with client.websocket_connect("/simulator/ws") as ws:
        ws.receive_json()  # greeting
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"kind": "pong"}


def test_touch_silence_pushes_the_prompt_back(settings, agent):
    """The browser pings while the mic is open; a pinging caller is not 'silent'."""
    import asyncio
    from app.session import CallSession, Stats

    sent = []

    async def send(msg):
        sent.append(msg)

    tiny = settings.__class__(**{**settings.__dict__, "silence_timeout_s": 0.05, "vertical_speech": False})
    session = CallSession("SIMq", send, agent, tiny, Stats())

    async def run():
        await session.on_setup({"sessionId": "SIMq", "customParameters": {"tenant": "simulator"}})
        session._start_silence()
        for _ in range(4):
            await asyncio.sleep(0.02)
            session.touch_silence()
        await asyncio.sleep(0.02)
        assert sent == [], "a ping every 20 ms must keep the 50 ms silence timer from firing"
        await asyncio.sleep(0.12)
        assert any(m.get("type") == "text" for m in sent), "once pings stop, the prompt still arrives"

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(run())
    finally:
        if session._silence and not session._silence.done():
            session._silence.cancel()
        for task in asyncio.all_tasks(loop):
            task.cancel()
        loop.run_until_complete(asyncio.gather(*asyncio.all_tasks(loop), return_exceptions=True))
        loop.close()


def test_simulator_mic_loop_contract():
    """The voice loop must not regress to the per-token speak()/no-state version."""
    html = (Path(__file__).resolve().parent.parent / "app" / "static" / "simulator.html").read_text(encoding="utf-8")
    # one utterance per answer, with an end fallback and a start watchdog
    assert "speak(m.token)" not in html
    assert "u.onend = finish" in html and "u.onerror = finish" in html
    assert "TTS_START_TIMEOUT_MS" in html and "TTS_MS_PER_CHAR" in html
    # recognition is released before TTS and before the next session
    assert "r.abort()" in html
    assert "InvalidStateError" in html
    assert "REC_SILENCE_TIMEOUT_MS" in html and "REC_START_TIMEOUT_MS" in html
    # the answer is collected and spoken once, on last=True
    assert "if(m.last)" in html
    # the open mic keeps the server's silence prompt away
    assert "type:'ping'" in html


def _find_node():
    import glob
    import shutil

    env = os.environ.get("NODE_BIN")
    if env and Path(env).exists():
        return env
    exe = shutil.which("node")
    if exe:
        return exe
    for pattern in ("/workspace/.node/node-*/bin/node", str(Path.home() / ".node/*/bin/node"), "/usr/local/bin/node"):
        hits = sorted(glob.glob(pattern))
        if hits:
            return hits[-1]
    return None


@pytest.mark.skipif(_find_node() is None, reason="node is not installed")
def test_simulator_client_voice_loop_runs_three_turns():
    """Drive the real inline script through 3 turns and the iPhone failure modes."""
    import subprocess

    repo = Path(__file__).resolve().parent.parent
    proc = subprocess.run(
        [_find_node(), str(repo / "tests" / "simulator_client_harness.mjs")],
        cwd=str(repo), capture_output=True, text=True, timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + "\n" + proc.stderr
    assert "client scenarios passed" in proc.stdout
    assert "three voice turns in a row" in proc.stdout


def test_silence_goodbye_really_ends_when_playout_tail_is_on(settings, agent):
    """Production has PLAYOUT_TAIL=true: the goodbye must send `end` once and close.

    _speak() used to arm another silence watcher at the end of its own speech;
    when the watcher calling it was the goodbye itself, that armed watcher's
    cancel hit the goodbye at its next await (the playout wait), so the `end`
    frame and the closed flag were never reached and the goodbye repeated every
    eight seconds on the live simulator.
    """
    import asyncio
    from app.session import CallSession, Stats

    sent = []

    async def send(msg):
        sent.append(msg)

    prodish = settings.__class__(**{
        **settings.__dict__,
        "silence_timeout_s": 0.01,
        "playout_tail": True,
        "playout_pad_s": 0.02,
        "playout_sec_per_char": 0.0,
        "vertical_speech": False,
    })
    session = CallSession("SIMend", send, agent, prodish, Stats())

    async def run():
        await session.on_setup({"sessionId": "SIMend", "customParameters": {}})
        session._start_silence()
        await asyncio.sleep(0.4)

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(run())
        assert session.closed is True
        assert sent[-1]["type"] == "end"
        tokens = "".join(m.get("token", "") for m in sent if m.get("type") == "text")
        assert tokens.count("계속 계시나요") == 2
        assert tokens.count("좋은 하루") == 1, "the goodbye must be spoken once, not every 8 seconds"
        assert session._silence is None or session._silence.done()
    finally:
        pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.close()
