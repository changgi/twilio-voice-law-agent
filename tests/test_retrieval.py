import pytest

from app.retrieval import LegalIndex, get_index, tokenize


@pytest.fixture(scope="module")
def index():
    return get_index()


def test_knowledge_base_shape(index):
    assert len(index.articles) == 45
    assert len({a.statute_id for a in index.articles}) == 7


@pytest.mark.parametrize("question,expected", [
    ("현금으로 구백만 원씩 세 번 나눠서 넣었는데 보고해야 하나요?", "특정금융정보법 제4조의2"),
    ("고액현금거래 보고 기한이 언제까지인가요?", "특정금융정보법 제4조의2"),
    ("의심거래보고는 금액 기준이 있나요?", "특정금융정보법 제4조"),
    ("고객확인은 1회성 거래도 해야 하나요?", "특정금융정보법 제5조의2"),
    ("보이스피싱 피해 계좌 지급정지는 어떻게 신청해요?", "통신사기피해환급법 제4조"),
    ("가상자산 거래소 이상거래 감시 의무가 뭐예요?", "가상자산이용자보호법 제12조"),
    ("가상자산 전신송금 정보 제공 의무가 있나요?", "특정금융정보법 제5조의3"),
    ("What is the CTR reporting deadline?", "특정금융정보법 제4조의2"),
    ("Do I need an STR for a suspicious transaction?", "특정금융정보법 제4조"),
])
def test_top_hit_is_the_right_article(index, question, expected):
    hits = index.search(question, k=1)
    assert hits and hits[0].article.citation == expected


def test_explicit_citation_lookup(index):
    hits = index.search("특정금융정보법 제5조의3이 뭐야", k=1)
    assert hits[0].article.citation == "특정금융정보법 제5조의3"


@pytest.mark.parametrize("question", [
    "오늘 점심 뭐 먹을까요?",
    "서울 날씨 어때요?",
    "파이썬으로 정렬하는 방법 알려줘",
])
def test_off_topic_abstains(index, question):
    assert index.best(question, threshold=12.0) is None


def test_tokenizer_keeps_hangul_ngrams():
    tokens = tokenize("고액현금거래")
    assert "고액" in tokens and "현금" in tokens and "거래" in tokens


def test_no_threshold_means_no_article(index):
    assert LegalIndex().best("", threshold=0.0) is None
