"""The agent brain: intent, slot filling, grounded answers, verdict speech.

Deterministic by design.  Every sentence the caller hears is either a template
filled from the rule engine / article index, or a model's rephrasing of exactly
that content.  Nothing here invents a legal fact, and nothing here touches
personal data — the session hands over already-masked text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence

from . import rules
from .config import AgentProfile, Settings
from .llm import (FOLLOWUP_DEADLINE, FOLLOWUP_HOW, FOLLOWUP_MEANING, FOLLOWUP_PENALTY,
                  FOLLOWUP_WHERE, LLMClient)
from .retrieval import Hit, LegalIndex, get_index
from .speech import won_words

# ---------------------------------------------------------------------------
# Language helpers
# ---------------------------------------------------------------------------

STATUTE_EN = {
    "특정금융정보법": "the Specific Financial Information Act",
    "테러자금금지법": "the Act on Prohibition against Financing of Terrorism",
    "범죄수익은닉규제법": "the Act on Regulation of Criminal Proceeds",
    "가상자산이용자보호법": "the Act on Protection of Virtual Asset Users",
    "통신사기피해환급법": "the Special Act on Refund of Telecommunication Fraud",
    "전자금융거래법": "the Electronic Financial Transactions Act",
    "외국환거래법": "the Foreign Exchange Transactions Act",
}

CHANNEL_KO = {
    "atm": "ATM", "counter": "창구", "mobile": "모바일", "internet": "인터넷뱅킹",
    "openbanking": "간편송금", "virtual_account": "가상계좌", "vasp": "가상자산",
    "foreign": "해외송금",
}

VERDICT_EN = {
    "CTR": ("Cash Transaction Report (CTR) applies",
            "Cash of KRW 10 million or more for one customer in one business day must be reported within 30 days.",
            "File the CTR within 30 days of the transaction date."),
    "CTR_SPLIT": ("Splitting the amount is itself reportable",
                  "If the split looks designed to stay under the reporting threshold, that fact must be reported too.",
                  "Add the structuring detail to the CTR and review it for an STR."),
    "STR": ("This looks like a Suspicious Transaction Report (STR) case",
            "There is no minimum amount for an STR; a reasonable ground is enough and the report is due without delay.",
            "Draft the STR with the ground you just described and get compliance sign-off."),
    "CDD": ("Customer due diligence must be completed",
            "A new account, or a one-off transaction above the delegated threshold, requires identity and beneficial-owner checks.",
            "Check whether the CDD record exists before the transaction proceeds."),
    "EDD": ("Enhanced due diligence is needed",
            "Where the beneficial owner is doubtful or risk is high, the purpose and source of funds must be verified.",
            "Verify purpose and source; if that fails, decline the transaction and review an STR."),
    "VASP_MONITOR": ("Virtual-asset abnormal-trading duties apply",
                     "A virtual-asset business must monitor abnormal trades and notify the regulator of unfair-trading suspicions.",
                     "Record both market surveillance and AML monitoring, then follow the notification step."),
    "FX_REPORT": ("Foreign-exchange reporting may apply",
                  "Third-party payment or offsetting can require prior reporting under the Foreign Exchange Transactions Act.",
                  "Check whether the payment method is reportable before sending."),
    "PAYMENT_SUSPENSION": ("Payment suspension for a fraud account",
                           "A suspected fraud-used account must be suspended and the victim guided to the refund process.",
                           "Start the suspension request and brief the victim now."),
    "TERROR_LIMIT": ("Transactions with a designated person are prohibited",
                     "Dealing with a restricted person without approval is prohibited and must be reported immediately.",
                     "Stop the transaction and follow the reporting procedure."),
    "BELOW_THRESHOLD": ("Below the cash-reporting threshold",
                        "This amount is under the CTR threshold, but an STR has no amount threshold.",
                        "Report if you have a reasonable ground of illicit funds, whatever the amount."),
}

EN_FALLBACK = ("I can help with suspicious-transaction judgement and reporting duties "
               "under seven Korean financial statutes. Could you describe the transaction?")

# One-line bridges to the U.S. regime a FinCEN-literate judge already knows.
# They are explanation only — the threshold and the article always come from
# the Korean rule engine.
US_COMPARE = {
    "CTR": ("For comparison, the U.S. FinCEN CTR starts at 10,000 dollars in cash, "
            "while Korea's CTR threshold is 10 million won, about 7,000 dollars."),
    "STR": ("A Korean STR is the counterpart of a U.S. SAR: no minimum amount, "
            "filed when there is a reasonable ground."),
    "CDD": ("Korean CDD mirrors U.S. KYC: identity and beneficial-owner checks."),
    "EDD": ("EDD mirrors U.S. enhanced due diligence: verify purpose and source of funds."),
}
US_COMPARE_BRIEF = (
    "How this compares with the U.S.: a FinCEN CTR is 10,000 dollars in cash, while "
    "Korea's CTR is 10 million won, about 7,000 dollars. A Korean STR works like a U.S. "
    "SAR: no threshold, filed on reasonable suspicion. CDD mirrors KYC, and EDD mirrors "
    "enhanced due diligence."
)

TERM_GLOSSARY_EN = {
    "CTR": ("CTR is the Cash Transaction Report, Korea's large cash reporting duty: cash of "
            "KRW 10 million or more for one customer in one business day, filed within 30 days. "
            "It is Korea's counterpart of the U.S. FinCEN CTR at 10,000 dollars."),
    "STR": ("STR is the Suspicious Transaction Report, Korea's counterpart of a U.S. SAR. "
            "There is no minimum amount — a reasonable ground to suspect illicit funds is enough, "
            "and it is filed without delay."),
    "CDD": ("CDD is Customer Due Diligence, the Korean counterpart of U.S. KYC: identity and "
            "beneficial-owner checks for a new account or a large one-off transaction."),
    "EDD": ("EDD is Enhanced Due Diligence: when the beneficial owner is doubtful or risk is "
            "high, verify the purpose and source of funds."),
    "TRAVEL": ("The Travel Rule requires sender and recipient names and account numbers to be "
               "passed to the receiving institution for wire transfers above the delegated amount."),
}
TERM_GLOSSARY_KO = {
    "CTR": ("CTR은 고액현금거래 보고입니다. 같은 고객, 1거래일 기준 현금 등 1천만 원 이상이면 "
            "대상이고 거래일부터 30일 이내에 보고합니다. 미국 FinCEN의 CTR이 현금 1만 달러가 "
            "기준인 것과 대응합니다."),
    "STR": ("STR은 의심거래보고입니다. 금액 기준이 없고, 불법재산이라는 합당한 근거가 있으면 "
            "지체 없이 보고합니다. 미국의 SAR에 대응합니다."),
    "CDD": ("CDD는 고객확인 의무입니다. 계좌를 새로 열거나 1천만 원 이상 일회성 거래를 할 때 "
            "신원과 실소유자를 확인합니다. 미국의 KYC에 대응합니다."),
    "EDD": ("EDD는 강화된 고객확인입니다. 실소유자 의심이나 고위험 사유가 있으면 "
            "거래목적과 자금원천까지 확인합니다."),
    "TRAVEL": ("전신송금 정보 제공, 이른바 트래블룰은 500만 원 범위에서 대통령령이 정한 금액 "
               "이상의 전신송금 때 송금인과 수취인의 성명·계좌번호를 수취 금융회사에 "
               "제공하는 의무입니다."),
}
_TERM_PATTERNS = (
    ("CTR", ("ctr", "cash transaction report", "고액현금거래")),
    ("STR", ("str", "suspicious transaction report", "의심거래보고")),
    ("CDD", ("cdd", "customer due diligence", "고객확인")),
    ("EDD", ("edd", "enhanced due diligence", "강화된 고객확인")),
    ("TRAVEL", ("travel rule", "트래블룰", "전신송금")),
)

# Short English glosses for the articles a judge is most likely to ask about.
# The Korean text stays the source of truth; these are one-line paraphrases.
ARTICLE_EN_GLOSS = {
    "특정금융정보법 제4조": (
        "It requires an STR without delay whenever there is a reasonable ground to suspect "
        "illicit property or money laundering; there is no minimum amount."),
    "특정금융정보법 제4조의2": (
        "Cash of KRW 10 million or more to one customer in one business day must be reported "
        "within 30 days, and splitting an amount to avoid reporting is itself reportable."),
    "특정금융정보법 제5조의2": (
        "A new account or a one-off transaction above the delegated threshold requires "
        "identity and beneficial-owner checks, with enhanced checks in high-risk cases."),
    "특정금융정보법 제5조의3": (
        "Transfers above the delegated threshold require sender and recipient names and "
        "account numbers to go to the receiving institution (the Travel Rule)."),
    "특정금융정보법 제7조": (
        "A virtual-asset business must register with the FIU before operating; unregistered "
        "operation is a criminal offence."),
    "가상자산이용자보호법 제12조": (
        "Virtual-asset market operators must monitor abnormal trades and notify the FSC/FSS "
        "of unfair-trading suspicions."),
    "통신사기피해환급법 제4조": (
        "Accounts suspected of being used for telecom fraud must be suspended, and victims "
        "are guided through the refund procedure."),
    "테러자금금지법 제5조": (
        "No dealing with a restricted person without approval, and knowledge of terrorist "
        "financing must be reported to the authorities without delay."),
    "외국환거래법 제16조": (
        "Offsetting, late settlement, and third-party payment or receipt require prior "
        "reporting."),
    "전자금융거래법 제6조": (
        "Access media must be issued after identity checks, and lending or transferring them "
        "(the borrowed-account crime) is prohibited."),
}

INTRO_KO = (
    "저는 통화 감독관입니다. 금융회사 준법감시 담당자를 위해 "
    "의심거래보고, 고액현금거래보고, 고객확인 의무를 통화로 안내합니다. "
    "근거는 7개 법령 45개 조문에서만 인용하고, 개인정보는 통화 중에 자동으로 가립니다."
)
INTRO_EN = (
    "I am the Voice AML Desk. I help compliance officers decide whether a transaction "
    "must be reported under Korean AML law, and I cite the exact article. "
    "Personal data is masked during the call and never stored."
)


def is_english(text: str) -> bool:
    hangul = len(re.findall(r"[가-힣]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return latin >= 8 and hangul == 0


def citation_en(citation: str) -> str:
    m = re.match(r"(.+?)\s*제(\d+)조(?:의(\d+))?", citation)
    if not m:
        return citation
    act, art, sub = m.group(1), m.group(2), m.group(3)
    name = STATUTE_EN.get(act, act)
    return f"{name}, Article {art}" + (f"-{sub}" if sub else "")


def won(n: int) -> str:
    if n >= 100_000_000:
        eok, rest = divmod(n, 100_000_000)
        man = rest // 10_000
        return f"{eok}억" + (f" {man:,}만" if man else "") + " 원"
    if n >= 10_000:
        return f"{n // 10_000:,}만 원"
    return f"{n:,}원"


# ---------------------------------------------------------------------------
# Turn result
# ---------------------------------------------------------------------------

@dataclass
class Turn:
    segments: List[str]
    intent: str
    citations: List[str] = field(default_factory=list)
    verdicts: List[Dict[str, object]] = field(default_factory=list)
    facts: Dict[str, object] = field(default_factory=dict)
    summary: Optional[str] = None
    language: Optional[str] = None          # set when the session language changes
    handoff: Optional[Dict[str, object]] = None
    close: bool = False
    needs: List[str] = field(default_factory=list)
    model_used: bool = False
    notice: str = ""
    # Hybrid streaming: when the LLM layer is active, ``stream`` is an async
    # iterator of validated sentences from the model and ``stream_tail`` holds
    # the deterministic segments (the DTMF menu) that follow it.  ``segments``
    # always keeps the full deterministic answer as the fallback.
    stream: Optional[object] = None
    stream_meta: Dict[str, object] = field(default_factory=dict)
    stream_tail: List[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(self.segments)


# ---------------------------------------------------------------------------
# Call state
# ---------------------------------------------------------------------------

@dataclass
class CallState:
    call_sid: str
    language: str = "ko-KR"
    turns: int = 0
    facts: rules.Facts = field(default_factory=rules.Facts)
    verdicts: List[rules.Verdict] = field(default_factory=list)
    citations: List[str] = field(default_factory=list)
    last_citation: Optional[str] = None
    last_topic: Optional[str] = None
    offered_summary: bool = False
    summary_requested: bool = False
    asked: List[str] = field(default_factory=list)
    history_masked: List[str] = field(default_factory=list)
    # True while a test recording is on the line (demo packages only); the
    # privacy answer must match what the greeting announced.
    recording: bool = False

    def remember(self, masked_text: str) -> None:
        if masked_text:
            self.history_masked.append(masked_text[:200])
            del self.history_masked[:-6]


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------

_HUMAN = ("상담원", "실무자", "사람 연결", "사람과", "담당자 연결", "연결해", "human", "agent")
_SUMMARY = ("요약", "정리해", "정리해줘", "문자로", "남겨", "기록으로", "summary", "recap")
_IDENTITY = ("누구", "누구세요", "뭐 하는", "소개", "정체", "who are you", "what do you do")
_CITATION_Q = ("근거", "조문", "법 조항", "어느 법", "몇 조", "citation", "article", "which law")
_END = ("끊을", "끊어", "끊겠", "끊고", "끊자", "그만", "종료", "수고", "감사합니다", "이만",
        "안녕히", "bye", "hang up", "goodbye")
# "의도적 마찰": the caller is about to move the money and is looking for
# permission.  The agent's job at that moment is to stop, not to persuade — the
# final judgement belongs to a person (see _hold_turn).
_HOLD = ("그냥 진행", "그냥 보내", "그냥 하", "그냥 처리", "그대로 진행", "그대로 보내",
         "그래도 되", "그래도 괜찮", "이대로 해도", "이대로 되", "보내도 되", "진행해도 되",
         "모르겠", "어떡하", "어떻게 할", "어떻게 해야 할지", "판단이 안", "확신이",
         "should i just", "is it ok to proceed", "not sure")
_PRIVACY = ("남나요", "남나", "남는", "남습니까", "남기나", "저장되", "저장하", "저장돼",
            "녹음", "녹취", "기록되", "기록에 남", "privacy", "stored", "store", "recording",
            "recorded", "keep my")
_YES = ("네", "예", "응", "맞아", "맞습니다", "그래", "좋아", "해줘", "yes", "yeah", "sure", "ok")
# A short stand-alone yes ("네", "예, 들려주세요").  Substring matching let
# "CTR이 뭐예요?" or "처벌은 뭐예요?" count as "예" and answered them with the
# call summary.
_YES_BARE = ("네", "네네", "예", "예예", "응", "맞아", "맞아요", "맞습니다", "그래", "좋아",
             "해줘", "yes", "yeah", "sure", "ok", "okay")
_NO = ("아니", "아뇨", "아니요", "괜찮", "됐어", "no", "nope")
# "네, 듣고 있어요" is the caller keeping the line open, not a request for the
# summary — on the second live call it came back as an abstention.
_ACK = ("듣고", "알겠", "알았", "그렇군", "그렇습", "네네", "예예", "이해", "오케이", "okay",
        "got it", "i see")


# ---------------------------------------------------------------------------
# Closings
# ---------------------------------------------------------------------------
# A caller who hears the same sentence at the end of every answer hears a
# machine.  The content stays the same — what can be done next — but a person
# on the phone says it a little differently each time, and on the third live
# call the identical menu after every turn was the most machine-like part of
# the conversation.  The variants rotate with the turn counter, so one call
# never repeats a closing twice in a row.
_MENU_KO = (
    "요약을 들으시려면 1번, 실무자 연결은 2번, 통화 종료는 3번입니다.",
    "지금까지 내용이 필요하시면 1번, 사람 연결은 2번, 끊으시려면 3번을 눌러 주세요.",
    "요약은 1번, 준법감시 담당자 연결은 2번, 통화 종료는 3번으로 하시면 됩니다.",
    "1번을 누르면 정리해 드리고, 2번은 실무자 연결, 3번은 통화를 마치는 번호입니다.",
)
_MENU_KO_LONG = (
    "요약을 들으시려면 1번, 실무자 연결은 2번, 통화 종료는 3번을 눌러 주세요.",
    "지금까지 내용이 필요하시면 1번을, 사람과 이야기하시려면 2번을, 끊으시려면 3번을 눌러 주세요.",
    "요약은 1번, 준법감시 담당자 연결은 2번, 통화 종료는 3번을 눌러 주시면 됩니다.",
    "1번으로 요약을 들으시고, 2번으로 실무자와 연결되시고, 3번으로 통화를 마치실 수 있습니다.",
)
_MENU_KO_NO_SUMMARY = (
    "실무자 연결은 2번, 통화 종료는 3번입니다.",
    "사람과 이야기하시려면 2번, 끊으시려면 3번을 눌러 주세요.",
)
_MENU_EN = (
    "Press 1 for a summary, 2 for a compliance officer, 3 to end.",
    "One gives you the summary, two brings a compliance officer, three ends the call.",
    "Press 1 to hear this as a summary, 2 for a person, 3 to hang up.",
    "One for the summary, two for a colleague, three to end the call.",
)

_FOLLOWUP_KO = (
    "수취인이나 자금 출처에서 더 걸리는 부분이 있으면 말씀해 주세요.",
    "거래 상대나 자금 출처에서 더 확인하실 부분이 있으면 이어서 말씀해 주세요.",
    "자금이 어디서 왔는지, 받는 사람이 누구인지에서 걸리는 점이 있으면 지금 말씀해 주셔도 됩니다.",
    "이 건에서 더 짚어볼 부분이 있으면 편하게 말씀해 주세요.",
)
_FOLLOWUP_EN = (
    "If anything about the recipient or the source of funds worries you, tell me.",
    "Tell me if where the money came from or where it is going is unclear.",
)

_SUMMARY_INTRO_KO = (
    "지금까지 내용을 정리해 드립니다.",
    "말씀하신 내용을 요약해 드리겠습니다.",
    "그럼 지금까지 들은 대로 정리해 드릴게요.",
)
_SUMMARY_INTRO_EN = (
    "Here is the summary.",
    "Let me summarise what you have told me.",
)

_GOODBYE_KO = (
    ("감사합니다. 이 통화 내용은 저장하지 않았습니다.", "좋은 하루 되세요."),
    ("고맙습니다. 말씀하신 내용은 어디에도 남기지 않았습니다.", "필요하실 때 다시 걸어 주세요."),
    ("감사합니다. 남겨 둔 개인정보는 없습니다.", "조심히 마무리하시고, 또 궁금한 점이 있으면 연락 주세요."),
)
_GOODBYE_EN = (
    ("Thank you. This call was not recorded, and no personal data was stored.", "Goodbye."),
    ("Thanks for calling. Nothing you said was kept.", "Feel free to call again."),
)


def _rotating(pool, state: "CallState") -> str:
    """Pick a variant from the turn so one call does not repeat a closing."""
    index = max(0, state.turns - 1) % len(pool)
    return pool[index]


class ComplianceAgent:
    def __init__(self, settings: Settings, index: Optional[LegalIndex] = None,
                 llm: Optional[LLMClient] = None, profile: Optional[AgentProfile] = None) -> None:
        self.settings = settings
        self.index = index or get_index()
        self.llm = llm or LLMClient(settings)
        self.profile = profile or AgentProfile()

    # -- public ---------------------------------------------------------
    async def respond(self, state: CallState, masked_text: str) -> Turn:
        state.turns += 1
        text = (masked_text or "").strip()
        state.remember(text)

        # The call language follows the caller: English in -> English out, and
        # Korean back in switches the line back (it used to stay English for
        # the rest of the call after a single English sentence).
        previous_language = state.language
        base_language = self.settings.language or "ko-KR"
        if text:
            hangul = bool(re.search(r"[가-힣]", text))
            if is_english(text) and not hangul:
                state.language = "en-US"
            elif hangul:
                state.language = base_language
        turn = await self._route(state, text)
        if state.language != previous_language:
            turn.language = state.language
        return turn

    async def _route(self, state: CallState, text: str) -> Turn:
        lang = state.language

        if self._is(text, _END):
            return self._goodbye(state)
        if self._is(text, _HUMAN):
            return self._handoff(state)
        if self._is(text, _SUMMARY) and state.verdicts:
            return self._summary_turn(state)
        if self._is(text, _IDENTITY):
            return Turn([INTRO_EN if lang.startswith("en") else INTRO_KO], intent="identity")
        if self._is(text, _CITATION_Q):
            return self._citation_answer(state)

        facts, turn_verdicts = rules.evaluate_text(text)
        extra = rules.extra_verdicts(text)
        # A question about the rule's own threshold answers the thresholds and
        # leaves the case amount alone.  That has to hold for the finished
        # question, for a clarification that only restates the amount already on
        # the table ("천만 원 기준은, 제가 말씀드린 금액은 천이백만 원
        # 하나뿐입니다") and for the fragment the recognizer cuts short ("그럼
        # 천만 원 기준은") — on the third live call that fragment was answered as
        # a new case and turned 1,200만 원 into 2,200만 원.
        new_information = bool(
            any(a not in state.facts.amounts for a in facts.amounts)
            or facts.count is not None or facts.cash or facts.channels
            or facts.split_hint or facts.suspicion or facts.new_account)
        # "잘 모르겠어요. 그냥 진행해도 되나요?" often arrives in the same breath
        # as the transaction, so the verdicts on the table and the ones this turn
        # just produced both count.
        reportable = [v for v in list(state.verdicts) + list(turn_verdicts) if v.level == "report"]
        if self._is(text, _HOLD) and reportable:
            if not state.verdicts:
                state.verdicts = turn_verdicts
                state.citations = list(dict.fromkeys(c for v in turn_verdicts for c in v.citations))
            return self._hold_turn(state)

        if rules.is_bare_threshold_fragment(text):
            # The only figure is a statutory threshold: explain the thresholds
            # and add nothing to the case (not even as a restatement).
            return self._reference_answer(state, rules.Facts())
        if rules.is_reference_question(text) and not new_information:
            return self._reference_answer(state, facts)
        continuation = bool(state.facts.amounts) and (
            facts.count is not None or facts.cash or bool(facts.channels))
        case_like = bool(facts.amounts or facts.channels or facts.split_hint
                         or facts.suspicion or facts.new_account or continuation)
        if case_like:
            return await self._case_turn(state, text, extra)

        if self._is(text, _PRIVACY):
            return self._privacy_answer(state)

        if self._is(text, _ACK) and len(re.sub(r"\s+", "", text)) <= 20:
            return self._ack_turn(state)

        bare = re.sub(r"[^0-9a-z가-힣]", "", text.lower())
        if state.offered_summary and len(bare) <= 10 and any(
                bare == w or bare.startswith(w) for w in _YES_BARE):
            return self._summary_turn(state)
        if self._is(text, _NO) and state.offered_summary:
            state.offered_summary = False
            return Turn(["알겠습니다. 다른 거래가 있으면 말씀해 주세요."], intent="decline")

        # A follow-up about the case on the table ("그럼 보고는 언제까지 해야
        # 하나요?", "어디에 보고해요?") used to reach the article index, score
        # below threshold and apologise that it had never heard of the topic.
        # It is answered from the case state instead — deterministically, and
        # then streamed through the LLM phrasing layer when one is enabled.
        term = self._term_answer(state, text)
        if term is not None:
            await self._maybe_polish(term, state.facts, state.verdicts, state)
            return term
        if self.index.best(text, self.settings.retrieve_threshold) is None:
            followup = self._followup_answer(state, text)
            if followup is not None:
                await self._maybe_polish(followup, state.facts, state.verdicts, state)
                return followup

        turn = self._law_question(state, text)
        await self._maybe_polish(turn, state.facts, state.verdicts, state)
        return turn

    # -- intent helpers -------------------------------------------------
    @staticmethod
    def _is(text: str, words: Sequence[str]) -> bool:
        flat = re.sub(r"\s+", "", text.lower())
        return any(w.replace(" ", "").lower() in flat for w in words)

    def _menu(self, lang: str, summary: bool = True, short: bool = False,
              turn: int = 0) -> str:
        index = max(0, turn) % 4
        if lang.startswith("en"):
            return _MENU_EN[index]
        if summary:
            return _MENU_KO[index] if short else _MENU_KO_LONG[index]
        return _MENU_KO_NO_SUMMARY[index % len(_MENU_KO_NO_SUMMARY)]

    # -- turns ----------------------------------------------------------
    def _goodbye(self, state: CallState) -> Turn:
        state.offered_summary = False
        pool = _GOODBYE_EN if state.language.startswith("en") else _GOODBYE_KO
        segments = list(pool[max(0, state.turns - 1) % len(pool)])
        return Turn(segments, intent="end", close=True)

    def _handoff(self, state: CallState) -> Turn:
        handoff = {
            "reason": "human_handoff",
            "last_citation": state.last_citation or "",
            "verdicts": [v.code for v in state.verdicts],
        }
        if state.language.startswith("en"):
            return Turn(["Connecting you to a compliance officer now."],
                        intent="handoff", handoff=handoff, close=True)
        tail = "통화 내용은 남기지 않았습니다." if not state.verdicts else "지금까지의 판단 요약만 전달합니다."
        return Turn(["실무자 연결로 넘기겠습니다.", tail],
                    intent="handoff", handoff=handoff, close=True)

    def _citation_answer(self, state: CallState) -> Turn:
        if state.last_citation:
            art = self.index.get(state.last_citation)
            if art:
                if state.language.startswith("en"):
                    gloss = ARTICLE_EN_GLOSS.get(art.citation) or (
                        f"It is the {art.title} provision; the full text is in Korean.")
                    return Turn([
                        f"The basis is {citation_en(art.citation)}.",
                        gloss,
                    ], intent="citation", citations=[art.citation])
                return Turn([
                    f"근거는 {art.citation}, {art.title} 조항입니다.",
                    art.summary,
                ], intent="citation", citations=[art.citation])
        hit = self.index.best(" ".join(state.history_masked[-2:]), self.settings.retrieve_threshold)
        if hit:
            return self._answer_from_hit(state, hit)
        return Turn(["아직 어떤 거래를 말씀하시는지 확인하지 못했습니다.",
                     "의심스러운 거래 내용을 먼저 말씀해 주시겠어요?"], intent="citation")

    def _hold_turn(self, state: CallState) -> Turn:
        """의도적 마찰 — the agent stops the transaction and hands the call up.

        A reporting duty is not something to talk a caller through when they are
        already unsure.  The agent declares the hold, says plainly that the
        judgement is not its own to make, and offers the compliance officer;
        the human does the persuading, the agent only keeps the evidence.
        """
        if state.language.startswith("en"):
            return Turn([
                "Please stop for a moment — do not move that money yet.",
                "This is a reporting-review case and I will not decide it for you; the transaction should be held as it is.",
                "I keep to the facts and the article; the final judgement and the customer conversation belong to the compliance officer. Press 2 and I will connect you now.",
            ], intent="hold")
        labels = ", ".join(v.label for v in state.verdicts if v.level == "report") or "보고 검토 대상"
        return Turn([
            "잠깐만요. 그 거래는 지금 그대로 진행하지 마세요.",
            f"이 건은 {labels}이라, 처리하기 전에 한 번 멈추고 확인해야 합니다. 저는 거래를 보류해 두는 쪽으로 안내드립니다.",
            "저는 근거와 쟁점까지만 정리하고, 최종 판단과 고객 응대는 준법감시 담당자에게 넘깁니다. 지금 연결해 드릴까요? 2번을 누르시면 바로 이어 드립니다.",
        ], intent="hold")

    def _privacy_answer(self, state: CallState) -> Turn:
        """"Does this get kept?"" — answered from what the app actually does, never guessed."""
        # While the test recording is on, the line itself IS being recorded, so
        # the answer has to say so instead of the product line.  state.recording
        # is set by the session from the same switch that wrote the TwiML — the
        # fourth live call heard the greeting announce a recording and this
        # answer deny one, because the greeting read the window and this read the
        # deployment flag.
        if state.recording:
            if state.language.startswith("en"):
                return Turn([
                    "This test call is being recorded for our demo video.",
                    "The recording is discarded after review, and the service itself stores nothing you say: it stays in memory and is dropped when the call ends, leaving only masking counts and the verdicts.",
                ], intent="privacy")
            return Turn([
                "이번 테스트 통화는 데모 영상 제작을 위해 녹음되고 있습니다.",
                "녹음 파일은 확인 후 폐기하고, 서비스에는 말씀하신 원문이 저장되지 않습니다. 메모리에만 있다가 통화가 끝나면 지워지고, 남는 것은 마스킹 건수와 판단 결과뿐입니다.",
            ], intent="privacy")
        if state.language.startswith("en"):
            return Turn([
                "This call is not recorded, and what you say is masked before it reaches the rules.",
                "Nothing raw is stored: the sentence stays in memory and is discarded when the call ends.",
            ], intent="privacy")
        return Turn([
            "이 통화는 녹음하지 않습니다.",
            "말씀하신 내용은 메모리에만 있다가 통화가 끝나면 바로 폐기되고, 남는 것은 마스킹 건수와 판단 결과뿐입니다.",
        ], intent="privacy")

    def _ack_turn(self, state: CallState) -> Turn:
        """"네, 듣고 있어요" — hold the line without inventing a topic."""
        if state.language.startswith("en"):
            return Turn(["Noted. Take your time — tell me the transaction when you are ready."],
                        intent="ack")
        if state.verdicts:
            lead = (
                "네, 알겠습니다. 말씀드린 순서대로 처리하시고, 추가로 확인할 거래가 있으면 이어서 말씀해 주세요.",
                "네, 그렇게 진행하시면 됩니다. 다른 거래가 있으면 들려주세요.",
                "알겠습니다. 이 건은 방금 말씀드린 순서대로 보시면 되고, 더 볼 거래가 있으면 말씀해 주세요.",
            )[max(0, state.turns - 1) % 3]
            return Turn([lead, self._menu(state.language, short=True, turn=state.turns - 1)], intent="ack")
        return Turn(["네, 말씀하세요. 거래 금액과 방법을 들려주시면 바로 판단해 드리겠습니다."],
                    intent="ack")

    def _term_answer(self, state: CallState, text: str) -> Optional[Turn]:
        """"What is CTR?" / "STR이 뭐예요?" — terms and the U.S. counterpart."""
        en = state.language.startswith("en")
        flat = re.sub(r"\s+", "", text.lower())
        low = text.lower()
        asks_meaning = any(w.replace(" ", "").lower() in flat for w in FOLLOWUP_MEANING)
        if not asks_meaning:
            return None
        found: List[str] = []
        for code, words in _TERM_PATTERNS:
            for word in words:
                if word.isascii():
                    if re.search(r"(?<![a-z])" + re.escape(word) + r"(?![a-z])", low):
                        found.append(code)
                        break
                elif word.replace(" ", "") in flat:
                    found.append(code)
                    break
        sar = bool(re.search(r"\bsar\b", low))
        if sar and "STR" not in found:
            found.insert(0, "STR")
        if not found:
            return None
        found = list(dict.fromkeys(found))[:2]
        glossary = TERM_GLOSSARY_EN if en else TERM_GLOSSARY_KO
        segs = [glossary[code] for code in found if code in glossary]
        if sar:
            segs.insert(0, "You mean a SAR — the Korean counterpart is the STR." if en else
                        "미국식 SAR에 해당하는 것이 국내 의심거래보고입니다.")
        cites = []
        cite_map = {"CTR": "특정금융정보법 제4조의2", "STR": "특정금융정보법 제4조",
                    "CDD": "특정금융정보법 제5조의2", "EDD": "특정금융정보법 제5조의2",
                    "TRAVEL": "특정금융정보법 제5조의3"}
        for code in found:
            c = cite_map.get(code)
            if c and c not in cites:
                cites.append(c)
        return Turn(segs, intent="glossary", citations=cites)

    def _followup_answer(self, state: CallState, text: str) -> Optional[Turn]:
        """A question about the case already on the table, answered from its state.

        After a CTR verdict "그럼 보고는 언제까지 해야 하나요?" scored below the
        article index threshold and came back as "I have not heard of that."  The
        deadline, where and how a report goes in, and the penalty are fixed by the
        verdicts already decided — so they are answered from them.
        """
        verdicts = state.verdicts
        if not verdicts and not state.last_citation:
            return None
        en = state.language.startswith("en")
        flat = re.sub(r"\s+", "", text.lower())

        def asks(words: Sequence[str]) -> bool:
            return any(w.replace(" ", "").lower() in flat for w in words)

        is_deadline = asks(FOLLOWUP_DEADLINE)
        is_where = asks(FOLLOWUP_WHERE)
        is_how = asks(FOLLOWUP_HOW)
        is_penalty = asks(FOLLOWUP_PENALTY)
        if not (is_deadline or is_where or is_how or is_penalty):
            return None
        if not verdicts:
            art = self.index.get(state.last_citation or "")
            if art is None:
                return None
            return self._answer_from_hit(state, Hit(art, 0.0))

        ctr = next((v for v in verdicts if v.code in ("CTR", "CTR_SPLIT")), None)
        strv = next((v for v in verdicts if v.code == "STR"), None)
        top = verdicts[0]

        if is_deadline:
            cites: List[str] = []
            segs: List[str] = []
            if en:
                if ctr:
                    segs.append("The CTR is due within 30 days of the transaction date.")
                    segs.append(f"Basis: {citation_en(ctr.citations[0])}.")
                    cites.append(ctr.citations[0])
                if strv:
                    segs.append("The STR has no fixed number of days: once there is a reasonable "
                                "ground, file it without delay.")
                    segs.append(f"Basis: {citation_en(strv.citations[0])}.")
                    cites.append(strv.citations[0])
                if not segs:
                    segs = [top.action]
                    if top.citations:
                        segs.append(f"Basis: {citation_en(top.citations[0])}.")
                        cites = list(top.citations)
                return Turn(segs, intent="followup", citations=cites)
            if ctr:
                segs.append("고액현금거래 보고 기한은 거래일부터 30일 이내입니다.")
                segs.append(f"근거는 {self._cite(ctr, with_title=True)} 조항입니다.")
                cites.append(ctr.citations[0])
            if strv:
                segs.append("의심거래보고는 금액 기준 없이, 합당한 근거가 있으면 지체 없이 보고합니다.")
                segs.append(f"근거는 {self._cite(strv, with_title=True)} 조항입니다.")
                cites.append(strv.citations[0])
            if not segs:
                segs = [top.action]
                if top.citations:
                    segs.append(f"근거는 {self._cite(top, with_title=True)} 조항입니다.")
                    cites = list(top.citations)
            return Turn(segs, intent="followup", citations=cites)

        if is_where:
            cites = list(top.citations[:1])
            if en:
                segs = ["Both the CTR and the STR are filed with the Korea Financial Intelligence Unit, KoFIU.",
                        "In practice you draft the ground in writing, get compliance sign-off, then submit it."]
                if cites:
                    segs.append(f"Basis: {citation_en(cites[0])}.")
            else:
                segs = ["고액현금거래보고와 의심거래보고는 금융정보분석원, FIU로 제출합니다.",
                        "실무에서는 의심 근거를 문장으로 정리해 준법감시인 승인을 받은 뒤 제출합니다."]
                if cites:
                    segs.append(f"근거는 {self._cite(top, with_title=True)} 조항입니다.")
            return Turn(segs, intent="followup", citations=cites)

        if is_penalty:
            cites = ["특정금융정보법 제17조"]
            if en:
                segs = ["Under Article 17 of the Specific Financial Information Act, a false CTR or STR "
                        "carries up to one year of imprisonment or a fine of up to 10 million won.",
                        "Operating an unregistered virtual-asset business carries a heavier penalty."]
            else:
                segs = ["특정금융정보법 제17조에 따르면, STR·CTR 거짓 보고나 STR 비밀 누설은 "
                        "1년 이하 징역 또는 1천만 원 이하 벌금입니다.",
                        "미신고 가상자산 영업은 5년 이하 징역 또는 5천만 원 이하 벌금으로 더 무겁습니다."]
            return Turn(segs, intent="followup", citations=cites)

        # how / what do I need — the action lines the verdicts already carry
        cites = [c for v in verdicts[:2] for c in v.citations][:2]
        if en:
            segs = []
            for v in verdicts[:2]:
                label, basis, action = VERDICT_EN.get(v.code, (v.label, v.basis, v.action))
                segs.append(action)
                if v.citations:
                    segs.append(f"Basis: {citation_en(v.citations[0])}.")
            return Turn(segs or [top.action], intent="followup", citations=cites)
        segs = []
        for v in verdicts[:2]:
            segs.append(v.action)
            if v.citations:
                segs.append(f"근거는 {self._cite(v, with_title=True)} 조항입니다.")
        return Turn(segs or [top.action], intent="followup", citations=cites)

    def _law_question(self, state: CallState, text: str) -> Turn:
        hit = self.index.best(text, self.settings.retrieve_threshold)
        if hit is None:
            if state.language.startswith("en"):
                return Turn([EN_FALLBACK, "Could you tell me the amount and how it was paid?"],
                            intent="unknown")
            return Turn([
                "죄송합니다. 그 내용은 제가 가진 7개 법령 조문에서 확인되지 않습니다.",
                "의심 거래 판단이나 보고 의무에 대해 말씀해 주시면 바로 도와드리겠습니다.",
            ], intent="unknown")
        return self._answer_from_hit(state, hit)

    def _answer_from_hit(self, state: CallState, hit: Hit) -> Turn:
        art = hit.article
        state.last_citation = art.citation
        state.last_topic = art.title
        if art.citation not in state.citations:
            state.citations.append(art.citation)
        if state.language.startswith("en"):
            gloss = ARTICLE_EN_GLOSS.get(art.citation)
            segments = [f"{citation_en(art.citation)} covers this."]
            if gloss:
                segments.append(gloss)
            else:
                segments.append(f"It is the {art.title} provision; the full text is in Korean.")
            segments.append("Would you like me to apply this to a specific transaction?")
            return Turn(segments, intent="law_question", citations=[art.citation])
        segments = [f"{art.citation}, {art.title} 조항입니다.", art.summary]
        if art.points:
            segments.append(art.points[0])
        segments.append("지금 말씀하신 거래에 적용해 볼까요?")
        return Turn(segments, intent="law_question", citations=[art.citation])

    async def _case_turn(self, state: CallState, text: str,
                         extra_verdicts: Optional[List[rules.Verdict]] = None) -> Turn:
        facts, _ = rules.evaluate_text(text)
        merged = _merge_facts(state.facts, facts)
        verdicts = rules.evaluate(merged) + (extra_verdicts or [])
        if not verdicts:
            verdicts = rules.evaluate_text(text)[1]
        state.facts = merged
        state.verdicts = verdicts
        state.citations = list(dict.fromkeys(c for v in verdicts for c in v.citations))
        if verdicts:
            state.last_citation = verdicts[0].citations[0] if verdicts[0].citations else None
            state.last_topic = verdicts[0].label

        need = _missing_slot(merged)
        if need:
            question = _slot_question(need, merged, state.language)
            if need not in state.asked:
                state.asked.append(need)
                return Turn([question], intent="slot_fill", needs=[need],
                            facts=merged.as_dict(), verdicts=[v.as_dict() for v in verdicts])
            # asked already and still missing → answer with what we have

        segments = self._verdict_speech(merged, verdicts, state.language, state.turns)
        summary = self._summary_text(merged, verdicts, state.language)
        state.offered_summary = True
        segments.append(self._menu(state.language, short=True, turn=state.turns - 1))
        turn = Turn(segments, intent="case", citations=state.citations, summary=summary,
                    facts=merged.as_dict(), verdicts=[v.as_dict() for v in verdicts])
        await self._maybe_polish(turn, merged, verdicts, state)
        return turn

    def _cite(self, verdict: rules.Verdict, with_title: bool = False) -> str:
        if not verdict.citations:
            return ""
        art = self.index.get(verdict.citations[0])
        if with_title and art is not None:
            # Readable aloud: no parentheticals, no trailing "등".
            title = re.sub(r"\s*\([^)]*\)", "", art.title).replace(" 등", "").strip()
            if 0 < len(title) <= 26:
                return f"{art.citation}, {title}"
        return verdict.citations[0]

    def _scenario_notes(self, facts: rules.Facts) -> tuple:
        """Sentences a known scenario needs beyond the generic verdict blocks.

        Returns the extra sentences and the verdict codes they already cover, so
        the caller is not read the same duty twice.
        """
        notes: List[str] = []
        covered: set = set()
        if facts.cashout and "vasp" in facts.channels and "foreign" in facts.channels:
            covered |= {"TRAVEL_RULE", "FX_REPORT", "CDD"}
            notes.append("해외 계좌로 넘어가는 구간은 특정금융정보법 제5조의3 전신송금 정보 제공과 "
                         "외국환거래법 제16조 신고 대상인지 함께 보셔야 합니다. "
                         "송금인과 수취인의 성명·계좌번호가 실제 거래 상대와 맞는지도 이 단계에서 확인합니다.")
            if facts.cash:
                notes.append("1천만 원 이상이거나 새로 만든 계좌에서 나간 자금이면 고객확인 기록과 "
                             "자금원천 증빙을 먼저 확인하세요. 근거는 특정금융정보법 제5조의2입니다.")
            else:
                notes.append("코인을 현금화한 거래는 지폐를 직접 주고받은 것이 아니어서 "
                             "고액현금거래보고 대상은 아닙니다. 대신 1천만 원 이상이면 고객확인 기록과 "
                             "코인 매도대금의 자금원천 증빙을 확인하세요.")
        return notes, covered

    def _verdict_speech(self, facts: rules.Facts, verdicts: List[rules.Verdict],
                        lang: str, turn: int = 0) -> List[str]:
        """결론 → 근거 조문 → 실무 조치를 한 흐름으로 이어 말한다.

        The second live call heard only "현금이라면 두 가지가 걸립니다" before the
        caller talked over it, because the answer opened with a preamble and then
        named the duties one fragment at a time.  A consultation answer has to
        lead with the conclusion, say what the article requires, and end with the
        step to take — in that order and in full sentences.
        """
        en = lang.startswith("en")
        if not verdicts:
            if en:
                return ["I need one more detail to judge this. Could you tell me the amount?"]
            return ["판단에 필요한 정보가 조금 부족합니다.", "금액과 거래 방법을 말씀해 주시겠어요?"]

        top = verdicts[0]
        if en:
            label, basis, action = VERDICT_EN.get(top.code, (top.label, top.basis, top.action))
            segments = [f"With {facts.effective_total:,} won, the headline is: {label}.", basis,
                        f"Reference: {citation_en(top.citations[0])}."]
            if len(verdicts) > 1:
                second = verdicts[1]
                label2, basis2, _ = VERDICT_EN.get(second.code, (second.label, second.basis, second.action))
                segments.append(f"Also, {label2.lower()}. {basis2}")
            segments.append(action)
            # A judge who knows FinCEN's thresholds hears how the Korean rule
            # lines up with what they already use.
            compare_code = top.code if top.code in US_COMPARE else (
                verdicts[1].code if len(verdicts) > 1 and verdicts[1].code in US_COMPARE else None)
            if compare_code:
                segments.append(US_COMPARE[compare_code])
            return segments

        subject = _case_subject(facts)
        notes, covered = self._scenario_notes(facts)
        visible = [v for v in verdicts if v.code not in covered] or verdicts
        top = visible[0]

        segments: List[str] = [f"{subject} {top.label}입니다."]
        segments.append(f"{top.basis} 근거는 {self._cite(top, with_title=True)} 조항입니다.")
        segments.append(top.action)

        if len(visible) > 1:
            second = visible[1]
            line = f"이어서 {second.label}입니다. {second.basis}"
            if second.citations:
                line += f" 근거는 {self._cite(second, with_title=True)} 조항입니다."
            # Keep the answer to roughly a minute of speech: the action of the
            # second duty is stated only when nothing else follows it.
            if len(visible) == 2 and not notes:
                line += f" {second.action}"
            segments.append(line)

        segments.extend(notes)

        rest = visible[2:]
        if rest:
            segments.append("그 밖에 " + ", ".join(v.label for v in rest) + "도 함께 확인하세요.")
        # The ask that closes a consultation rotates too: the same sentence at
        # the end of every answer is what made the line sound scripted.
        closing = _FOLLOWUP_KO[max(0, turn - 1) % len(_FOLLOWUP_KO)]
        if closing in segments:
            closing = _FOLLOWUP_KO[turn % len(_FOLLOWUP_KO)]
        segments.append(closing)
        return segments

    def _reference_answer(self, state: CallState, facts: rules.Facts) -> Turn:
        """"기준이 어떻게 되나요?" — the thresholds themselves, case amount untouched."""
        citations = ["특정금융정보법 제4조의2", "특정금융정보법 제4조",
                     "특정금융정보법 제5조의3", "특정금융정보법 제5조의2"]
        for c in citations:
            if c not in state.citations:
                state.citations.append(c)
        # A threshold sentence may also restate the case amount ("천만 원 기준은,
        # 제게 말씀드린 금액은 천이백만 원 하나뿐입니다").  The threshold figures
        # are already out of `facts.amounts`, so only the case amount is kept and
        # nothing is added on top of it.
        if facts.amounts:
            state.facts = _merge_facts(state.facts, rules.Facts(amounts=facts.amounts))

        if state.language.startswith("en"):
            segments = [
                "Here are the thresholds. Cash of 10 million won or more to one customer in one "
                "business day is a CTR, due within 30 days.",
                "An STR has no minimum amount: a reasonable ground is enough, and it is due without delay.",
                "A wire transfer above the delegated amount needs sender and recipient details sent to "
                "the receiving institution.",
                "Customer due diligence applies to a new account or a one-off transaction of 10 million won or more.",
            ]
            if state.facts.amounts:
                segments.append(f"Your transaction stays at {state.facts.effective_total:,} won; "
                                "a threshold figure is not added to it.")
            elif facts.reference_amounts:
                segments.append("That figure is the cash-reporting threshold, not your transaction. "
                                "Tell me the amount you handled and I will judge it.")
            segments.append(US_COMPARE_BRIEF)
            segments.append(self._menu(state.language, short=True))
            return Turn(segments, intent="reference", citations=citations,
                        facts=state.facts.as_dict(), verdicts=[v.as_dict() for v in state.verdicts])

        segments = ["기준부터 정리해 드리겠습니다.",
                    "고액현금거래보고는 현금 등 1천만 원 이상을 같은 고객, 1거래일 기준으로 주고받으면 대상이고, "
                    "거래일부터 30일 이내에 보고합니다. 근거는 특정금융정보법 제4조의2입니다.",
                    "의심거래보고는 금액 기준이 없습니다. 불법재산이라는 합당한 근거가 있으면 "
                    "금액과 상관없이 지체 없이 보고합니다. 근거는 같은 법 제4조입니다.",
                    "전신송금은 500만 원 범위에서 대통령령이 정한 금액 이상이면 송금인과 수취인의 "
                    "성명·계좌번호를 수취 금융회사에 제공해야 합니다. 근거는 제5조의3입니다.",
                    "고객확인은 계좌를 새로 열거나 1천만 원 이상 일회성 거래를 할 때 "
                    "신원과 실소유자를 확인하는 의무입니다. 근거는 제5조의2입니다."]
        if state.facts.amounts:
            total = won_words(state.facts.effective_total)
            count = f" {state.facts.count}건" if state.facts.count and state.facts.count > 1 else " 한 건"
            segments.append(f"말씀하신 거래 금액은 {total}{count}으로 그대로 두었습니다. "
                            "기준 금액은 거래 금액에 더하지 않고, 판단도 말씀하신 금액 기준으로 보시면 됩니다.")
            if state.verdicts:
                head = state.verdicts[0]
                cite = head.citations[0] if head.citations else "특정금융정보법 제4조"
                segments.append(f"앞서 말씀드린 대로 이 건은 {head.label}입니다. 근거는 {cite}입니다.")
        else:
            quoted = won_words(facts.reference_amounts[0]) if facts.reference_amounts else "그 금액"
            segments.append(f"말씀하신 {quoted}은 현금 등 보고 기준 금액입니다. "
                            "거래 금액에는 더하지 않았습니다. "
                            "실제로 오간 금액이 얼마였는지 말씀해 주시면 그 금액으로 다시 판단해 드리겠습니다.")
        segments.append(self._menu(state.language, short=True, turn=state.turns - 1))
        return Turn(segments, intent="reference", citations=citations,
                    facts=state.facts.as_dict(), verdicts=[v.as_dict() for v in state.verdicts])

    def _summary_text(self, facts: rules.Facts, verdicts: List[rules.Verdict],
                      lang: str) -> str:
        if lang.startswith("en"):
            lines = ["Compliance call summary"]
            if facts.effective_total:
                lines.append(f"- Amount: {facts.effective_total:,} KRW")
            if facts.channels:
                lines.append(f"- Channel: {', '.join(sorted(facts.channels))}")
            for v in verdicts:
                label, basis, action = VERDICT_EN.get(v.code, (v.label, v.basis, v.action))
                lines.append(f"- {label}: {basis} ({', '.join(v.citations)}) → {action}")
            lines.append("- First-pass guidance, not a legal opinion.")
            return "\n".join(lines)

        lines = ["준법 상담 요약"]
        if facts.effective_total:
            # Spoken on DTMF 1, so the amount is written as it is read instead of
            # repeating a digit form and a Hangul form side by side.
            lines.append(f"- 금액: {won_words(facts.effective_total)}"
                         + (f" ({facts.count}건)" if facts.count else ""))
        if facts.cash:
            lines.append("- 형태: 현금")
        elif facts.cashout:
            lines.append("- 형태: 가상자산 현금화")
        if facts.channels:
            # The DTMF summary is spoken, so the channel keys are read out in
            # Korean rather than as "foreign, vasp".
            labels = ", ".join(CHANNEL_KO.get(c, c) for c in sorted(facts.channels))
            lines.append(f"- 채널: {labels}")
        for v in verdicts:
            lines.append(f"- {v.label}: {v.basis} (근거 {', '.join(v.citations)}) → {v.action}")
        if not verdicts:
            lines.append("- 판단에 필요한 정보가 부족합니다. 금액과 거래 방법을 확인해 주세요.")
        lines.append("- 1차 판단 보조이며 법적 판단이 아닙니다. 개인정보는 저장하지 않았습니다.")
        return "\n".join(lines)

    def _summary_turn(self, state: CallState) -> Turn:
        text = self._summary_text(state.facts, state.verdicts, state.language) \
            if state.verdicts else "아직 정리할 내용이 없습니다."
        if state.language.startswith("en"):
            intro = _SUMMARY_INTRO_EN[max(0, state.turns - 1) % len(_SUMMARY_INTRO_EN)]
            return Turn([intro, text], intent="summary", summary=text)
        intro = _SUMMARY_INTRO_KO[max(0, state.turns - 1) % len(_SUMMARY_INTRO_KO)]
        return Turn([intro, text], intent="summary", summary=text)

    async def _maybe_polish(self, turn: Turn, facts: rules.Facts,
                            verdicts: List[rules.Verdict],
                            state: Optional[CallState] = None) -> None:
        """Hand the deterministic draft to the model as a grounding-only stream.

        The rule engine has already decided everything.  The model only
        rephrases the draft sentence by sentence, and each sentence is checked
        against the allowed citations and numbers before it can be spoken
        (:meth:`app.llm.LLMClient.stream_polish`).  If the provider fails
        before the first sentence the session keeps ``turn.segments`` — the
        deterministic answer is always the fallback.
        """
        if not self.llm.available:
            return
        content = list(turn.segments)
        menu_segment = None
        # The DTMF menu stays out of the model's draft: it is a keypad
        # instruction, and every variant of it names 1번 and 3번.
        if content and ("1번" in content[-1] and "3번" in content[-1]):
            menu_segment = content[-1]
            content = content[:-1]
        draft = " ".join(s for s in content if s and s.strip()).strip()
        if not draft:
            return
        allowed = list(dict.fromkeys(
            [c for v in (verdicts or []) for c in v.citations]
            + list(turn.citations or (getattr(state, "citations", None) or []))
        ))
        lang = (state.language if state is not None else (turn.language or "ko-KR"))
        if (lang or "").startswith("en"):
            allowed = allowed + [citation_en(c) for c in allowed]
        fact_text = ", ".join(filter(None, [
            facts.describe() if facts is not None else "",
            "; ".join(v.label for v in (verdicts or [])),
        ]))
        turn.stream = self.llm.stream_polish(
            facts=fact_text, draft=draft, allowed_citations=allowed, lang=lang,
            meta=turn.stream_meta,
        )
        turn.stream_tail = [menu_segment] if menu_segment else []


