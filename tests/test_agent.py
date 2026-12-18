import pytest

from app.agent import CallState, ComplianceAgent, is_english, won
from app.config import Settings
from app.llm import LLMClient
from app.speech import normalize_for_speech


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
    assert turn.language == "en-US"  # the session sends this to the TTS/STT
    assert s.language == "en-US"
    assert "Article 4-2" in turn.text

    # Korean back in switches the line back (it used to stay English).
    back = await agent.respond(s, "감사합니다")
    assert back.language == "ko-KR"
    assert s.language == "ko-KR"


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


# --- second live call: the answer must be a consultation, not fragments -----

def _spoken(turn):
    return " ".join(normalize_for_speech(s) for s in turn.segments)


@pytest.mark.asyncio
async def test_virtual_asset_remittance_gets_a_full_consultation(agent):
    turn = await agent.respond(
        state(), "어제 가상자산 거래소에서 천이백만 원어치 코인을 현금화해서 해외 계좌로 보냈는데, "
                 "이것도 특금법 보고 대상인가요?")
    assert turn.intent == "case"
    text = _spoken(turn)
    # The caller used to hear only "현금이라면 두 가지가 걸립니다".
    assert len(text) >= 400
    assert text.count(".") >= 6
    # conclusion → ground → action, all present in one flow
    assert text.startswith("말씀하신 천이백만 원")
    assert "의심거래보고" in text
    assert "특정금융정보법 제4조" in text
    assert "제5조의3" in text and "외국환거래법 제16조" in text
    assert "준법감시인 승인" in text                      # 실무 조치
    assert "고액현금거래보고 대상은 아닙니다" in text         # CTR 혼동 방지
    assert not any(v["code"] == "CTR" for v in turn.verdicts)
    assert "1번" in text                                  # DTMF menu still there


@pytest.mark.asyncio
async def test_threshold_follow_up_does_not_double_count_the_amount(agent):
    s = state()
    first = await agent.respond(
        s, "어제 가상자산 거래소에서 천이백만 원어치 코인을 현금화해서 해외 계좌로 보냈는데, "
           "이것도 특금법 보고 대상인가요?")
    assert first.facts["effective_total"] == 12_000_000

    second = await agent.respond(s, "그럼 천만 원 기준은 어떻게 되나요?")
    assert second.intent == "reference"
    assert second.facts["effective_total"] == 12_000_000   # 1,200 + 1,000 이 아니어야 한다
    assert s.facts.amounts == [12_000_000]
    text = _spoken(second)
    assert "천이백만 원" in text
    assert "이천이백" not in text and "2,200" not in text
    # the thresholds themselves are answered, with their articles
    assert "30일" in text and "제4조의2" in text
    assert "제5조의3" in text and "제5조의2" in text


@pytest.mark.asyncio
async def test_threshold_question_without_a_case_still_answers_thresholds(agent):
    turn = await agent.respond(state(), "천만 원 기준이 어떻게 되나요?")
    assert turn.intent == "reference"
    assert "천만 원" in _spoken(turn)
    assert "실제로 오간 금액" in _spoken(turn)


# --- third live call: "그럼 천만 원 기준은" arrived cut off -----------------

@pytest.mark.asyncio
async def test_a_cut_off_threshold_question_does_not_become_a_second_case(agent):
    """demo-call-3: 1,200만 원 + 기준 질문의 1,000만 원 = 2,200만 원으로 오합산."""
    s = state()
    first = await agent.respond(s, "어제 거래소에서 천이백만 원어치 코인을 현금화해")
    assert first.facts["effective_total"] == 12_000_000

    second = await agent.respond(s, "그럼 천만 원 기준은")
    assert second.intent == "reference"
    assert s.facts.amounts == [12_000_000]
    assert s.facts.effective_total == 12_000_000
    text = _spoken(second)
    assert "천이백만 원" in text
    assert "이천이백" not in text and "2,200" not in text
    # 기준 4종(CTR·STR·전신송금·고객확인)을 조문과 함께 안내한다
    assert "제4조의2" in text and "30일" in text
    assert "제4조" in text and "금액 기준이 없습니다" in text
    assert "제5조의3" in text and "제5조의2" in text
    assert "기준 금액은 거래 금액에 더하지 않고" in text


