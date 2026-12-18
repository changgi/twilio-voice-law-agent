"""Hybrid mode: the rule engine decides, the LLM streams the wording.

The contract under test:
* the rule engine still decides amounts, deadlines and articles;
* when an LLM is configured its valid sentences are streamed to the TTS as
  they arrive (``llm`` / ``speech_delta`` events, ``last=true`` at the end);
* a sentence that invents an article or a number is never spoken;
* a provider failure falls back to the deterministic answer, not to silence.
"""

from __future__ import annotations

import asyncio

import pytest

from app import config as config_module
from app.agent import CallState, ComplianceAgent
from app.config import Settings
from app.llm import LLMClient, numeric_tokens, parse_won_expr
from app.session import CallSession, Stats


HYBRID = Settings(llm_enabled=True, llm_provider="gemini", llm_model="gemini-2.5-flash",
                  vertical_speech=False, tts_provider="Google")


class FakeStreamLLM(LLMClient):
    """A provider stand-in: yields the given deltas (or raises an Exception)."""

    def __init__(self, chunks, settings=HYBRID, key="test-key"):
        super().__init__(settings)
        self.chunks = list(chunks)
        self._key = key
        self.seen = None

    @property
    def api_key(self):
        return self._key

    async def _stream_raw(self, system, user):
        self.seen = (system, user)
        for chunk in self.chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk


def _collect_stream(llm, draft, allowed, lang="ko-KR", facts="금액 2,700만 원"):
    meta = {}
    async def run():
        out = []
        async for sentence in llm.stream_polish(
                facts=facts, draft=draft, allowed_citations=allowed,
                lang=lang, meta=meta):
            out.append(sentence)
        return out
    return asyncio.run(run()), meta


def test_stream_polish_yields_sentences_as_they_complete():
    llm = FakeStreamLLM([
        "현금 등 2,700만 원이면 ",
        "고액현금거래 보고 대상입니다. ",
        "거래일부터 30일 이내에 보고하세요.",
    ])
    out, meta = _collect_stream(
        llm,
        "현금 등 2,700만 원이면 고액현금거래 보고 대상입니다. 거래일부터 30일 이내에 보고하세요.",
        ["특정금융정보법 제4조의2"],
    )
    assert out == ["현금 등 2,700만 원이면 고액현금거래 보고 대상입니다.",
                   "거래일부터 30일 이내에 보고하세요."]
    assert meta["sentences"] == 2
    assert meta["model"] == "gemini-2.5-flash"
    assert meta["provider"] == "gemini"
    assert meta["streaming"] is True
    assert meta["llm_first_token_ms"] >= 0
    assert "종합" not in meta


def test_korean_numeral_amounts_are_accepted_when_the_value_matches_the_draft():
    # The model wrote the amount as Hangul numerals instead of 2,700만 원.
    llm = FakeStreamLLM(["현금 등 2천칠백만 원으로 1거래일 기준 1천만 원 이상입니다. "])
    out, meta = _collect_stream(
        llm,
        "현금 등 2,700만 원으로 1거래일 기준 1천만원 이상입니다.",
        ["특정금융정보법 제4조의2"],
    )
    assert out == ["현금 등 2천칠백만 원으로 1거래일 기준 1천만 원 이상입니다."]
    assert "rejected" not in meta


def test_stream_polish_rejects_an_invented_citation_and_stops():
    llm = FakeStreamLLM([
        "현금 2,700만 원이면 보고 대상입니다. ",
        "특정금융정보법 제9조에 따라 보고하세요. ",
    ])
    out, meta = _collect_stream(
        llm, "현금 2,700만 원이면 보고 대상입니다. 거래일부터 30일 이내에 보고하세요.",
        ["특정금융정보법 제4조의2"],
    )
    assert out == ["현금 2,700만 원이면 보고 대상입니다."]
    assert meta["rejected"] == "ungrounded_citation"


def test_stream_polish_rejects_an_invented_number():
    llm = FakeStreamLLM([
        "현금 2,700만 원이면 보고 대상입니다. ",
        "거래일부터 15일 이내에 보고하세요.",
    ])
    out, meta = _collect_stream(
        llm, "현금 2,700만 원이면 보고 대상입니다. 거래일부터 30일 이내에 보고하세요.",
        ["특정금융정보법 제4조의2"],
    )
    assert out == ["현금 2,700만 원이면 보고 대상입니다."]
    assert meta["rejected"] == "ungrounded_number"


