"""세로 발화 (vertical speech): the breath that keeps an answer from running sideways.

The rule came from an announcer's coaching — do not flow the words horizontally;
press each phrase down and leave a little air between them, so the listener has
time to weigh what was just said.  On this line it has to be three things at
once:

* a pause the ear can hear (an SSML ``<break/>`` after a clause, since a Korean
  comma alone is only ~150 ms);
* a sentence per frame, so two thoughts never share one ribbon of audio;
* nothing split that the caller checks the answer against — an amount, a
  citation, a thousands mark, a keypad number.

The last point is what these tests guard hardest: a pause in the wrong place
turns ``1,025권`` into "one" and "twenty-five".
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app import speech
from app.config import Settings, load_settings
from app.llm import SYSTEM_PROMPT, split_sentences
from app.main import app


# ---------------------------------------------------------------------------
# verticalize()
# ---------------------------------------------------------------------------

def test_a_clause_comma_becomes_a_breath():
    text = "요약을 들으시려면 1번, 실무자 연결은 2번, 통화 종료는 3번입니다."
    out = speech.verticalize(text, breath_ms=240)
    assert out.count('<break time="240ms"/>') == 2
    assert "1번, <break time=" in out and "2번, <break time=" in out
    # The words themselves are untouched: only pause tags were added.
    assert speech.strip_breaks(out) == text


def test_two_sentences_in_one_frame_get_a_breath_between_them():
    text = ("현금 등 이천칠백만 원으로 1거래일 기준 천만원 이상입니다. "
            "근거는 특정금융정보법 제4조의2, 금융회사등의 고액 현금거래 보고 조항입니다.")
    out = speech.verticalize(text)
    assert "이상입니다. <break time=" in out
    assert "제4조의2, <break time=" in out


def test_a_pause_never_splits_an_amount_citation_or_thousands_mark():
    text = "법정 보존기간 1,025권, 27,000,000원 규모입니다. 근거는 특정금융정보법 제4조의2입니다."
    out = speech.verticalize(text)
    assert "1,025권" in out and "27,000,000원" in out
    assert "특정금융정보법 제4조의2입니다." in out
    assert speech.strip_breaks(out) == text


def test_the_last_word_of_an_answer_never_ends_on_a_pause_tag():
    out = speech.verticalize("거래일부터 30일 이내에 CTR로 보고하세요.")
    assert not out.rstrip().endswith("/>")
    assert out.endswith(".")
    # A segment that arrives with trailing space must not get a pause after its
    # last full stop either — that tag would open the next frame on silence.
    spaced = speech.verticalize("금액이 얼마였는지 말씀해 주세요. ")
    assert spaced == "금액이 얼마였는지 말씀해 주세요. "


def test_pause_tags_do_not_count_towards_the_frame_limit():
    """A 110-character answer is one frame, not three frames opening on silence.

    The tags add ~23 characters each; counting them split the sentence list and
    every following frame began with a ``<break/>`` on the live line.
    """
    from app.session import _chunks

    first = "가상자산을 현금화해 해외로 빼내는 구조는 자금 출처와 수취인 확인이 어려워 전형적인 의심 유형으로 봅니다. "
    second = "금액 기준 없이 합당한 근거가 있으면 지체 없이 보고합니다. "
    third = "근거는 특정금융정보법 제4조, 불법재산으로 의심되는 거래의 보고 조항입니다."
    tagged = speech.verticalize(first + second + third)
    assert speech.spoken_chars(tagged) <= 180
    chunks = _chunks(tagged)
    assert len(chunks) == 1, chunks
    assert not chunks[0].startswith("<break")


def test_a_frame_never_opens_on_a_pause():
    from app.session import _chunks

    assert _chunks('<break time="240ms"/> 금액 기준 없이 보고합니다.') == ["금액 기준 없이 보고합니다."]


def test_verticalize_is_idempotent():
    once = speech.verticalize("가, 나, 다. 라, 마.")
    assert speech.verticalize(once) == once


def test_english_is_left_alone():
    text = "Press 1 for a summary, 2 for a compliance officer, 3 to end."
    assert speech.verticalize(text) == text


def test_a_provider_without_ssml_keeps_the_wording_exactly():
    text = "요약을 들으시려면 1번, 실무자 연결은 2번, 통화 종료는 3번입니다."
    assert speech.verticalize(text, ssml=False) == text
    assert speech.supports_ssml("Google") is True
    assert speech.supports_ssml("Amazon") is True
    assert speech.supports_ssml("ElevenLabs") is False


def test_the_pause_time_is_counted_separately_from_the_words():
    out = speech.verticalize("가, 나, 다.")
    assert speech.spoken_chars(out) == 6            # "가나다." — tags take no time to say
    assert speech.breath_seconds(out) == pytest.approx(0.48)
    assert speech.breath_count(out) == 2


# ---------------------------------------------------------------------------
# The line itself
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _tokens(ws):
    tokens = []
    while True:
        msg = ws.receive_json()
        if msg.get("type") == "text":
            tokens.append(msg)
            if msg.get("last"):
                return tokens


def test_the_phone_line_is_given_pauses_and_the_browser_is_not(client):
    """The caller hears the breath; the simulator screen shows a clean sentence."""
    with client.websocket_connect("/ws") as ws:
        ws.send_text(json.dumps({"type": "setup", "sessionId": "VXv1", "callSid": "CA-vert-1"}))
        ws.send_text(json.dumps({
            "type": "prompt", "last": True,
            "voicePrompt": "손님이 현금으로 구백만 원씩 세 번 나눠서 넣었는데 어떻게 해야 하나요?",
        }))
        tokens = _tokens(ws)
    spoken = "".join(t["token"] for t in tokens)
    assert '<break time="240ms"/>' in spoken          # the breath reaches Twilio
    assert sum(1 for t in tokens if t["last"]) == 1   # one turn, one ending
    assert "이천칠백만 원" in spoken                     # amounts stay whole
    assert not spoken.rstrip().endswith("/>")          # the turn does not end on a tag

    with client.websocket_connect("/simulator/ws") as s:
        s.receive_json()                               # greeting
        s.send_json({"type": "user", "text": "현금 천만 원을 넣었어요"})
        shown = []
        while True:
            msg = s.receive_json()
            if msg.get("kind") == "token":
                shown.append(msg["token"])
                if msg.get("last"):
                    break
    assert "<break" not in "".join(shown)


def test_stats_reports_the_vertical_setting(client):
    stats = client.get("/stats").json()
    assert stats["speech"]["vertical"] is True
    assert stats["speech"]["breath_ms"] == 240
    assert stats["speech"]["ssml"] is True             # Google TTS reads <break/>


def test_the_setting_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("VERTICAL_SPEECH", "false")
    assert load_settings().vertical_speech is False
    monkeypatch.setenv("VERTICAL_BREATH_MS", "320")
    assert load_settings().vertical_breath_ms == 320


# ---------------------------------------------------------------------------
# The model is asked for the same shape
# ---------------------------------------------------------------------------

def test_the_model_is_told_to_speak_vertically():
    assert "세로로" in SYSTEM_PROMPT
    assert "쉼표" in SYSTEM_PROMPT
    assert "45자" in SYSTEM_PROMPT


def test_a_long_model_sentence_is_cut_at_its_clause():
    long = ("감면율과 상환기간은 규정 범위 안에서 규칙 엔진이 계산하고, "
            "ML이 상환 지속 가능성을 판단하고, LLM이 사유를 설명합니다.")
    chunks = split_sentences(long)
    assert len(chunks) >= 2
    assert all(len(c) <= 60 for c in chunks)
