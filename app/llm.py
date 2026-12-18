"""Optional LLM layer.

The model is **never asked a legal question**.  It receives the sentences the
deterministic layer already decided and may only rephrase them for the ear.
Two guards make that safe:

* every citation that appears in the model's output must be one the rule engine
  or the article index produced, otherwise the text is rejected;
* any personal data in the output is masked, and a leak counts against the
  provider — the caller's data never reaches the model in the first place
  (only masked text is sent).

Without an API key the application runs entirely on the template renderer, so
the demo works offline and the unit tests never touch the network.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from typing import AsyncIterator, Dict, List, Optional, Sequence, Set, Tuple

import httpx

from .config import Settings, _env_or_file

_CITATION_RE = re.compile(r"([가-힣]{2,20}법)\s*(제\s?\d+조(?:의\s?\d+)?)")
_BARE_ARTICLE_RE = re.compile(r"제\s?(\d+)조(?:의\s?(\d+))?")
_EN_ARTICLE_RE = re.compile(r"\bArticle\s+(\d+(?:\s?[-–]\s?\d+)?)", re.IGNORECASE)
_NUMBER_RE = re.compile(r"\d[\d,]*(?:\.\d+)?")
_EN_MONEY_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(million|thousand|billion)", re.IGNORECASE)
_EN_SCALE = {"thousand": 1_000, "million": 1_000_000, "billion": 1_000_000_000}
_SENTENCE_BREAK = re.compile(r"[.!?。](?=\s)")
# A Korean money expression ending in 원 ("2,700만 원", "이천칠백만 원", "1천만원").
_WON_EXPR = re.compile(r"[\d,일이삼사오육칠팔구십백천만억조]+(?:\s*[\d,일이삼사오육칠팔구십백천만억조]+)*\s*원")

SYSTEM_PROMPT = (
    "당신은 한국 금융회사 준법감시 담당자를 돕는 전화 상담원입니다. "
    "초안의 내용을 빠뜨리지 말고 같은 순서로 구어체 한국어로 다시 말하세요. "
    "'사실'은 배경 설명일 뿐입니다. 말로 할 내용은 '초안'에 적힌 것만 바꿔 말하세요. "
    "초안에 없는 새로운 법 조문, 금액, 건수, 기한을 만들어내지 마세요. "
    "숫자와 조문 번호는 초안에 적힌 것만 그대로 쓰고, 초안에 없는 숫자는 절대 쓰지 마세요. "
    "존댓말을 쓰고, 한 문장은 45자 이내로 짧게 끊으세요.\n"
    "말은 가로로 흘리지 말고 세로로 끊어 말하듯 쓰세요. "
    "한 문장에는 한 가지만 담고, 금액·기한·조문 번호는 앞뒤 문장과 떼어 짧은 문장으로 따로 세우세요. "
    "한 어절이나 짧은 어구 뒤에는 쉼표를 넣어 숨 쉴 자리를 만드세요. "
    "'~하고, ~한데, ~면서'처럼 두 가지를 길게 이어 붙이지 마세요. "
    "쉼표 뒤에는 한 칸을 띄우세요."
)

SYSTEM_PROMPT_EN = (
    "You are the on-call compliance desk assistant for a Korean financial institution. "
    "Rephrase the supplied draft for the ear. The facts are background only: "
    "say only what the draft says, in the same order — do not drop or add anything. "
    "Do not invent any statute, article number, amount, count, deadline or threshold. "
    "Use only numbers and article references that appear in the draft; never add a figure that is not written in the draft. "
    "Use short spoken English sentences of 20 words or less, one idea per sentence."
)

# Words a caller can use to ask about the duty already on the table.  These are
# answered from the case state (verdicts / citation) instead of being sent to
# the article index, which scored "그럼 보고는 언제까지 해야 하나요?" below
# threshold and apologized that it had never heard of reporting.
FOLLOWUP_DEADLINE = (
    "언제까지", "언제", "기한", "며칠", "얼마 안", "얼마안", "마감", "언제나", "얼마 만에",
    "by when", "deadline", "due", "how long", "when must", "when do i", "when is it",
)
FOLLOWUP_WHERE = (
    "어디에 보고", "어디로 보고", "어디에 신고", "어디로 신고", "보고는 어디", "어디 보고",
    "where do i report", "where to report", "where is it filed", "what do i file",
)
FOLLOWUP_HOW = (
    "어떻게 보고", "어떻게 신고", "어떻게 처리", "뭘 준비", "뭐 준비", "무엇을 준비",
    "무슨 서류", "필요한 서류", "what do i need", "what documents", "what should i prepare",
    "how do i report", "how to report", "how do i file",
)
FOLLOWUP_PENALTY = (
    "처벌", "벌칙", "벌금", "과태료", "제재", "penalty", "fine", "sanction",
)
FOLLOWUP_MEANING = (
    "무슨 뜻", "뭐예요", "뭐야", "뜻이", "뜻", "약자", "이란", "설명해", "뭐하는",
    "what does", "stand for", "what is ctr", "what is str", "what is a ctr", "what is an str",
    "what is cdd", "what is edd", "what is the travel rule", "tell me about", "explain",
    "mean by",
)


def _canon_number(raw: str) -> str:
    raw = (raw or "").replace(",", "").strip()
    if not raw:
        return ""
    if "." in raw:
        try:
            value = float(raw)
            return str(int(value)) if value.is_integer() else "%g" % value
        except ValueError:
            return raw
    return raw.lstrip("0") or "0"


def _korean_amounts(text: str) -> List[int]:
    try:
        from .rules import extract_amounts
        return list(extract_amounts(text or ""))
    except Exception:
        return []


_KO_DIGIT_VALUE = {"일": 1, "이": 2, "삼": 3, "사": 4, "오": 5, "육": 6, "칠": 7, "팔": 8, "구": 9}
_KO_SMALL_UNIT = {"십": 10, "백": 100, "천": 1000}
_KO_BIG_UNIT = {"만": 10 ** 4, "억": 10 ** 8, "조": 10 ** 12}


def parse_won_expr(expr: str) -> Optional[int]:
    """'2천칠백만' / '2,700만' / '1억2천만' -> won value."""
    expr = (expr or "").replace(",", "").replace(" ", "")
    total = section = 0
    cur: Optional[int] = None
    for ch in expr:
        if ch.isdigit():
            cur = (cur or 0) * 10 + int(ch)
        elif ch in _KO_DIGIT_VALUE:
            cur = _KO_DIGIT_VALUE[ch]
        elif ch in _KO_SMALL_UNIT:
            section += (cur if cur is not None else 1) * _KO_SMALL_UNIT[ch]
            cur = None
        elif ch in _KO_BIG_UNIT:
            section += cur or 0
            total += (section or 1) * _KO_BIG_UNIT[ch]
            section = 0
            cur = None
        else:
            return None
    return total + section + (cur or 0)


def numeric_tokens(text: str) -> Set[str]:
    """Canonical numbers a text mentions: won amounts, digits, English scales."""
    tokens: Set[str] = set()
    text = text or ""

    def _won(match: "re.Match[str]") -> str:
        expr = re.sub(r"[\s원]", "", match.group(0))
        try:
            value = parse_won_expr(expr)
        except Exception:
            value = None
        if value:
            tokens.add(str(value))
        return " "

    stripped = _WON_EXPR.sub(_won, text)

    def _en_money(match: "re.Match[str]") -> str:
        # "12 million" is one amount (12,000,000) — the bare "12" must not
        # linger as a separate token, or a correct restatement of the facts
        # ("The amount is 12 million won") would be rejected as ungrounded.
        try:
            value = int(float(match.group(1).replace(",", "")) * _EN_SCALE[match.group(2).lower()])
            tokens.add(str(value))
        except (ValueError, KeyError):
            pass
        return " "

    stripped = _EN_MONEY_RE.sub(_en_money, stripped)
    for m in _NUMBER_RE.finditer(stripped):
        value = _canon_number(m.group(0))
        if value:
            tokens.add(value)
    return tokens


def _article_keys(allowed: Sequence[str]) -> Set[str]:
    keys: Set[str] = set()
    for item in allowed or []:
        for m in _BARE_ARTICLE_RE.finditer(item or ""):
            keys.add(m.group(1) + (f"-{m.group(2)}" if m.group(2) else ""))
        for m in _EN_ARTICLE_RE.finditer(item or ""):
            keys.add(re.sub(r"\s", "", m.group(1)).replace("–", "-"))
    return keys


def check_grounded(sentence: str, allowed_citations: Sequence[str],
                   allowed_numbers: Set[str]) -> Tuple[bool, str]:
    """A streamed sentence may only cite allowed articles and allowed numbers."""
    allowed_norm = {re.sub(r"\s", "", c) for c in allowed_citations}
    for m in _CITATION_RE.finditer(sentence):
        cite = re.sub(r"\s", "", f"{m.group(1)} {m.group(2)}")
        if cite not in allowed_norm:
            return False, "ungrounded_citation"
    keys = _article_keys(allowed_citations)
    for m in _BARE_ARTICLE_RE.finditer(sentence):
        key = m.group(1) + (f"-{m.group(2)}" if m.group(2) else "")
        if key not in keys:
            return False, "ungrounded_citation"
    for m in _EN_ARTICLE_RE.finditer(sentence):
        key = re.sub(r"\s", "", m.group(1)).replace("–", "-")
        if key not in keys:
            return False, "ungrounded_citation"
    if not numeric_tokens(sentence) <= allowed_numbers:
        return False, "ungrounded_number"
    if len(sentence) > 320:
        return False, "too_long"
    return True, ""



@dataclass
class PolishResult:
    text: str
    used_model: bool
    rejected_reason: Optional[str] = None


def _allowed_citations(text: str, allowed: Sequence[str]) -> bool:
    found = {f"{m.group(1)} {m.group(2).replace(' ', '')}" for m in _CITATION_RE.finditer(text)}
    normalised_allowed = {c.replace(" ", "") for c in allowed}
    return all(f.replace(" ", "") in normalised_allowed for f in found)


class LLMClient:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.provider = settings.llm_provider
        self.model = settings.llm_model

    @property
    def api_key(self) -> str:
        names = {
            "anthropic": ("ANTHROPIC_API_KEY",),
            "openai": ("OPENAI_API_KEY",),
            "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
        }.get(self.provider, ())
        for name in names:
            # Environment variable first, then a mounted secret file (Render).
            value = _env_or_file(name)
            if value:
                return value
        return ""

    @property
    def available(self) -> bool:
        return self.settings.llm_enabled and bool(self.api_key)

    def info(self) -> Dict[str, object]:
        """What the desk/health surfaces about the hybrid layer (no secrets)."""
        return {
            "enabled": bool(self.settings.llm_enabled),
            "available": bool(self.available),
            "provider": self.provider,
            "model": self.model,
            "streaming": True,
        }

    async def _call(self, system: str, user: str) -> str:
        timeout = self.settings.llm_timeout_s
        async with httpx.AsyncClient(timeout=timeout) as client:
            if self.provider == "anthropic":
                resp = await client.post(
                    "https://api.anthropic.com/v1/messages",
                    headers={
                        "x-api-key": self.api_key,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json={
                        "model": self.model,
                        "max_tokens": 200,
                        "system": system,
                        "messages": [{"role": "user", "content": user}],
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                return "".join(
                    block.get("text", "") for block in data.get("content", [])
                    if block.get("type") == "text"
                ).strip()
            if self.provider == "openai":
                resp = await client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={
                        "model": self.model,
                        "max_completion_tokens": 200,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": user},
                        ],
                    },
                )
                resp.raise_for_status()
                return resp.json()["choices"][0]["message"]["content"].strip()
            if self.provider == "gemini":
                resp = await client.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent",
                    headers={"x-goog-api-key": self.api_key},
                    json={
                        "systemInstruction": {"parts": [{"text": system}]},
                        "contents": [{"role": "user", "parts": [{"text": user}]}],
                        "generationConfig": {"maxOutputTokens": 200, "temperature": 0.2},
                    },
                )
                resp.raise_for_status()
                data = resp.json()
                parts = data["candidates"][0]["content"]["parts"]
                return "".join(p.get("text", "") for p in parts).strip()
        raise RuntimeError(f"unsupported provider {self.provider}")

    async def _stream_raw(self, system: str, user: str) -> AsyncIterator[str]:
        """Yield the provider's text deltas as they arrive (SSE).

        The same request body as ``_call`` with ``stream: true``; every
        provider answers with server-sent events carrying small text deltas.
        Overridden in tests with a deterministic fake.
        """
        timeout = self.settings.llm_timeout_s
        async with httpx.AsyncClient(timeout=timeout) as client:
            if self.provider == "anthropic":
                async with client.stream(
                    "POST",
                    "https://api.anthropic.com/v1/messages",
                    headers={
                        "x-api-key": self.api_key,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json={
                        "model": self.model,
                        "max_tokens": 400,
                        "system": system,
                        "messages": [{"role": "user", "content": user}],
                        "stream": True,
                    },
                ) as resp:
                    if resp.status_code >= 400:
                        await resp.aread()
                        resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if not payload or payload == "[DONE]":
                            continue
                        try:
                            event = json.loads(payload)
                        except json.JSONDecodeError:
                            continue
                        if event.get("type") == "content_block_delta":
                            delta = event.get("delta") or {}
                            if delta.get("type") == "text_delta" and delta.get("text"):
                                yield delta["text"]
                        elif event.get("type") == "error":
                            raise RuntimeError(str(event.get("error")))
                return
            if self.provider == "openai":
                async with client.stream(
                    "POST",
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={
                        "model": self.model,
                        "max_completion_tokens": 400,
                        "stream": True,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": user},
                        ],
                    },
                ) as resp:
                    if resp.status_code >= 400:
                        await resp.aread()
                        resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if not payload or payload == "[DONE]":
                            continue
                        try:
                            event = json.loads(payload)
                        except json.JSONDecodeError:
                            continue
                        choices = event.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        if delta.get("content"):
                            yield delta["content"]
                return
            if self.provider == "gemini":
                url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
                       f"{self.model}:streamGenerateContent?alt=sse")
                async with client.stream(
                    "POST", url,
                    headers={"x-goog-api-key": self.api_key},
                    json={
                        "systemInstruction": {"parts": [{"text": system}]},
                        "contents": [{"role": "user", "parts": [{"text": user}]}],
                        "generationConfig": {"maxOutputTokens": 400, "temperature": 0.2},
                    },
                ) as resp:
                    if resp.status_code >= 400:
                        await resp.aread()
                        resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if not payload or payload == "[DONE]":
                            continue
                        try:
                            event = json.loads(payload)
                        except json.JSONDecodeError:
                            continue
                        for candidate in event.get("candidates") or []:
                            content = candidate.get("content") or {}
                            for part in content.get("parts") or []:
                                if part.get("text"):
                                    yield part["text"]
                return
        raise RuntimeError(f"unsupported provider {self.provider}")

    async def stream_polish(self, *, facts: str, draft: str,
                            allowed_citations: Sequence[str], lang: str = "ko-KR",
                            meta: Optional[Dict[str, object]] = None) -> AsyncIterator[str]:
        """Stream a grounded rephrasing of ``draft``, sentence by sentence.

        Each sentence is emitted the moment the model finishes it, so the TTS
        starts speaking while the rest of the answer is still being generated.
        A sentence that cites an article not in ``allowed_citations`` or carries
        a number that is not in the draft (nor in the rule-engine ``facts``) is
        never yielded; the stream stops and the caller falls back to the
        deterministic answer when nothing has been spoken yet.
        """
        if not self.available:
            return
        meta = meta if meta is not None else {}
        meta.setdefault("model", self.model)
        meta.setdefault("provider", self.provider)
        meta.setdefault("streaming", True)
        system = SYSTEM_PROMPT_EN if (lang or "").startswith("en") else SYSTEM_PROMPT
        user = json.dumps({
            "사실": facts,
            "초안": draft,
            "허용된 조문": list(allowed_citations),
            "언어": "English" if (lang or "").startswith("en") else "한국어",
        }, ensure_ascii=False)
        # A follow-up draft states only the rule ("The CTR is due within 30
        # days"); the model often restates the case amount from the facts
        # ("The amount is 12 million won").  Facts come from the rule engine, so
        # their numbers are grounded too — only an invented figure is rejected.
        allowed_numbers = numeric_tokens(draft) | numeric_tokens(facts or "")
        # A short follow-up draft ("The CTR is due within 30 days…") is often
        # rephrased by the model with a sentence or two of context; the 240-char
        # floor used to stop the stream before the basis sentence.
        max_total = max(400, len(draft) * 2)
        started = time.perf_counter()
        first_token = True
        buf = ""
        emitted_text = ""
        emitted = 0
        settled = False

        def accept(sentence: str) -> Tuple[bool, str]:
            ok, reason = check_grounded(sentence, allowed_citations, allowed_numbers)
            if not ok:
                return False, reason
            if len((emitted_text + " " + sentence).strip()) > max_total:
                return False, "too_long"
            return True, ""

        try:
            stream = self._stream_raw(system, user)
            async for delta in stream:
                if not delta:
                    continue
                if first_token:
                    first_token = False
                    meta["llm_first_token_ms"] = round((time.perf_counter() - started) * 1000, 1)
                buf += delta
                while True:
                    m = _SENTENCE_BREAK.search(buf)
                    if not m:
                        break
                    sentence = buf[:m.end()].strip()
                    buf = buf[m.end():]
                    if not sentence:
                        continue
                    ok, reason = accept(sentence)
                    if not ok:
                        meta["rejected"] = reason
                        settled = True
                        break
                    # newline-separated lists become separate sentences too
                    for part in re.split(r"\n+", sentence):
                        part = part.strip()
                        if not part:
                            continue
                        ok, reason = accept(part)
                        if not ok:
                            meta["rejected"] = reason
                            settled = True
                            break
                        emitted_text = (emitted_text + " " + part).strip()
                        emitted += 1
                        yield part
                    if settled:
                        break
                if settled:
                    break
            if not settled:
                tail = buf.strip()
                if tail:
                    for part in re.split(r"\n+", tail):
                        part = part.strip()
                        if not part:
                            continue
                        ok, reason = accept(part)
                        if not ok:
                            meta["rejected"] = reason
                            settled = True
                            break
                        emitted_text = (emitted_text + " " + part).strip()
                        emitted += 1
                        yield part
        except Exception as exc:  # provider error, timeout, bad key
            meta["error"] = type(exc).__name__
        meta["sentences"] = emitted
        meta["chars"] = len(emitted_text)

    async def polish(self, facts: str, draft: str,
                     allowed_citations: Sequence[str]) -> PolishResult:
        """Rephrase ``draft``; the content must stay identical."""
        if not self.available:
            return PolishResult(draft, used_model=False)
        user = json.dumps({
            "사실": facts,
            "초안": draft,
            "허용된 조문": list(allowed_citations),
        }, ensure_ascii=False)
        try:
            text = await self._call(SYSTEM_PROMPT, user)
        except Exception as exc:  # network, quota, bad key — never break the call
            return PolishResult(draft, used_model=False, rejected_reason=f"provider_error:{type(exc).__name__}")
        if not text:
            return PolishResult(draft, used_model=False, rejected_reason="empty")
        if not text.endswith((".", "?", "!", "다", "요")):
            text += "."
        if not _allowed_citations(text, allowed_citations):
            return PolishResult(draft, used_model=False, rejected_reason="ungrounded_citation")
        if len(text) > max(240, len(draft) * 2):
            return PolishResult(draft, used_model=False, rejected_reason="too_long")
        return PolishResult(text, used_model=True)


def split_sentences(text: str) -> List[str]:
    """Split Korean speech into TTS friendly chunks.

    A chunk is what the caller hears between two breaths, so the limit is the
    vertical one: a sentence that runs past ~50 characters is cut at its clause
    comma rather than read as one ribbon (see :func:`app.speech.verticalize`).
    """
    parts = re.split(r"(?<=[.!?。])\s+|(?<=다\.)\s*", text.strip())
    chunks = [p.strip() for p in parts if p and p.strip()]
    out: List[str] = []
    for chunk in chunks:
        if len(chunk) <= 50:
            out.append(chunk)
            continue
        # break long sentences at commas to keep each token short
        buf = ""
        for piece in re.split(r"(?<=,)\s*", chunk):
            if len(buf) + len(piece) > 50 and buf:
                out.append(buf.strip())
                buf = piece
            else:
                buf += piece
        if buf.strip():
            out.append(buf.strip())
    return out or [text]
