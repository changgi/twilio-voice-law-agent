from app.privacy import PrivacyLedger, find_leaks, mask


def test_rrn_is_masked():
    m = mask("주민번호 900101-1234567로 조회했어요")
    assert "900101" not in m.text and "1234567" not in m.text
    assert "rrn" in m.kinds()
    assert m.text.count("*") >= 13


def test_account_number_is_masked():
    m = mask("계좌번호 110-123-456789로 900만원이 들어왔습니다")
    assert "110-123" not in m.text
    assert "456789" not in m.text
    assert "account" in m.kinds()
    assert "900" in m.text  # the amount is not personal data and must survive


def test_phone_card_email_name_address():
    text = ("연락처 010-1234-5678, 카드 4111-1111-1111-1111, 메일 a.b@example.com, "
            "김철수 씨가 왔고 주소는 서울특별시 강남구 테헤란로 123입니다")
    m = mask(text)
    for leaked in ["5678", "4111", "a.b@", "김철수", "테헤란로 123"]:
        assert leaked not in m.text, leaked
    kinds = set(m.kinds())
    assert {"phone", "card", "email", "name", "address"} <= kinds


def test_amounts_and_dates_survive_masking():
    text = "2026년 12월 16일 하루에 현금 2,700만원이 세 번 나뉘어 들어왔습니다"
    m = mask(text)
    assert m.text == text
    assert m.clean


def test_bare_13_digits_resolved_as_rrn_or_account():
    rrn = mask("9001011234567")
    assert rrn.kinds() == ["rrn"]
    account = mask("1234567890123")  # month 67 → cannot be an RRN
    assert account.kinds() == ["account"]


def test_spoken_notice_lists_kinds():
    notice = mask("계좌 110-123-456789").spoken_notice()
    assert "계좌번호" in notice and "가렸" in notice


def test_leak_detection_for_outbound_speech():
    assert find_leaks("판단 결과는 고액현금거래 보고 대상입니다") == []
    assert find_leaks("계좌 110-123-456789 확인했습니다")


def test_ledger_counts_without_storing_text():
    ledger = PrivacyLedger()
    ledger.record_raw("계좌 110-123-456789")
    ledger.record(mask("계좌 110-123-456789"))
    scrubbed, blocked = ledger.scrub_outbound("번호 010-1234-5678 입니다")
    assert blocked == 1 and "5678" not in scrubbed
    data = ledger.as_dict()
    assert data["raw_chars_stored"] == 0
    assert data["by_kind"]["account"] == 1
    assert data["outbound_leaks_blocked"] == 1
