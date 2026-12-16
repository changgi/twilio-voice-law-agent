import pytest

from app.rules import (CTR_THRESHOLD, evaluate_text, extract_amounts, extract_facts,
                       extra_verdicts, is_reference_question, parse_korean_number)


@pytest.mark.parametrize("text,expected", [
    ("구백만 원", 9_000_000),
    ("9백만원", 9_000_000),
    ("2,700만 원", 27_000_000),
    ("1억2천만원", 120_000_000),
    ("일억 이천만원", 120_000_000),
    ("삼천오백만원", 35_000_000),
    ("500만원", 5_000_000),
    ("현금 3억", 300_000_000),
])
def test_amount_parsing(text, expected):
    assert extract_amounts(text) == [expected]


def test_korean_number_parser():
    assert parse_korean_number("구백") == 900
    assert parse_korean_number("삼천오백") == 3500
    assert parse_korean_number("12,000") == 12000


def test_split_cash_case_hits_ctr_and_structuring():
    facts, verdicts = evaluate_text("현금으로 구백만 원씩 세 번 나눠서 넣었어요")
    assert facts.count == 3
    assert facts.cash is True
    assert facts.effective_total == 27_000_000
    codes = [v.code for v in verdicts]
    assert codes[0] == "CTR"
    assert "CTR_SPLIT" in codes
    ctr = verdicts[0]
    assert "특정금융정보법 제4조의2" in ctr.citations
    assert "30일" in ctr.action


def test_below_threshold_gives_guidance_not_report():
    facts, verdicts = evaluate_text("고객이 현금 500만원을 냈어요")
    assert verdicts[0].code == "BELOW_THRESHOLD"
    assert verdicts[0].level == "guidance"


def test_nominee_account_triggers_str():
    facts, verdicts = evaluate_text("신규 계좌로 오천만 원이 들어왔다가 바로 빠져나갔어요 대포통장 같아요")
    codes = [v.code for v in verdicts]
    assert "STR" in codes
    str_v = next(v for v in verdicts if v.code == "STR")
    assert "특정금융정보법 제4조" in str_v.citations


def test_virtual_asset_and_foreign_rules():
    _, v1 = evaluate_text("가상자산 거래소에서 이상거래가 보입니다")
    assert any(x.code == "VASP_MONITOR" for x in v1)
    assert any("가상자산이용자보호법 제12조" in x.citations for x in v1)

    _, v2 = evaluate_text("해외송금을 쪼개서 보냈어요 1억2천만원")
    assert any(x.code == "FX_REPORT" for x in v2)


def test_fraud_and_terror_read_the_wording():
    fraud = extra_verdicts("보이스피싱 피해 계좌인 것 같아요")
    assert fraud[0].code == "PAYMENT_SUSPENSION"
    assert "통신사기피해환급법 제4조" in fraud[0].citations
    terror = extra_verdicts("제한대상자 명단에 있는 사람과 거래했습니다")
    assert terror[0].code == "TERROR_LIMIT"


def test_every_citation_exists_in_the_database():
    from app.retrieval import get_index

    index = get_index()
    samples = [
        "현금 2,700만원이 하루에 들어왔습니다",
        "신규 계좌로 오천만 원 대포통장",
        "1억2천만원 해외송금을 쪼개서",
        "가상자산 거래소 이상거래",
        "고객이 500만원 현금",
    ]
    for text in samples:
        _, verdicts = evaluate_text(text)
        for v in verdicts + extra_verdicts(text):
            for citation in v.citations:
                assert index.get(citation) is not None, citation


def test_channel_detection():
    facts = extract_facts("ATM에서 현금 100만원씩 여러 번 넣었어요")
    assert "atm" in facts.channels
    assert facts.cash
    assert facts.split_hint


# --- second live call: "코인을 현금화해서 해외 계좌로" ---------------------

def test_cashing_out_a_coin_is_not_a_cash_transaction():
    facts = extract_facts("어제 가상자산 거래소에서 천이백만 원어치 코인을 현금화해서 해외 계좌로 보냈는데")
    assert facts.amounts == [12_000_000]
    assert facts.cashout is True
    assert facts.cash is False                  # 현금화 != 현금 지급·영수
    assert {"vasp", "foreign"} <= facts.channels


def test_cash_words_still_count_when_cash_really_moved():
    facts = extract_facts("코인을 현금화해서 받은 현금 천이백만 원을 창구에서 찾았어요")
    assert facts.cash is True
    assert facts.cashout is True


def test_threshold_question_amount_is_a_reference_not_a_payment():
    facts = extract_facts("그럼 천만 원 기준은 어떻게 되나요?")
    assert facts.amounts == []
    assert facts.reference_amounts == [10_000_000]


def test_a_transaction_reporting_the_threshold_keeps_its_amount():
    facts = extract_facts("현금 천만 원 넣었는데 보고 기준이 어떻게 되나요?")
    assert facts.amounts == [10_000_000]
    assert facts.reference_amounts == []


# --- third live call: the recognizer cut the question off ------------------

@pytest.mark.parametrize("fragment", [
    "그럼 천만 원 기준은",          # what the third call actually delivered
    "천만 원 기준",
    "1000만 원 기준은",
    "천만 원 한도는",
    "그럼 천만 원 기준이",
])
def test_a_cut_off_threshold_question_is_still_a_reference(fragment):
    facts = extract_facts(fragment)
    assert is_reference_question(fragment) is True
    assert facts.amounts == []                    # 1,200 + 1,000 이 아니어야 한다
    assert facts.reference_amounts == [10_000_000]


def test_a_cut_off_question_drops_the_figure_even_when_it_is_not_a_statute_value():
    facts = extract_facts("그럼 이천만 원 기준은")
    assert facts.amounts == []
    assert facts.reference_amounts == [20_000_000]


def test_a_clarification_about_the_threshold_keeps_the_case_amount_alone():
    # "천만 원 기준은 제가 말씀드린 금액은 천이백만 원 하나뿐입니다"
    facts = extract_facts("천만 원 기준은 제가 말씀드린 금액은 천이백만 원 하나뿐입니다")
    assert facts.reference_amounts == [10_000_000]
    assert facts.amounts == [12_000_000]          # 기준 금액은 거래 금액이 아니다


def test_a_cut_off_sentence_that_reports_a_transaction_keeps_its_amount():
    facts = extract_facts("현금 천만 원 넣었는데 기준은")
    assert facts.amounts == [10_000_000]
    assert facts.reference_amounts == []


def test_virtual_asset_cashout_to_abroad_takes_the_cross_border_duties():
    _, verdicts = evaluate_text(
        "가상자산 거래소에서 천이백만 원어치 코인을 현금화해서 해외 계좌로 보냈는데")
    codes = [v.code for v in verdicts]
    assert "CTR" not in codes                   # the bug the caller heard
    assert "STR" in codes
    assert "VASP_MONITOR" in codes
    assert "TRAVEL_RULE" in codes
    assert "FX_REPORT" in codes
    assert codes.index("STR") == 0              # the reportable duty is led with
    travel = next(v for v in verdicts if v.code == "TRAVEL_RULE")
    assert "특정금융정보법 제5조의3" in travel.citations


def test_cash_split_takes_ctr_not_the_virtual_asset_rules():
    _, verdicts = evaluate_text("현금으로 구백만 원씩 세 번 나눠서 넣었어요")
    codes = [v.code for v in verdicts]
    assert codes[0] == "CTR"
    assert "VASP_MONITOR" not in codes and "TRAVEL_RULE" not in codes
