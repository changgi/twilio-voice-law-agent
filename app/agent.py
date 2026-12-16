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
from .llm import LLMClient
from .retrieval import Hit, LegalIndex, get_index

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
_END = ("끊을", "끊어", "그만", "종료", "수고", "감사합니다", "이만", "bye", "hang up", "goodbye")
_PRIVACY = ("남나요", "남나", "남는", "남습니까", "남기나", "저장되", "저장하", "저장돼",
            "녹음", "녹취", "기록되", "기록에 남", "privacy", "stored", "store", "recording",
            "recorded", "keep my")
_YES = ("네", "예", "응", "맞아", "맞습니다", "그래", "좋아", "해줘", "yes", "yeah", "sure", "ok")
_NO = ("아니", "아뇨", "아니요", "괜찮", "됐어", "no", "nope")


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

        if text and is_english(text) and not re.search(r"[가-힣]", text):
            state.language = "en-US"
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

        facts, verdicts = rules.evaluate_text(text)
        extra = rules.extra_verdicts(text)
        continuation = bool(state.facts.amounts) and (
            facts.count is not None or facts.cash or bool(facts.channels))
        case_like = bool(facts.amounts or facts.channels or facts.split_hint
                         or facts.suspicion or facts.new_account or continuation)
        if case_like:
            return await self._case_turn(state, text, extra)

        if self._is(text, _PRIVACY):
            return self._privacy_answer(state)

        if self._is(text, _YES) and state.offered_summary:
            return self._summary_turn(state)
        if self._is(text, _NO) and state.offered_summary:
            state.offered_summary = False
            return Turn(["알겠습니다. 다른 거래가 있으면 말씀해 주세요."], intent="decline")

        return self._law_question(state, text)

    # -- intent helpers -------------------------------------------------
    @staticmethod
    def _is(text: str, words: Sequence[str]) -> bool:
        flat = re.sub(r"\s+", "", text.lower())
        return any(w.replace(" ", "").lower() in flat for w in words)

    def _menu(self, lang: str, summary: bool = True) -> str:
        if lang.startswith("en"):
            return "Press 1 for a summary, 2 for a compliance officer, 3 to end."
        head = "요약을 들으시려면 1번" if summary else "실무자 연결은 2번"
        return f"{head}, 실무자 연결은 2번, 통화 종료는 3번을 눌러 주세요."

    # -- turns ----------------------------------------------------------
    def _goodbye(self, state: CallState) -> Turn:
        state.offered_summary = False
        if state.language.startswith("en"):
            return Turn(["Thank you. This call was not recorded, and no personal data was stored.",
                         "Goodbye."], intent="end", close=True)
        return Turn(["감사합니다. 이 통화 내용은 저장하지 않았습니다.", "좋은 하루 되세요."],
                    intent="end", close=True)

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

    def _privacy_answer(self, state: CallState) -> Turn:
        """"Does this get kept?"" — answered from what the app actually does, never guessed."""
        if state.language.startswith("en"):
            return Turn([
                "This call is not recorded, and what you say is masked before it reaches the rules.",
                "Nothing raw is stored: the sentence stays in memory and is discarded when the call ends.",
            ], intent="privacy")
        return Turn([
            "이 통화는 녹음하지 않습니다.",
            "말씀하신 내용은 메모리에만 있다가 통화가 끝나면 바로 폐기되고, 남는 것은 마스킹 건수와 판단 결과뿐입니다.",
        ], intent="privacy")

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

        segments = self._verdict_speech(merged, verdicts, state.language)
        summary = self._summary_text(merged, verdicts, state.language)
        state.offered_summary = True
        segments.append(self._menu(state.language))
        turn = Turn(segments, intent="case", citations=state.citations, summary=summary,
                    facts=merged.as_dict(), verdicts=[v.as_dict() for v in verdicts])
        await self._maybe_polish(turn, merged, verdicts)
        return turn

    def _verdict_speech(self, facts: rules.Facts, verdicts: List[rules.Verdict],
                        lang: str) -> List[str]:
        en = lang.startswith("en")
        if not verdicts:
            if en:
                return ["I need one more detail to judge this. Could you tell me the amount?"]
            return ["판단에 필요한 정보가 조금 부족합니다.", "금액과 거래 방법을 말씀해 주시겠어요?"]

        top = verdicts[0]
        head_facts = facts.describe()
        segments: List[str] = []
        if en:
            label, basis, action = VERDICT_EN.get(top.code, (top.label, top.basis, top.action))
            segments.append(f"With {facts.effective_total:,} won, the headline is: {label}.")
            segments.append(basis)
            segments.append(f"Reference: {citation_en(top.citations[0])}.")
            if len(verdicts) > 1:
                second = verdicts[1]
                label2, basis2, _ = VERDICT_EN.get(second.code, (second.label, second.basis, second.action))
                segments.append(f"Also, {label2.lower()}. {basis2}")
            segments.append(action)
            return segments

        prefix = f"{head_facts}이라면" if head_facts else "말씀하신 정황이라면"
        if len(verdicts) == 1:
            segments.append(f"{prefix} {top.label}입니다.")
        else:
            segments.append(f"{prefix} 우선 두 가지가 걸립니다.")
            segments.append(f"먼저 {top.label}입니다.")
        segments.append(f"{top.basis} 근거는 {top.citations[0]}입니다.")
        segments.append(top.action)
        if len(verdicts) > 1:
            second = verdicts[1]
            segments.append(f"그다음, {second.label}입니다. {second.basis}")
            if second.citations:
                seg = f"근거는 {second.citations[0]}입니다."
                if seg not in segments:
                    segments.append(seg)
        if len(verdicts) > 2:
            rest = ", ".join(v.label for v in verdicts[2:])
            segments.append(f"그 밖에 {rest}도 함께 확인하세요.")
        return segments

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
            from .speech import won_words
            lines.append(f"- 금액: {won_words(facts.effective_total)}"
                         + (f" ({facts.count}건)" if facts.count else ""))
        if facts.cash:
            lines.append("- 형태: 현금")
        if facts.channels:
            lines.append(f"- 채널: {', '.join(sorted(facts.channels))}")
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
            return Turn(["Here is the summary.", text], intent="summary", summary=text)
        return Turn(["지금까지 내용을 정리해 드립니다.", text], intent="summary", summary=text)

    async def _maybe_polish(self, turn: Turn, facts: rules.Facts,
                            verdicts: List[rules.Verdict]) -> None:
        """Optionally let the model rephrase — never to add content."""
        if not self.llm.available:
            return
        draft = " ".join(s for s in turn.segments if not s.startswith(("1번", "요약을")))
        allowed = [c for v in verdicts for c in v.citations]
        result = await self.llm.polish(
            facts=", ".join(filter(None, [facts.describe(),
                                          "; ".join(v.label for v in verdicts)])),
            draft=draft,
            allowed_citations=allowed,
        )
        if result.used_model:
            turn.segments = [result.text] + turn.segments[-1:]
            turn.model_used = True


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
    )
    return merged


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