def test_a_number_from_the_rule_engine_facts_completes_a_followup_stream():
    # The English follow-up draft states only the deadline; the model restates
    # the case amount from the facts ("금액 1,200만 원").  It is grounded, so the
    # rest of the answer must still be spoken (it used to stop after one line).
    llm = FakeStreamLLM([
        "The CTR is due within 30 days of the transaction date. ",
        "The amount is 12 million won. ",
        "Basis: the Specific Financial Information Act, Article 4-2.",
    ])
    out, meta = _collect_stream(
        llm,
        "The CTR is due within 30 days of the transaction date. "
        "Basis: the Specific Financial Information Act, Article 4-2.",
        ["특정금융정보법 제4조의2"], lang="en-US", facts="금액 1,200만 원, 현금",
    )
    assert out == [
        "The CTR is due within 30 days of the transaction date.",
        "The amount is 12 million won.",
        "Basis: the Specific Financial Information Act, Article 4-2.",
    ]
    assert "rejected" not in meta


def test_stream_polish_rejects_a_bare_wrong_article():
    llm = FakeStreamLLM(["현금 2,700만 원이면 제9조에 따라 보고합니다. "])
    out, meta = _collect_stream(
        llm, "현금 2,700만 원이면 보고 대상입니다. 거래일부터 30일 이내에 보고하세요.",
        ["특정금융정보법 제4조의2"],
    )
    assert out == []
    assert meta["rejected"] == "ungrounded_citation"


def test_provider_error_before_the_first_sentence_yields_nothing():
    llm = FakeStreamLLM([RuntimeError("quota")])
    out, meta = _collect_stream(
        llm, "현금 2,700만 원이면 보고 대상입니다.", ["특정금융정보법 제4조의2"])
    assert out == []
    assert meta["error"] == "RuntimeError"


def test_provider_error_mid_stream_keeps_the_validated_sentence():
    llm = FakeStreamLLM(["현금 2,700만 원이면 보고 대상입니다. ", RuntimeError("timeout")])
    out, meta = _collect_stream(
        llm, "현금 2,700만 원이면 보고 대상입니다. 거래일부터 30일 이내에 보고하세요.",
        ["특정금융정보법 제4조의2"])
    assert out == ["현금 2,700만 원이면 보고 대상입니다."]
    assert meta["error"] == "RuntimeError"


def test_unavailable_llm_yields_nothing():
    llm = FakeStreamLLM(["ignored"], key="")
    out, meta = _collect_stream(llm, "초안", [])
    assert out == []
    assert meta == {}


def test_won_amount_parsing_handles_hangul_and_digits():
    assert parse_won_expr("2천칠백만") == 27_000_000
    assert parse_won_expr("2,700만") == 27_000_000
    assert parse_won_expr("1억2천만") == 120_000_000
    assert parse_won_expr("삼천오백만") == 35_000_000
    assert numeric_tokens("현금 등 2천칠백만 원으로 1거래일 기준 1천만 원 이상입니다.") == \
        numeric_tokens("현금 등 2,700만 원으로 1거래일 기준 1천만원 이상입니다.")


def test_api_key_is_read_from_a_mounted_secret_file(monkeypatch, tmp_path):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr(config_module, "SECRETS_DIR", tmp_path)
    (tmp_path / "GEMINI_API_KEY").write_text("file-key\n", encoding="utf-8")
    client = LLMClient(Settings(llm_enabled=True, llm_provider="gemini"))
    assert client.available is True
    assert client.api_key == "file-key"
    assert client.info()["streaming"] is True


def _run_session(agent, prompt="현금 구백만 원씩 세 번 나눠서 넣었어요", settings=HYBRID):
    sent = []
    events = []

    async def send(msg):
        sent.append(msg)

    async def on_event(ev):
        events.append(ev)

    session = CallSession("SIMhyb", send, agent, settings, Stats())
    session.on_event = on_event

    async def run():
        await session.on_setup({"sessionId": "SIMhyb", "customParameters": {}})
        await session.handle({"type": "prompt", "voicePrompt": prompt, "last": True})

    asyncio.run(run())
    return session, sent, events