@pytest.mark.asyncio
async def test_a_threshold_clarification_keeps_the_one_amount(agent):
    s = state()
    await agent.respond(s, "어제 거래소에서 천이백만 원어치 코인을 현금화해")
    turn = await agent.respond(
        s, "천만 원 기준은 제가 말씀드린 금액은 천이백만 원 하나뿐입니다")
    assert turn.intent == "reference"
    assert s.facts.amounts == [12_000_000]
    text = _spoken(turn)
    assert "천이백만 원" in text and "이천이백" not in text
    assert "제4조의2" in text and "제5조의2" in text


@pytest.mark.asyncio
async def test_acknowledgement_keeps_the_line_instead_of_abstaining(agent):
    # "네, 듣고 있어요" used to fall through to the off-topic abstention.
    s = state()
    await agent.respond(s, "현금으로 구백만 원씩 세 번 나눠서 넣었어요")
    turn = await agent.respond(s, "네, 듣고 있어요")
    assert turn.intent == "ack"
    assert "죄송" not in turn.text
    assert "1번" in turn.text


@pytest.mark.asyncio
async def test_summary_reads_channel_keys_in_korean(agent):
    s = state()
    await agent.respond(s, "가상자산 거래소에서 천이백만 원어치 코인을 현금화해서 해외 계좌로 보냈어요")
    text = _spoken(agent._summary_turn(s))
    assert "가상자산" in text and "해외송금" in text
    assert "vasp" not in text and "foreign" not in text


@pytest.mark.asyncio
async def test_case_answer_is_written_as_a_speaker_says_it(agent):
    turn = await agent.respond(state(), "현금으로 구백만 원씩 세 번 나눠서 넣었어요")
    text = _spoken(turn)
    assert "이천칠백만 원" in text
    assert "3건은" in text and "건 건" not in text
    assert "—" not in text


# --- the closing line: a person does not say it the same way twice --------

@pytest.mark.asyncio
async def test_the_closing_menu_changes_between_turns(agent):
    s = state()
    last_lines = []
    for line in ("현금으로 구백만 원씩 세 번 나눠서 넣었어요",
                 "네, 알겠습니다",
                 "그럼 천만 원 기준은",
                 "어제 거래소에서 천이백만 원어치 코인을 현금화해"):
        turn = await agent.respond(s, line)
        last_lines.append(turn.segments[-1].strip())
    assert len(set(last_lines)) >= 3            # not one scripted sentence
    for line in last_lines:
        assert "1번" in line
        assert line.endswith(("입니다.", "주세요.", "됩니다.", "번호입니다.")), line


@pytest.mark.asyncio
async def test_the_follow_up_ask_changes_with_the_case(agent):
    s = state()
    await agent.respond(s, "현금으로 구백만 원씩 세 번 나눠서 넣었어요")
    first = (await agent.respond(s, "현금으로 이천만 원을 창구에서 넣었어요")).segments
    second = (await agent.respond(s, "현금으로 삼천만 원을 창구에서 넣었어요")).segments
    tail_first = [x for x in first if x.endswith("주세요.") or x.endswith("됩니다.")]
    tail_second = [x for x in second if x.endswith("주세요.") or x.endswith("됩니다.")]
    assert tail_first != tail_second


@pytest.mark.asyncio
async def test_every_turn_ends_on_a_finished_sentence(agent):
    s = state()
    script = ["현금으로 구백만 원씩 세 번 나눠서 넣었어요",
              "그럼 천만 원 기준은",
              "네, 알겠습니다",
              "계좌번호가 110-123-456789인데 이거 남나요?",
              "오늘 점심 뭐 먹을까요?",
              "요약해 줘",
              "감사합니다 수고하세요"]
    for line in script:
        turn = await agent.respond(s, line)
        spoken = _spoken(turn).strip()
        assert spoken, line
        assert spoken[-1] in ".!?", (line, spoken[-40:])
        assert not spoken.endswith(","), line
