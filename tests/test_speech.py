"""Korean money must reach the TTS engine as Hangul numerals.

The live call on 2026-12-16 read the CTR threshold ``1천만원`` back to the caller
as "10,000만원" and the amount ``2,700만 원`` as digits with a comma.  These
tests pin the speech-side formatting so that regression cannot come back.
"""

import pytest

from app.speech import close_sentence, normalize_for_speech, sino, sino_number, won_words


@pytest.mark.parametrize("n,expected", [
    (1, "일"),
    (10, "십"),
    (100, "백"),
    (1000, "천"),
    (1500, "천오백"),
    (9999, "구천구백구십구"),
])
def test_sino_small_numbers(n, expected):
    assert sino(n) == expected


@pytest.mark.parametrize("n,expected", [
    (0, "영"),
    (500, "오백"),
    (9_000, "구천"),
    (10_000, "만"),
    (10_000_000, "천만"),
    (27_000_000, "이천칠백만"),
    (35_000_000, "삼천오백만"),
    (100_000_000, "일억"),
    (120_000_000, "일억 이천만"),
    (1_234_567, "백이십삼만 사천오백육십칠"),
    (1_000_000_000, "십억"),
    (1_000_000_000_000, "일조"),
])
def test_sino_number(n, expected):
    assert sino_number(n) == expected


@pytest.mark.parametrize("n,expected", [
    (10_000_000, "천만 원"),
    (27_000_000, "이천칠백만 원"),
    (9_000_000, "구백만 원"),
    (120_000_000, "일억 이천만 원"),
    (500, "오백 원"),
])
def test_won_words(n, expected):
    assert won_words(n) == expected


@pytest.mark.parametrize("text,expected", [
    # the two live-line failures
    ("현금 등 1,000만 원으로 1거래일 기준 1천만원 이상입니다.",
     "현금 등 천만 원으로 1거래일 기준 천만원 이상입니다."),
    ("금액 2,700만 원, 3건, 현금", "금액 이천칠백만 원, 3건, 현금"),
    # a bare digit amount, the form the summary used to speak
    ("금액: 27,000,000원 (3건)", "금액: 이천칠백만원 (3건)"),
    # compound expressions
    ("현금 1억2천만원이 입금됐습니다", "현금 일억 이천만원이 입금됐습니다"),
    ("5천만원 범위에서 정합니다", "오천만원 범위에서 정합니다"),
    ("금 2억원이 빠져나갔습니다", "금 이억원이 빠져나갔습니다"),
])
def test_amounts_become_hangul(text, expected):
    assert normalize_for_speech(text) == expected


@pytest.mark.parametrize("text", [
    "근거는 특정금융정보법 제4조의2입니다.",
    "거래일부터 30일 이내에 CTR로 보고하세요.",
    "신원·실소유자 확인 대상입니다. 근거는 특정금융정보법 제5조의2입니다.",
    "요약을 들으시려면 1번, 실무자 연결은 2번, 통화 종료는 3번을 눌러 주세요.",
    "2026년 12월 16일 하루 동안의 거래입니다.",
])
def test_non_money_digits_are_left_alone(text):
    assert normalize_for_speech(text) == text


def test_english_is_untouched():
    """An English TTS reads 27,000,000 correctly; Hangul would derail it."""
    text = "With 27,000,000 won, the headline is: Cash Transaction Report (CTR) applies."
    assert normalize_for_speech(text) == text


def test_normalisation_is_idempotent():
    once = normalize_for_speech("금액 2,700만 원 / 현금 등 1,000만 원")
    assert normalize_for_speech(once) == once


def test_no_comma_digit_group_survives():
    import re

    text = "금액 2,700만 원, 현금 등 27,000,000원, 1,000만 원 기준"
    assert not re.search(r"\d,\d{3}", normalize_for_speech(text))


# --- the last line of an answer -------------------------------------------

def test_an_unfinished_line_gets_its_full_stop():
    assert close_sentence("지금까지 내용이 필요하시면") == "지금까지 내용이 필요하시면."


def test_a_trailing_comma_or_dash_is_closed():
    assert close_sentence("말씀하신 내용은 이렇습니다,") == "말씀하신 내용은 이렇습니다."
    assert close_sentence("자금 출처는 확인됐고 — ") == "자금 출처는 확인됐고."


def test_a_trailing_ellipsis_becomes_a_full_stop():
    assert close_sentence("그럼 이렇게 보시면 됩니다…") == "그럼 이렇게 보시면 됩니다."


def test_a_finished_sentence_is_left_alone():
    for line in ("이미 끝났습니다.", "정말요?", "알겠습니다!"):
        assert close_sentence(line) == line
