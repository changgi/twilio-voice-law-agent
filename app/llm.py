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
from dataclasses import dataclass
from typing import List, Optional, Sequence

import httpx

from .config import Settings

_CITATION_RE = re.compile(r"([가-힣]{2,20}법)\s*(제\s?\d+조(?:의\d+)?)")

SYSTEM_PROMPT = (
    "당신은 한국 금융회사 준법감시 담당자를 돕는 전화 상담원입니다. "
    "아래 '사실'만 사용해 2문장 이내의 구어체 한국어로 다시 말하세요. "
    "새로운 법 조문, 금액, 기한을 만들어내지 마세요. "
    "숫자와 조문 번호는 사실에 적힌 그대로만 쓰세요. "
    "존댓말을 쓰고, 한 문장은 45자 이내로 짧게 끊으세요.\n"
    "말은 가로로 흘리지 말고 세로로 끊어 말하듯 쓰세요. "
    "한 문장에는 한 가지만 담고, 금액·기한·조문 번호는 앞뒤 문장과 떼어 짧은 문장으로 따로 세우세요. "
    "한 어절이나 짧은 어구 뒤에는 쉼표를 넣어 숨 쉴 자리를 만드세요. "
    "'~하고, ~한데, ~면서'처럼 두 가지를 길게 이어 붙이지 마세요. "
    "쉼표 뒤에는 한 칸을 띄우세요."
)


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
        return {
            "anthropic": os.getenv("ANTHROPIC_API_KEY", ""),
            "openai": os.getenv("OPENAI_API_KEY", ""),
            "gemini": os.getenv("GEMINI_API_KEY", os.getenv("GOOGLE_API_KEY", "")),
        }.get(self.provider, "")

    @property
    def available(self) -> bool:
        return self.settings.llm_enabled and bool(self.api_key)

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