def test_agent_builds_a_grounded_stream_and_keeps_the_deterministic_draft():
    llm = FakeStreamLLM([
        "말씀하신 이천칠백만 원 규모의 현금 거래 3건은 고액현금거래 보고 대상입니다. ",
        "거래일부터 30일 이내에 보고하세요. ",
        "근거는 특정금융정보법 제4조의2입니다.",
    ])
    agent = ComplianceAgent(HYBRID, llm=llm)
    state = CallState("CAhyb")
    turn = asyncio.run(agent.respond(state, "현금 구백만 원씩 세 번 나눠서 넣었어요"))
    assert turn.intent == "case"
    assert turn.stream is not None
    assert turn.stream_tail and "1번" in turn.stream_tail[0]
    # The deterministic answer is still there, unchanged, as the fallback.
    assert any("특정금융정보법 제4조의2" in s for s in turn.segments)
    # The model got the decided facts and the allowed citations — nothing else.
    async def take():
        return [s async for s in turn.stream]
    sentences = asyncio.run(take())
    assert sentences == [
        "말씀하신 이천칠백만 원 규모의 현금 거래 3건은 고액현금거래 보고 대상입니다.",
        "거래일부터 30일 이내에 보고하세요.",
        "근거는 특정금융정보법 제4조의2입니다.",
    ]
    assert llm.seen is not None
    system, user = llm.seen
    assert "허용된 조문" in user and "특정금융정보법 제4조의2" in user
    assert turn.stream_meta.get("model") == "gemini-2.5-flash"
    assert turn.stream_meta.get("sentences") == 3


def test_session_streams_llm_sentences_to_the_phone_frames():
    llm = FakeStreamLLM([
        "말씀하신 이천칠백만 원 규모의 현금 거래 3건은 고액현금거래 보고 대상입니다. ",
        "거래일부터 30일 이내에 보고하세요. ",
        "근거는 특정금융정보법 제4조의2입니다.",
    ])
    agent = ComplianceAgent(HYBRID, llm=llm)
    session, sent, events = _run_session(agent)

    texts = [m for m in sent if m.get("type") == "text"]
    assert len(texts) >= 4
    # Streaming: the model's first sentence is the first frame, before the menu.
    assert "이천칠백만 원" in texts[0]["token"]
    assert texts[0]["last"] is False
    # The deterministic DTMF menu closes the turn with last=true.
    assert "1번" in texts[-1]["token"] and texts[-1]["last"] is True
    assert all(t["last"] is False for t in texts[:-1])

    kinds = [e["kind"] for e in events]
    assert "llm" in kinds and "speech_delta" in kinds and "latency" in kinds and "speech" in kinds
    llm_event = next(e for e in events if e["kind"] == "llm")
    assert llm_event["streaming"] is True and llm_event["model"] == "gemini-2.5-flash"
    assert llm_event["llm_first_token_ms"] is not None

    speech = next(e for e in events if e["kind"] == "speech")
    assert speech["model_used"] is True and speech["mode"] == "hybrid"
    assert speech["first_token_ms"] is not None

    assert session.stats.model_turns == 1
    assert session.last_delivery["model_used"] is True
    assert session.last_delivery["mode"] == "hybrid"
    assert session.last_delivery["first_token_ms"] is not None
    assert session.last_delivery["model"] == "gemini-2.5-flash"
    assert session.last_delivery["sentences"] == 3


def test_llm_failure_falls_back_to_the_deterministic_answer():
    llm = FakeStreamLLM([RuntimeError("quota")])
    agent = ComplianceAgent(HYBRID, llm=llm)
    session, sent, events = _run_session(agent)
    spoken = "".join(m.get("token", "") for m in sent if m.get("type") == "text")
    assert "이천칠백만 원" in spoken
    assert "특정금융정보법 제4조의2" in spoken
    assert "1번" in spoken
    assert session.last_delivery["model_used"] is False
    assert session.last_delivery["mode"] == "rule"
    assert session.stats.model_turns == 0
    # The last frame still closes the turn.
    texts = [m for m in sent if m.get("type") == "text"]
    assert texts[-1]["last"] is True
    assert sum(1 for t in texts if t["last"]) == 1


def test_hallucinated_citation_never_reaches_the_caller():
    llm = FakeStreamLLM(["현금 2,700만 원이면 특정금융정보법 제9조에 따라 보고합니다. "])
    agent = ComplianceAgent(HYBRID, llm=llm)
    session, sent, events = _run_session(agent)
    spoken = "".join(m.get("token", "") for m in sent if m.get("type") == "text")
    assert "제9조" not in spoken
    assert "특정금융정보법 제4조의2" in spoken   # deterministic fallback
    assert session.last_delivery["mode"] == "rule"


def test_llm_disabled_never_builds_a_stream():
    agent = ComplianceAgent(Settings(llm_enabled=False, vertical_speech=False))
    turn = asyncio.run(agent.respond(CallState("CAoff"), "현금 구백만 원씩 세 번 나눠서 넣었어요"))
    assert turn.stream is None
    assert agent.llm.available is False
