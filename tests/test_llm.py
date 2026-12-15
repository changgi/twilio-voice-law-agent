"""The model may only rephrase. These tests pin that guarantee."""

import pytest

from app.config import Settings
from app.llm import LLMClient, PolishResult, split_sentences, _allowed_citations


class StubClient(LLMClient):
    def __init__(self, reply, settings=None):
        super().__init__(settings or Settings(llm_enabled=True, llm_provider="anthropic"))
        self.reply = reply

    @property
    def api_key(self):
        return "test-key"

    async def _call(self, system, user):
        return self.reply


@pytest.mark.asyncio
async def test_grounded_rephrasing_is_accepted():
    client = StubClient("현금 2,700만 원이면 고액현금거래 보고 대상입니다. 30일 이내에 보고하시면 됩니다.")
    result = await client.polish("금액 2,700만원", "draft", ["특정금융정보법 제4조의2"])
    assert result.used_model is True
    assert "30일" in result.text


@pytest.mark.asyncio
async def test_invented_citation_is_rejected():
    client = StubClient("특정금융정보법 제9조에 따라 보고하시면 됩니다.")
    result = await client.polish("금액 2,700만원", "draft", ["특정금융정보법 제4조의2"])
    assert result.used_model is False
    assert result.rejected_reason == "ungrounded_citation"
    assert result.text == "draft"


@pytest.mark.asyncio
async def test_provider_failure_falls_back_to_template():
    class Boom(StubClient):
        async def _call(self, system, user):
            raise RuntimeError("quota")

    client = Boom("")
    result = await client.polish("x", "draft", [])
    assert result.used_model is False
    assert result.text == "draft"


def test_no_key_means_no_model_call():
    client = LLMClient(Settings(llm_enabled=True, llm_provider="openai"))
    assert client.available is False


def test_allowed_citation_matching_ignores_spacing():
    assert _allowed_citations("특정금융정보법 제4조의2", ["특정금융정보법 제4조의2"])
    assert not _allowed_citations("특정금융정보법 제4조", ["특정금융정보법 제4조의2"])


def test_sentence_split_keeps_chunks_short():
    text = ("현금 2,700만 원이면 고액현금거래 보고 대상입니다. "
            "1거래일 기준 1천만 원 이상이면 30일 이내에 보고하시면 됩니다. "
            "근거는 특정금융정보법 제4조의2입니다.")
    chunks = split_sentences(text)
    assert len(chunks) >= 3
    assert all(len(c) <= 80 for c in chunks)
