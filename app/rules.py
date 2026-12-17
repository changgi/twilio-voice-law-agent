"""Deterministic first-pass AML/CFT judgment.

The call is a spoken case description ("구백만 원씩 세 번 나눠서 넣었어요").
This module turns that into structured facts and applies fixed rules whose
thresholds come from the statutes themselves.  **No model is involved here** —
a regulator-adjacent answer has to be reproducible, so the arithmetic is code
and the model, when enabled, only phrases the result.

Thresholds used (from 특정금융정보법, 시행령 values noted where the statute
delegates them):

* CTR  — 현금 등 1천만원 이상, 동일 금융회사·동일인·1거래일, 30일 이내 보고
* CTR  — 보고 회피 목적의 분할이 의심되면 그 사실도 보고 (제4조의2)
* STR  — 금액 기준 없음, "합당한 근거"가 있으면 지체 없이 보고 (제4조)
* CDD  — 계좌 신규개설, 또는 대통령령이 정한 금액 이상의 일회성 거래 (제5조의2)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Set

# ---------------------------------------------------------------------------
# Korean amount parsing
# ---------------------------------------------------------------------------

# CTR — "현금 등 1천만원 이상" (법 제4조의2가 5천만원 범위에서 대통령령에 위임, 현행 시행령 값)
CTR_THRESHOLD = 10_000_000
# Travel Rule — 전신송금 정보 제공은 "500만원 범위에서 대통령령으로 정하는 금액" 이상
TRAVEL_RULE_MIN = 1_000_000

_KO_DIGITS = {"일": 1, "이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "칠": 7, "팔": 8, "구": 9}
_KO_UNITS = {"십": 10, "백": 100, "천": 1000}
_UNIT_MULT = [("억", 100_000_000), ("천만", 10_000_000), ("백만", 1_000_000),
              ("십만", 100_000), ("만", 10_000), ("천", 1_000), ("백", 100)]
_AMOUNT_RE = re.compile(
    r"(?P<num>\d[\d,]*|[일이삼사오육칠팔구십백천]+)(?P<unit>억|천만|백만|십만|만|천|백|원)"
)
_KO_NUM_CHARS = set("일이삼사오육칠팔구십백천")


def parse_korean_number(token: str) -> Optional[int]:
    """'구백' -> 900, '삼천오백' -> 3500, '12' -> 12."""
    token = token.replace(",", "").strip()
    if not token:
        return None
    if token.isdigit():
        return int(token)
    total, current = 0, 0
    for ch in token:
        if ch in _KO_DIGITS:
            current = _KO_DIGITS[ch]
        elif ch in _KO_UNITS:
            total += (current or 1) * _KO_UNITS[ch]
            current = 0
        else:
            return None
    return total + current


@dataclass
class Amount:
    value: int
    span: tuple
    unit: str = "원"

    def scaled(self) -> int:
        return self.value


_EN_AMOUNT = re.compile(
    r"(?P<num>\d[\d,]*(?:\.\d+)?)\s*(?P<scale>million|thousand|billion)?\s*(?:won|krw)\b"
    r"|(?P<num2>\d[\d,]*(?:\.\d+)?)\s*(?P<scale2>million|thousand|billion)\b",
    re.IGNORECASE,
)
_EN_SCALE = {"thousand": 1_000, "million": 1_000_000, "billion": 1_000_000_000}


def _extract_en_amounts(text: str) -> List[int]:
    out: List[int] = []
    for m in _EN_AMOUNT.finditer(text):
        num = m.group("num") or m.group("num2")
        scale = (m.group("scale") or m.group("scale2") or "").lower()
        try:
            value = float(num.replace(",", ""))
        except ValueError:
            continue
        out.append(int(value * _EN_SCALE.get(scale, 1)))
    return out


def extract_amounts(text: str) -> List[int]:
    """Every money amount in the utterance, in won.

    Adjacent matches that belong to one compound expression are merged
    ("1억2천만원" = 120,000,000); separate amounts stay separate.
    """
    compact = re.sub(r"\s+", "", text)
    amounts: List[Amount] = []
    for m in _AMOUNT_RE.finditer(compact):
        num_token, unit = m.group("num"), m.group("unit")
        base = parse_korean_number(num_token)
        if base is None:
            continue
        if unit == "원":
            value = base
        else:
            mult = dict(_UNIT_MULT)[unit]
            value = base * mult
        amounts.append(Amount(value, m.span(), unit))
    if not amounts:
        return []
    merged: List[int] = []
    current = amounts[0]
    for amt in amounts[1:]:
        sub_units = {"천만", "백만", "십만", "만"}
        if (amt.span[0] == current.span[1] and current.unit == "억"
                and amt.unit in sub_units):
            current = Amount(current.value + amt.value,
                             (current.span[0], amt.span[1]), amt.unit)
        else:
            merged.append(current.value)
            current = amt
    merged.append(current.value)
    return [v for v in merged if v > 0]


# ---------------------------------------------------------------------------
# Facts
# ---------------------------------------------------------------------------

CHANNEL_WORDS = {
    "atm": ("atm", "현금자동", "자동화기기", "무인", "cd기"),
    "counter": ("창구", "지점", "대면"),
    "mobile": ("모바일", "폰뱅킹", "앱", "스마트폰"),
    "internet": ("인터넷뱅킹", "온라인뱅킹", "웹"),
    "openbanking": ("오픈뱅킹", "간편송금", "토스", "카카오페이"),
    "virtual_account": ("가상계좌", "가상 계좌"),
    "vasp": ("가상자산", "가상화폐", "코인", "거래소", "지갑", "usdt", "비트코인",
             "crypto", "virtual asset", "exchange"),
    "foreign": ("해외송금", "외환", "달러", "위안", "환치기", "해외", "외국",
                "foreign", "overseas", "remittance", "usd"),
}

SUSPICION_WORDS = ("불법", "도박", "보이스피싱", "사기", "마약", "탈세", "대포",
                   "명의대여", "명의 대여", "빌려", "차명", "조직", "총책", "수상",
                   "suspicious", "fraud", "laundering", "illicit", "scam")

COUNT_WORDS = ("여러번", "여러 번", "수차례", "여러계좌", "여러 계좌", "나눠", "나누어",
               "쪼개", "분할", "반복", "여러차례", "split", "divided", "in parts",
               "several times")
PERIOD_WORDS = ("하루", "당일", "오늘", "같은날", "같은 날", "한날", "한 날", "하루동안",
                "same day", "one day", "today")
NEW_WORDS = ("신규", "새로", "새 계좌", "신설", "만든 지", "개설한 지",
             "new account", "newly opened")
DORMANT_WORDS = ("휴면", "오래 안 쓰", "장기 미사용", "잠자던", "dormant", "unused")
THIRD_PARTY_WORDS = ("타인", "다른 사람", "가족이 아닌", "지인이 아닌", "명의가 다",
                     "대리", "대신", "제3자", "third party", "someone else", "on behalf")

# "현금화", "현금으로 바꿔" is the settlement of a virtual-asset sale, not a
# cash transaction: the money moves through an account.  A caller who says
# "코인을 현금화해서" must not be told the CTR duty applies (that is what made
# the second live call answer wrongly).
_CASHOUT_RE = re.compile(
    r"현금화|현금으로\s*(?:바꾸|교환|환전)|코인을\s*팔|매도해서|매도한"
)

_COUNT_DIGIT = re.compile(r"(\d+)\s*(?:번|회|건|차례)")
_KO_COUNT = {"한": 1, "두": 2, "세": 3, "네": 4, "다섯": 5, "여섯": 6, "일곱": 7,
             "여덟": 8, "아홉": 9, "열": 10}


@dataclass
class Facts:
    amounts: List[int] = field(default_factory=list)
    count: Optional[int] = None      # how many transactions the caller mentioned
    same_day: bool = False
    cash: bool = False
    channels: Set[str] = field(default_factory=set)
    suspicion: bool = False
    third_party: bool = False
    new_account: bool = False
    dormant_account: bool = False
    split_hint: bool = False
    cashout: bool = False           # 가상자산을 현금화한 거래 (현금 거래가 아님)
    reference_amounts: List[int] = field(default_factory=list)  # 제도 기준 금액 문의

    @property
    def total(self) -> int:
        return sum(self.amounts)

    @property
    def largest(self) -> int:
        return max(self.amounts) if self.amounts else 0

    @property
    def effective_total(self) -> int:
        """If a per-transaction amount is repeated N times, use amount x N."""
        if self.count and self.count > 1 and len(self.amounts) == 1:
            return self.amounts[0] * self.count
        return self.total

    def as_dict(self) -> Dict[str, object]:
        return {
            "amounts": self.amounts,
            "count": self.count,
            "same_day": self.same_day,
            "cash": self.cash,
            "channels": sorted(self.channels),
            "suspicion": self.suspicion,
            "third_party": self.third_party,
            "new_account": self.new_account,
            "dormant_account": self.dormant_account,
            "split_hint": self.split_hint,
            "cashout": self.cashout,
            "reference_amounts": self.reference_amounts,
            "effective_total": self.effective_total,
        }

    def describe(self) -> str:
        bits: List[str] = []
        if self.amounts:
            bits.append(f"금액 {won_text(self.effective_total)}")
        if self.count:
            bits.append(f"{self.count}건")
        if self.cash:
            bits.append("현금")
        if self.cashout:
            bits.append("가상자산 현금화")
        if "foreign" in self.channels:
            bits.append("해외송금")
        if self.split_hint:
            bits.append("분할 정황")
        if self.third_party:
            bits.append("타인 명의")
        if self.new_account:
            bits.append("신규 계좌")
        return ", ".join(bits)


# A question about the *rule's* threshold — "천만 원 기준은 어떻게 되나요?" —
# mentions an amount that is not part of the transaction.  Adding it to the
# running total is how 1,200 + 1,000 became 2,200 on the second live call.
_REFERENCE_Q = ("기준", "한도", "임계", "최소금액", "최소 금액", "얼마부터", "얼마 이상",
                "얼마이상", "금액기준", "금액 기준", "threshold", "minimum amount")
_QUESTION_MARKERS = ("어떻게", "얼마", "뭐", "무엇", "어느", "되나요", "인가요", "있나요",
                     "일까요", "까요", "?", "how", "what", "which")
# A sentence the recognizer cut off ends on the very word that names the rule
# ("그럼 천만 원 기준은").  On the third live call exactly that fragment was
# delivered as a whole turn, so the 1천만 원 threshold was read as a second
# payment and the case became 2,200만 원 instead of 1,200만 원.
_THRESHOLD_TAIL = re.compile(
    r"(?:기준|한도|임계값?|최소금액)\s*(?:은|는|이|가|도|요|에는|이라도|까지)?\s*[.?!,~…]*$"
)


def ends_with_threshold_word(text: str) -> bool:
    """The utterance stops on "기준/한도" — a question the recognizer cut short."""
    return bool(_THRESHOLD_TAIL.search(re.sub(r"\s+", "", text.lower())))


# Figures the rules themselves are written around.  Quoted alone in a cut-off
# utterance ("그럼 천만 원 기") they are the rule's threshold, not a payment — the
# fourth live call heard that fragment and answered "이천이백만 원" because the
# recognizer cut the word "기준" after its first syllable.
_STATUTORY_THRESHOLDS = (1_000_000, 5_000_000, 10_000_000, 20_000_000, 50_000_000, 100_000_000)
_TOPIC_NOUNS = ("현금", "코인", "계좌", "이체", "송금", "거래소", "가상자산", "수표", "입금",
                "출금", "매도", "매수", "cash", "account")


def is_bare_threshold_fragment(text: str) -> bool:
    """A short, cut-off utterance whose only figure is a statutory threshold.

    "그럼 천만 원 기" / "천만 원" / "기준은 천만 원" arrive as whole turns when
    the caller is cut short.  They carry no channel, no transaction verb and no
    topic noun, so they cannot be a report of money moving; treating the figure
    as a second payment is what doubled the case amount on two live calls.
    """
    flat = re.sub(r"\s+", "", text or "")
    if not flat or len(flat) > 24:
        return False
    if _states_a_transaction(text):
        return False
    if any(noun in flat.lower() for noun in _TOPIC_NOUNS):
        return False
    amounts = extract_amounts(text)
    return len(amounts) == 1 and amounts[0] in _STATUTORY_THRESHOLDS


def is_reference_question(text: str) -> bool:
    """True when the caller is asking about a reporting threshold itself.

    Three shapes reach the same answer: a finished question
    ("천만 원 기준은 어떻게 되나요?"), a fragment the recognizer cut before any
    verb ("그럼 천만 원 기준은"), and a clarification about the threshold
    ("천만 원 기준은, 제가 말씀드린 금액은 천이백만 원 하나뿐입니다").  None of
    them reports a payment, so none of their figures belong to the case.
    """
    flat = re.sub(r"\s+", "", text.lower())
    asked = any(w.replace(" ", "") in flat for w in _REFERENCE_Q)
    if not asked:
        return False
    if any(w.replace(" ", "") in flat for w in _QUESTION_MARKERS):
        return True
    if ends_with_threshold_word(text):
        return True
    # No question marker and no cut-off: still a threshold inquiry when the
    # sentence reports no transaction of its own.  A sentence that does report
    # one ("현금 천만 원 넣었는데 기준이 어떻게…") keeps its amount.
    return not _states_a_transaction(text)


_REPORT_VERB = ("보냈", "보내", "넣었", "넣으", "입금했", "입금하", "출금했", "출금하",
                "이체했", "이체하", "받았", "받으", "송금했", "송금하", "썼", "결제했", "결제하",
                "거래했", "거래하", "인데", "이었", "였", "매도했", "매수했",
                "sent", "deposited", "transferred", "paid")


def _states_a_transaction(text: str) -> bool:
    """The sentence reports its own transaction rather than asking about a rule."""
    flat = re.sub(r"\s+", "", text.lower())
    return any(w.replace(" ", "") in flat for w in _REPORT_VERB)


def extract_facts(text: str) -> Facts:
    cashout = bool(_CASHOUT_RE.search(text))
    scan = _CASHOUT_RE.sub(" ", text) if cashout else text
    compact = re.sub(r"\s+", "", scan.lower())
    facts = Facts(amounts=extract_amounts(text), cashout=cashout)
    if not facts.amounts:
        facts.amounts = _extract_en_amounts(text)

    m = _COUNT_DIGIT.search(text)
    if m:
        facts.count = int(m.group(1))
    else:
        for word, value in _KO_COUNT.items():
            if f"{word}번" in compact or f"{word}회" in compact:
                facts.count = value
                break
    if facts.count is None:
        en_count = re.search(r"\b(two|three|four|five|six|seven|eight|nine|ten|several)\s+"
                             r"(?:times|transactions|deposits)\b", text, re.IGNORECASE)
        if en_count:
            word = en_count.group(1).lower()
            facts.count = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
                           "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                           "several": 3}.get(word)

    if any(w in compact for w in ("현금", "지폐", "수표", "cash")):
        facts.cash = True
    for key, words in CHANNEL_WORDS.items():
        if any(w.replace(" ", "") in compact for w in words):
            facts.channels.add(key)
    if "atm" in facts.channels or "counter" in facts.channels:
        facts.cash = facts.cash or ("counter" in facts.channels and "현금" in compact)

    facts.same_day = any(w.replace(" ", "") in compact for w in PERIOD_WORDS)
    facts.suspicion = any(w.replace(" ", "") in compact for w in SUSPICION_WORDS)
    facts.new_account = any(w.replace(" ", "") in compact for w in NEW_WORDS)
    facts.dormant_account = any(w.replace(" ", "") in compact for w in DORMANT_WORDS)
    facts.third_party = any(w.replace(" ", "") in compact for w in THIRD_PARTY_WORDS)
    facts.split_hint = any(w.replace(" ", "") in compact for w in COUNT_WORDS)

    # A threshold quoted inside a question about the rule is a reference, not a
    # payment: "그럼 천만 원 기준은 어떻게 되나요?" must not add 1,000만 원 to the
    # 1,200만 원 already on the table.  A sentence that reports its own
    # transaction ("현금 천만 원 넣었는데 기준이 어떻게…") keeps its amount.
    if is_reference_question(text) and facts.amounts and not _states_a_transaction(text):
        thresholds = {CTR_THRESHOLD, TRAVEL_RULE_MIN}
        refs = [a for a in facts.amounts if a in thresholds]
        if not refs and ends_with_threshold_word(text):
            # "그럼 이천만 원 기준은" — cut off before any verb, so whatever
            # figure was quoted belongs to the question, not to the case.
            refs = list(facts.amounts)
        if refs:
            facts.reference_amounts = refs
            facts.amounts = [a for a in facts.amounts if a not in refs]
    return facts


# ---------------------------------------------------------------------------
# Rules
# ---------------------------------------------------------------------------

LARGE_STR_AMOUNT = 50_000_000       # 내부 검토 기준 (법령상 금액 기준 없음)


def won_text(n: int) -> str:
    """Amount as a Korean speaker says it (2,700만 원 / 1억 2,000만 원)."""
    if n >= 100_000_000:
        eok, rest = divmod(n, 100_000_000)
        man = rest // 10_000
        return f"{eok}억" + (f" {man:,}만" if man else "") + " 원"
    if n >= 10_000:
        return f"{n // 10_000:,}만 원"
    return f"{n:,}원"


@dataclass
class Verdict:
    code: str
    label: str
    level: str                  # report | review | guidance
    citations: Sequence[str]
    basis: str
    action: str

    def as_dict(self) -> Dict[str, object]:
        return {
            "code": self.code, "label": self.label, "level": self.level,
            "citations": list(self.citations), "basis": self.basis, "action": self.action,
        }


_LABEL_ORDER = {"report": 0, "review": 1, "guidance": 2}
# Within a level the caller should hear the money-reporting duty first, then the
# virtual-asset and cross-border duties, then customer due diligence.
_CODE_ORDER = {"CTR": 0, "CTR_SPLIT": 1, "PAYMENT_SUSPENSION": 0, "TERROR_LIMIT": 1,
               "STR": 2, "VASP_MONITOR": 3, "TRAVEL_RULE": 4, "FX_REPORT": 5,
               "EDD": 6, "CDD": 7, "BELOW_THRESHOLD": 9}


def evaluate(facts: Facts) -> List[Verdict]:
    """Apply the rule set and return verdicts, most urgent first."""
    out: List[Verdict] = []
    total = facts.effective_total
    repeated = bool(facts.count and facts.count >= 2)

    # 1) CTR — cash at or above the delegated threshold in one business day
    if facts.cash and total >= CTR_THRESHOLD:
        out.append(Verdict(
            code="CTR",
            label="고액현금거래 보고(CTR) 대상",
            level="report",
            citations=["특정금융정보법 제4조의2"],
            basis=f"현금 등 {won_text(total)}으로 1거래일 기준 1천만원 이상입니다.",
            action="거래일부터 30일 이내에 CTR로 보고하세요.",
        ))

    # 2) CTR — structuring: splitting to avoid reporting is itself reportable
    if facts.split_hint and (facts.count or 0) >= 2 and total >= CTR_THRESHOLD:
        out.append(Verdict(
            code="CTR_SPLIT",
            label="보고 회피 목적의 분할 의심",
            level="report",
            citations=["특정금융정보법 제4조의2"],
            basis="금액을 나눠 보고 기준을 피하려는 정황이 있으면 분할 사실 자체를 보고해야 합니다.",
            action="CTR 보고 시 분할 정황을 함께 기재하고, STR 검토도 병행하세요.",
        ))

    # 3) STR — no amount threshold; needs a "reasonable ground"
    cashout_abroad = (facts.cashout and "vasp" in facts.channels
                      and ("foreign" in facts.channels or total >= LARGE_STR_AMOUNT))
    str_trigger = (
        facts.suspicion
        or (facts.third_party and total >= LARGE_STR_AMOUNT)
        or (facts.new_account and total >= LARGE_STR_AMOUNT)
        or (facts.dormant_account and total >= LARGE_STR_AMOUNT)
        or (facts.split_hint and facts.suspicion)
        or cashout_abroad
    )
    if str_trigger:
        if cashout_abroad and not facts.suspicion:
            basis = ("가상자산을 현금화해 해외로 빼내는 구조는 자금 출처와 수취인 확인이 어려워 "
                     "전형적인 의심 유형으로 봅니다. 금액 기준 없이 합당한 근거가 있으면 지체 없이 보고합니다.")
        else:
            basis = "금액 기준 없이 '합당한 근거'가 있으면 지체 없이 보고해야 합니다."
        out.append(Verdict(
            code="STR",
            label="의심거래보고(STR) 검토 대상",
            level="report",
            citations=["특정금융정보법 제4조"],
            basis=basis,
            action="의심 근거를 문장으로 정리해 STR 초안을 만들고 준법감시인 승인을 받으세요.",
        ))

    # 4) CDD — new account or a large one-off transaction
    if facts.new_account or total >= CTR_THRESHOLD:
        if facts.cashout:
            basis = ("1천만 원 이상 일회성 거래라서 신원과 실소유자 확인 대상이고, "
                     "가상자산 매도대금이라면 자금원천 증빙도 함께 확인해야 합니다.")
        else:
            basis = "계좌 신규개설 또는 1천만원 이상 일회성 거래는 신원·실소유자 확인 대상입니다."
        out.append(Verdict(
            code="CDD",
            label="고객확인(CDD) 이행 확인",
            level="review",
            citations=["특정금융정보법 제5조의2"],
            basis=basis,
            action="신원·실소유자 확인 기록이 있는지 확인하고, 없으면 거래 전 확인하세요.",
        ))

    # 5) EDD — third party / high risk
    if facts.third_party or facts.suspicion:
        out.append(Verdict(
            code="EDD",
            label="강화된 고객확인(EDD) 필요",
            level="review",
            citations=["특정금융정보법 제5조의2"],
            basis="실소유자 의심·고위험 사유가 있으면 거래목적과 자금원천까지 확인해야 합니다.",
            action="거래목적·자금원천 확인 후, 확인이 불가능하면 거래를 거절·종료하고 STR을 검토하세요.",
        ))

    # 6) Virtual assets
    if "vasp" in facts.channels:
        if facts.cashout:
            basis = ("가상자산을 현금화한 거래는 거래소의 이상거래 감시와 자금세탁 감시 두 축에서 봐야 하고, "
                     "불공정거래 혐의가 의심되면 금융위·금감원에 지체 없이 통보해야 합니다.")
        else:
            basis = "가상자산사업자는 이상거래를 상시 감시하고, 불공정거래 혐의가 의심되면 금융위·금감원에 통보해야 합니다."
        out.append(Verdict(
            code="VASP_MONITOR",
            label="가상자산 이상거래 감시·통보 의무",
            level="review",
            citations=["가상자산이용자보호법 제12조", "특정금융정보법 제7조"],
            basis=basis,
            action="시장감시(이상거래)와 자금세탁 감시(STR)를 함께 기록하고 통보 절차를 확인하세요.",
        ))

    # 7) Travel Rule — sender/recipient information on a wire transfer
    if total >= TRAVEL_RULE_MIN and ("foreign" in facts.channels or
                                     ("vasp" in facts.channels and facts.cashout)):
        out.append(Verdict(
            code="TRAVEL_RULE",
            label="전신송금 정보 제공(Travel Rule) 확인",
            level="review",
            citations=["특정금융정보법 제5조의3"],
            basis="500만원 범위에서 대통령령이 정한 금액 이상을 전신송금하면 송금인·수취인의 성명과 계좌번호를 수취 금융회사에 제공해야 합니다.",
            action="해외 계좌로 넘어가는 구간에서 정보 제공 대상인지, 송금인·수취인 정보가 실제와 같은지 확인하세요.",
        ))

    # 8) Foreign exchange (telecom-fraud and terror rules read the wording
    #    directly — see extra_verdicts()).
    if "foreign" in facts.channels:
        if facts.cashout:
            basis = ("가상자산을 현금화한 자금이 거래 당사자가 아닌 제3자에게 가거나 "
                     "외국환업무취급기관을 통하지 않고 나가면 사전 신고 대상이 될 수 있습니다.")
        else:
            basis = "제3자 지급·수령이나 상계, 기한 초과 결제는 사전 신고 대상이 될 수 있습니다."
        out.append(Verdict(
            code="FX_REPORT",
            label="외국환거래 신고·확인 의무",
            level="review",
            citations=["외국환거래법 제16조", "외국환거래법 제8조", "외국환거래법 제10조"],
            basis=basis,
            action="지급 방법이 신고 대상인지 확인하고, 수취인이 실제 거래 상대인지와 무등록 외국환업무 여부를 점검하세요.",
        ))

    out.sort(key=lambda v: (_LABEL_ORDER.get(v.level, 9), _CODE_ORDER.get(v.code, 8)))
    if not out and total > 0:
        out.append(Verdict(
            code="BELOW_THRESHOLD",
            label="보고 기준 미달",
            level="guidance",
            citations=["특정금융정보법 제4조"],
            basis=f"현금성 {won_text(total)}은 CTR 기준(1천만원) 미달이지만, STR은 금액 기준이 없습니다.",
            action="거래 정황에 불법재산 의심 근거가 있으면 금액과 무관하게 STR을 검토하세요.",
        ))
    return out


def evaluate_text(text: str) -> tuple[Facts, List[Verdict]]:
    facts = extract_facts(text)
    return facts, evaluate(facts)


# Some rules need the literal utterance (not just channel keys).
FRAUD_WORDS = ("보이스피싱", "사기이용계좌", "사기 이용", "전기통신금융사기", "피해계좌", "피해 계좌")
TERROR_WORDS = ("테러", "제한대상자", "제한 대상자", "공중협박")


def extra_verdicts(text: str) -> List[Verdict]:
    """Rules that read the caller's wording directly."""
    out: List[Verdict] = []
    if any(w in text for w in FRAUD_WORDS):
        out.append(Verdict(
            code="PAYMENT_SUSPENSION",
            label="사기이용계좌 지급정지 대상 검토",
            level="report",
            citations=["통신사기피해환급법 제4조", "통신사기피해환급법 제2조의5"],
            basis="사기이용계좌로 의심되면 지급정지 조치를 하고 피해 구제 절차를 안내해야 합니다.",
            action="지급정지 신청과 피해자 안내를 즉시 진행하고, 명의인 제한도 검토하세요.",
        ))
    if any(w in text for w in TERROR_WORDS):
        out.append(Verdict(
            code="TERROR_LIMIT",
            label="금융거래제한대상자 거래 금지",
            level="report",
            citations=["테러자금금지법 제5조", "테러자금금지법 제4조"],
            basis="금융위 허가 없이 제한대상자와 거래할 수 없고, 알게 되면 지체 없이 신고해야 합니다.",
            action="거래를 중단하고 관할 수사기관 신고 절차를 확인하세요.",
        ))
    return out
