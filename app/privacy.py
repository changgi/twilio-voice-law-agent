"""Privacy layer: personal data never survives the call.

Design rule of this project: **the raw utterance is masked in memory before any
engine sees it, and the raw text is never persisted.**  What stays is a count,
a kind, and a shape (``***-****-****``) — enough to tell the caller "I masked
your account number" and to prove at audit time that masking happened, and not
enough to re-identify anyone.

Two directions are checked:

* inbound  — caller speech  -> mask()        (before rules / LLM)
* outbound — agent speech   -> find_leaks()  (the agent must never read
                                              personal data back aloud)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Detectors.  Order matters: the most specific shape wins.
# ---------------------------------------------------------------------------

_RRN = re.compile(r"(?<!\d)(\d{6})\s?[-–]\s?(\d{7})(?!\d)")
_BIZ_NO = re.compile(r"(?<!\d)(\d{3})\s?-\s?(\d{2})\s?-\s?(\d{5})(?!\d)")
_CARD = re.compile(r"(?<!\d)(\d{4})\s?[- ]\s?(\d{4})\s?[- ]\s?(\d{4})\s?[- ]\s?(\d{4})(?!\d)")
_PHONE_MOBILE = re.compile(r"(?<!\d)(01[016789])\s?[- ]?\s?(\d{3,4})\s?[- ]?\s?(\d{4})(?!\d)")
_PHONE_LAND = re.compile(r"(?<!\d)(0(?:2|[3-6][1-5]))\s?[- ]\s?(\d{3,4})\s?[- ]\s?(\d{4})(?!\d)")
_ACCOUNT_DASHED = re.compile(r"(?<!\d)(\d{2,6})\s?-\s?(\d{2,6})\s?-\s?(\d{2,8})(?:-(\d{1,6}))?(?!\d)")
_ACCOUNT_PLAIN = re.compile(r"(?<![\d-])(\d{11,16})(?![\d-])")
_EMAIL = re.compile(r"([A-Za-z0-9._%+\-]+)@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})")
_NAME_HONORIFIC = re.compile(r"([가-힣]{2,4})\s*(?:씨|님|고객님|사장님|대표님)")
_NAME_CALLED = re.compile(r"(?:성함이|이름이)\s*([가-힣]{2,4})(?:이|가|라고|입니다)")
_ADDRESS = re.compile(r"[가-힣]{2,6}(?:시|도)\s[가-힣]{1,6}(?:구|군|시)\s[가-힣0-9\-]{1,12}(?:로|길)\s?\d{1,5}")

KIND_LABEL = {
    "rrn": "주민등록번호",
    "biz_no": "사업자등록번호",
    "card": "카드번호",
    "phone": "전화번호",
    "account": "계좌번호",
    "email": "이메일 주소",
    "name": "이름",
    "address": "주소",
}


def _is_valid_rrn(digits13: str) -> bool:
    """A bare 13-digit number is only treated as an RRN when it can be one."""
    if len(digits13) != 13 or not digits13.isdigit():
        return False
    mm, dd = int(digits13[2:4]), int(digits13[4:6])
    if digits13[6] not in "12345678":
        return False
    return 1 <= mm <= 12 and 1 <= dd <= 31


def _mask_digits(value: str) -> str:
    """Keep separators and letters, star every digit."""
    return "".join("*" if ch.isdigit() else ch for ch in value)


def _mask_name(value: str) -> str:
    head = value[0]
    return head + "○" * (len(value) - 1)


@dataclass
class Finding:
    kind: str
    shape: str          # masked form only — never the original value

    def as_dict(self) -> Dict[str, str]:
        return {"kind": self.kind, "shape": self.shape}


@dataclass
class Masked:
    text: str
    findings: List[Finding] = field(default_factory=list)

    @property
    def clean(self) -> bool:
        return not self.findings

    def kinds(self) -> List[str]:
        seen: List[str] = []
        for f in self.findings:
            if f.kind not in seen:
                seen.append(f.kind)
        return seen

    def spoken_notice(self) -> str:
        """A natural Korean sentence the agent can say after masking."""
        kinds = [KIND_LABEL[k] for k in self.kinds()]
        if not kinds:
            return ""
        joined = ", ".join(dict.fromkeys(kinds))
        return f"{joined}는 자동으로 가렸습니다. 그대로 이어서 말씀해 주세요."


def mask(text: str) -> Masked:
    """Replace personal data with a shape-preserving mask."""
    if not text:
        return Masked("")
    findings: List[Finding] = []
    out = text

    def apply(pattern: re.Pattern, kind: str,
              shape_fn: Callable[[re.Match], str],
              validate: Optional[Callable[[re.Match], bool]] = None) -> None:
        nonlocal out

        def repl(m: re.Match) -> str:
            if validate is not None and not validate(m):
                return m.group(0)
            shape = shape_fn(m)
            findings.append(Finding(kind, shape))
            return shape

        out = pattern.sub(repl, out)

    apply(_RRN, "rrn", lambda m: _mask_digits(m.group(0)))
    apply(_BIZ_NO, "biz_no", lambda m: _mask_digits(m.group(0)))
    apply(_CARD, "card", lambda m: _mask_digits(m.group(0)))
    apply(_PHONE_MOBILE, "phone", lambda m: _mask_digits(m.group(0)))
    apply(_PHONE_LAND, "phone", lambda m: _mask_digits(m.group(0)))
    apply(_ACCOUNT_DASHED, "account", lambda m: _mask_digits(m.group(0)))
    # A bare 13-digit number: an RRN if it can be one, otherwise an account.
    apply(_ACCOUNT_PLAIN, "rrn", lambda m: _mask_digits(m.group(0)),
          validate=lambda m: _is_valid_rrn(m.group(1)))
    apply(_ACCOUNT_PLAIN, "account", lambda m: _mask_digits(m.group(0)),
          validate=lambda m: not _is_valid_rrn(m.group(1)))
    apply(_EMAIL, "email", lambda m: "****@" + m.group(2))
    apply(_NAME_CALLED, "name", lambda m: _mask_name(m.group(1)))
    apply(_NAME_HONORIFIC, "name", lambda m: _mask_name(m.group(1)))
    apply(_ADDRESS, "address", lambda m: "[주소]")

    return Masked(out, findings)


def find_leaks(text: str) -> List[Finding]:
    """Personal data in text the agent is about to speak (should be empty)."""
    return mask(text).findings


class PrivacyLedger:
    """Aggregate, non-identifying counters for the call and for /stats."""

    def __init__(self) -> None:
        self.masked_total = 0
        self.by_kind: Dict[str, int] = {}
        self.outbound_leaks_blocked = 0
        self.raw_chars_received = 0
        self.raw_chars_stored = 0  # invariant: always 0

    def record(self, masked: Masked) -> None:
        self.masked_total += len(masked.findings)
        for f in masked.findings:
            self.by_kind[f.kind] = self.by_kind.get(f.kind, 0) + 1

    def record_raw(self, text: str) -> None:
        self.raw_chars_received += len(text or "")

    def scrub_outbound(self, text: str) -> Tuple[str, int]:
        """Last line of defence before anything is spoken."""
        leaked = mask(text)
        if leaked.findings:
            self.outbound_leaks_blocked += len(leaked.findings)
            return leaked.text, len(leaked.findings)
        return text, 0

    def as_dict(self) -> Dict[str, object]:
        return {
            "masked_total": self.masked_total,
            "by_kind": dict(self.by_kind),
            "outbound_leaks_blocked": self.outbound_leaks_blocked,
            "raw_chars_received": self.raw_chars_received,
            "raw_chars_stored": self.raw_chars_stored,
        }