# ---------------------------------------------------------------------------
# Slot filling
# ---------------------------------------------------------------------------

def _merge_facts(old: rules.Facts, new: rules.Facts) -> rules.Facts:
    merged = rules.Facts(
        amounts=list(dict.fromkeys(old.amounts + new.amounts)),
        count=new.count if new.count is not None else old.count,
        same_day=old.same_day or new.same_day,
        cash=old.cash or new.cash,
        channels=set(old.channels) | set(new.channels),
        suspicion=old.suspicion or new.suspicion,
        third_party=old.third_party or new.third_party,
        new_account=old.new_account or new.new_account,
        dormant_account=old.dormant_account or new.dormant_account,
        split_hint=old.split_hint or new.split_hint,
        cashout=old.cashout or new.cashout,
        reference_amounts=list(dict.fromkeys(old.reference_amounts + new.reference_amounts)),
    )
    return merged


def _case_subject(facts: rules.Facts) -> str:
    """The case as one spoken noun phrase: "말씀하신 천이백만 원 규모의 … 건은"."""
    channels = facts.channels
    if "vasp" in channels and facts.cashout and "foreign" in channels:
        mode = "가상자산 현금화 후 해외 송금"
    elif "vasp" in channels and facts.cashout:
        mode = "가상자산 현금화"
    elif "vasp" in channels:
        mode = "가상자산 거래"
    elif "foreign" in channels:
        mode = "해외 송금"
    else:
        mode = "거래"
    if facts.cash and "현금" not in mode:
        mode = "현금 " + mode
    amount = facts.effective_total
    prefix = f"{won_words(amount)} 규모의 " if amount else ""
    if facts.count and facts.count >= 2:
        return f"말씀하신 {prefix}{mode} {facts.count}건은"
    return f"말씀하신 {prefix}{mode} 건은"


def _missing_slot(facts: rules.Facts) -> Optional[str]:
    if not facts.amounts:
        return "amount"
    if not facts.cash and not facts.channels:
        return "channel"
    if facts.effective_total < rules.CTR_THRESHOLD and facts.count is None and facts.cash:
        return "count"
    return None


def _slot_question(slot: str, facts: rules.Facts, lang: str) -> str:
    en = lang.startswith("en")
    if slot == "amount":
        return "Could you tell me the amount involved?" if en else \
            "금액이 얼마였는지 말씀해 주세요. 만 원 단위면 충분합니다."
    if slot == "channel":
        return "Was it cash, a bank transfer, or a foreign remittance?" if en else \
            "현금 거래였나요, 계좌이체나 해외송금이었나요?"
    return "Was it a single transaction or several?" if en else \
        "한 건이었나요, 아니면 여러 건으로 나뉘었나요?"
