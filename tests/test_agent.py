import pytest

from app.agent import CallState, ComplianceAgent, is_english, won
from app.config import Settings
from app.llm import LLMClient


@pytest.fixture()
def agent():
    settings = Settings(llm_enabled=False)
    return ComplianceAgent(settings)


def state():
    return CallState(call_sid="CA-test")


@pytest.mark.asyncio
async def test_identity(agent):
    turn = await agent.respond(state(), "거기 누구세요?")
    assert turn.intent == "identity"
    assert "통화 감독관" in turn.text
    assert "45" in turn.text  # the knowledge scope is stated honestly


@pytest.mark.asyncio
async def test_law_question_is_grounded(agent):
    turn = await agent.respond(state(), "고액현금거래 보고 기한이 언제까지인가요?")
    assert turn.intent == "law_question"
    assert "특정금융정보법 제4조의2" in turn.citations
    assert "30일" in turn.text


@pytest.mark.asyncio
async def test_off_topic_abstains_without_inventing(agent):
    turn = await agent.respond(state(), "오늘 점심 뭐 먹을까요?")
    assert turn.intent == "unknown"
    assert "제4조" not in turn.text


@pytest.mark.asyncio
async def test_case_flow_fills_slots_then_judges(agent):
    s = state()
    first = await agent.respond(s, "현금으로 구백만 원씩 넣었어요")
    assert first.intent == "slot_fill"
    assert "여러 건" in first.text or "한 건" in first.text

    second = await agent.respond(s, "세 번이요")
    assert second.intent == "case"
    codes = [v["code"] for v in second.verdicts]
    assert "CTR" in codes
    assert "특정금융정보법 제4조의2" in second.citations
    assert second.summary and "근거" in second.summary
    assert "1번" in second.text  # DTMF menu offered


@pytest.mark.asyncio
async def test_case_is_decided_in_one_turn_when_complete(agent):
    turn = await agent.respond(state(), "현금으로 구백만 원씩 세 번 나눠서 넣었는데 어떻게 해야 하나요?")
    assert turn.intent == "case"
    assert turn.facts["effective_total"] == 27_000_000
    assert any(v["code"] == "CTR_SPLIT" for v in turn.verdicts)
    assert "요약" in turn.text


@pytest.mark.asyncio
async def test_citation_follow_up(agent):
    s = state()
    await agent.respond(s, "현금 2,700만 원이 하루에 들어왔습니다")
    turn = await agent.respond(s, "근거 조문이 뭐예요?")
    assert turn.intent == "citation"
    assert "특정금융정보법 제4조의2" in turn.citations
    assert "1천만원" in turn.text


@pytest.mark.asyncio
async def test_summary_and_handoff(agent):
    s = state()
    await agent.respond(s, "신규 계좌로 오천만 원이 들어왔다가 바로 빠져나갔어요")
    summary = await agent.respond(s, "요약해 줘")
    assert summary.intent == "summary"
    assert "준법 상담 요약" in summary.summary

    handoff = await agent.respond(s, "상담원 연결해 주세요")
    assert handoff.intent == "handoff"
    assert handoff.handoff["reason"] == "human_handoff"
    assert "오천" not in str(handoff.handoff)  # no case content in handoff data


@pytest.mark.asyncio
async def test_goodbye_closes_call(agent):
    turn = await agent.respond(state(), "감사합니다 수고하세요")
    assert turn.close is True


@pytest.mark.asyncio
async def test_english_caller_switches_language(agent):
    s = state()
    turn = await agent.respond(s, "Can you tell me the CTR reporting deadline?")
    assert turn.language is None  # set by session, not required every turn
    assert s.language == "en-US"
    assert "Article 4-2" in turn.text


def test_is_english_detection():
    assert is_english("hello, how are you today")
    assert not is_english("hello 네")
    assert not is_english("네")


def test_won_formatting():
    assert won(27_000_000) == "2,700만 원"
    assert won(120_000_000) == "1억 2,000만 원"


def test_llm_disabled_by_default():
    client = LLMClient(Settings())
    assert client.available is False


@pytest.mark.asyncio
async def test_privacy_question_answers_storage_not_an_article(agent):
    # The demo's 1:05 beat: "계좌번호 ... 이거 남나요?" must answer about retention,
    # not borrow an unrelated article (it used to quote the Travel Rule).
    turn = await agent.respond(state(), "계좌번호가 ***-***-******이고 이거 남나요?")
    assert turn.intent == "privacy"
    assert "녹음" in turn.text and "폐기" in turn.text
    assert not turn.citations


@pytest.mark.asyncio
async def test_privacy_question_never_blocks_a_case_verdict(agent):
    turn = await agent.respond(state(), "현금 2,700만 원인데 이거 저장되나요?")
    assert turn.intent == "case"
    assert any("CTR" in v["code"] for v in turn.verdicts)
